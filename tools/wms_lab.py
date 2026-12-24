"""WmsCore 부분 장애를 재현하고 검증된 측정 결과만 InfraScope에 공급한다.

실제 .NET API와 Python 예측 서비스를 임시 폴더에 띄운다. 운영 주소를
입력받지 않으며 실습용 계정, 쿠키, 제품 식별자와 원본 응답은 저장하지 않는다.
이 스크립트 자체는 Python 표준 라이브러리만 쓴다. 서버 의존성은 docs/wms-lab.md 참고.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import io
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 테이블명, 이동 유형 번호, 예측 API 입력과 발주 기준은 이 버전에서만 확인했다.
# 다른 버전의 변경으로 실습 데이터가 달라지지 않도록 Git 개체를 고정한다.
COMMIT = "ee421bd9418fd137366d8c944e56961e2257d5d8"
# 고정한 원본이 참조하는 .NET 패키지에 GHSA-jhxf-6qff-p2jg가 보고되었다.
# 실습 폴더에서만 수정 버전의 종속성과 런타임을 함께 사용한다.
RUNTIME = "10.0.16"
HOST = "127.0.0.1"


class LabError(RuntimeError):
    """검증에 실패하면 부분 결과를 성공 사례로 저장하지 않고 중단한다."""


def require(condition: bool, message: str) -> None:
    """최적화 옵션으로 실행해도 실험 검증이 사라지지 않게 한다."""
    if not condition:
        raise LabError(message)


def build(source: Path, lab: Path) -> Path:
    """체크아웃을 변경하지 않고 커밋에 있는 두 서버의 소스만 복사해 빌드한다."""
    archive = subprocess.check_output([
        "git", "--no-replace-objects", "-C", str(source), "archive",
        "--format=zip", COMMIT, "--", "src/WmsCore.Api", "ai-service/app",
    ])
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        require(files.comment == COMMIT.encode(), "고정한 WmsCore 커밋과 아카이브가 다릅니다.")
        files.extractall(lab)

    # 원본 프로젝트 파일이나 PC의 전역 .NET 버전을 바꾸지 않는다.
    # 임시 복제본 상위 폴더의 MSBuild 설정으로 전이 종속성 한 개만 재지정한다.
    (lab / "Directory.Build.targets").write_text(
        '<Project><ItemGroup><PackageReference Include="Microsoft.Bcl.Cryptography" '
        f'Version="{RUNTIME}" /></ItemGroup></Project>', encoding="utf-8",
    )
    # dotnet publish는 빌드 중에만 NuGet 패키지와 현재 OS용 런타임을 복원한다.
    output = lab / "api"
    subprocess.run(
        ["dotnet", "publish", "src/WmsCore.Api", "-c", "Release", "-o", str(output), "--nologo",
         "--self-contained", "true", f"-p:RuntimeFrameworkVersion={RUNTIME}"],
        cwd=lab, check=True, timeout=300,
    )
    # 실제 배포물의 메타데이터에서 두 런타임과 라이브러리 버전을 각각 검증한다.
    config = json.loads((output / "WmsCore.Api.runtimeconfig.json").read_text(encoding="utf-8-sig"))
    versions = {row["name"]: row["version"] for row in config["runtimeOptions"]["includedFrameworks"]}
    for name in ("Microsoft.NETCore.App", "Microsoft.AspNetCore.App"):
        require(versions.get(name) == RUNTIME, f"{name} 런타임 버전 불일치")
    deps = json.loads((output / "WmsCore.Api.deps.json").read_text(encoding="utf-8-sig"))
    require(f"Microsoft.Bcl.Cryptography/{RUNTIME}" in deps["libraries"], "실습 의존성 검증 실패")
    print(f"Runtime and dependency versions verified: {RUNTIME}", flush=True)
    return output


def free_ports() -> tuple[int, int]:
    """포트 두 개를 동시에 할당해 .NET과 AI가 같은 번호를 고르지 않도록 한다."""
    with socket.socket() as wms, socket.socket() as ai:
        wms.bind((HOST, 0))
        ai.bind((HOST, 0))
        return wms.getsockname()[1], ai.getsockname()[1]


def clean_env(lab: Path) -> dict[str, str]:
    """호스트의 DB 주소, 인증 값과 프록시 설정을 서비스에 물려주지 않는다."""
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "DOTNET_ROOT"}
    return {
        **{k: v for k, v in os.environ.items() if k.upper() in keep},
        **{k: str(lab) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR")},
        "NO_PROXY": HOST,
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
    }


def request(port: int, path: str, *, token: str | None = None,
            data: dict | None = None, expected: int = 200, timeout: int = 45) -> tuple[int, object]:
    """고정된 루프백으로 한 요청만 전송한다. 인증 값을 리디렉션에 전달하지 않는다."""
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    with contextlib.closing(http.client.HTTPConnection(HOST, port, timeout=timeout)) as conn:
        conn.request("GET" if data is None else "POST", path,
                     None if data is None else json.dumps(data), headers)
        response = conn.getresponse()
        # 원문·요청 헤더는 오류 메시지나 캡처에 남기지 않는다.
        require(response.status == expected, f"{path} 예상 {expected}, 관측 {response.status}")
        body = response.read()
        payload = json.loads(body) if body and "json" in response.getheader("Content-Type", "") else None
        return response.status, payload


@contextlib.contextmanager
def serving(command: list[str], cwd: Path, env: dict[str, str], port: int):
    """직접 시작한 단일 프로세스만 종료한다. 준비 지연과 비정상 종료를 구분한다."""
    process = subprocess.Popen(
        command, cwd=cwd, env=env, stdout=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        deadline = time.monotonic() + 75
        while True:
            require(process.poll() is None, "서비스가 조기 종료되었습니다. 빌드와 의존성을 확인하세요.")
            try:
                request(port, "/health", timeout=2)
                break
            except (OSError, http.client.HTTPException, LabError):
                require(time.monotonic() < deadline, "서비스 준비 시간이 초과되었습니다.")
                time.sleep(0.2)
        yield
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def check_ai(port: int) -> str:
    """추천 결과와 별개로 예측 서버 자체를 조회한다. 시간 초과를 연결 거부로 기록하지 않는다."""
    try:
        _, payload = request(port, "/health", timeout=5)
    except ConnectionRefusedError:
        return "refused"
    require(payload == {"status": "ok"}, "예측 서버의 정상 응답 형식이 다릅니다.")
    return "ok"


def seed_history(db_file: Path, port: int, token: str) -> None:
    """상품·창고는 API로 등록하고 과거 시각의 원장만 임시 DB에 합성한다."""
    _, loc = request(port, "/api/locations", data={"code": "TEST"}, token=token, expected=201)
    today = datetime.now(timezone.utc).date()
    # 기본 예측 14일의 4구간 검증에는 60 + 14 × 4 = 116일 이상이 필요하다.
    # 140일 정상 상품과 10일 부족 상품 외에 실거래 시험 전용 상품을 분리한다.
    for sku, days in (("LONG", 140), ("SHORT", 10), ("FLOW", 0)):
        _, product = request(port, "/api/products", data={"sku": sku, "name": sku},
                             token=token, expected=201)
        if not days:
            continue
        # WmsCore의 MovementType 1은 입고, 2는 할당이다. 시작 재고를 전량 배정해서 잔량 0을 맞춘다.
        quantities = [5 + i % 7 for i in range(days)]
        rows = [(1, sum(quantities), days)]
        rows.extend((2, qty, days - i - 1) for i, qty in enumerate(quantities))
        with contextlib.closing(sqlite3.connect(db_file)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.executemany(
                "INSERT INTO Movements (ProductId,LocationId,Type,Quantity,Reference,CreatedAt) "
                "VALUES (?,?,?,?,?,?)",
                [(product["id"], loc["id"], kind, qty, f"LAB-{age}",
                  f"{today - timedelta(days=age)} 00:00:00") for kind, qty, age in rows],
            )
        _, historical = request(port, f"/api/products/{sku}/daily-outbound", token=token)
        require([x["quantity"] for x in historical] == quantities, "출고 이력 준비 검증 실패")


def stock_roundtrip(port: int, token: str) -> dict[str, int]:
    """실제 API로 입고, 주문, 출하를 수행하고 각 단계의 상태와 마지막 원장을 확인한다."""
    def balance() -> int:
        """실습 품목이 여러 위치로 나뉠 수 있어 해당 품목의 재고 행을 합산한다."""
        _, stocks = request(port, "/api/stocks?sku=FLOW", token=token)
        return sum(row["quantity"] for row in stocks)

    require(balance() == 0, "실습 상품의 초기 수량이 0이 아닙니다.")
    line = {"sku": "FLOW", "locationCode": "TEST"}
    _, receipt = request(port, "/api/inbound", token=token, data={
        "referenceNo": "LAB-IN", "lines": [{**line, "quantity": 10}],
    })
    received = balance()
    require(receipt["status"] == "RECEIVED" and received == 10, "입고 수량 검증 실패")
    _, order = request(port, "/api/orders", token=token, data={
        "orderNo": "LAB-ORDER", "lines": [{**line, "quantity": 3}],
    }, expected=201)
    # 재고는 주문 할당 시 차감된다. 출하 완료 시 한 번 더 빠지지 않았는지도 비교한다.
    require(order["status"] == "Created" and balance() == 7, "주문 할당 검증 실패")
    _, shipped = request(port, f"/api/orders/{order['id']}/ship", token=token, data={})
    require(shipped["status"] == "Shipped" and len(shipped["lines"]) == 1, "출하 상태 검증 실패")
    line_out = shipped["lines"][0]
    require(line_out == {**line, "quantity": 3}, "출하 품목 또는 수량 불일치")
    final = balance()
    _, rows = request(port, "/api/movements?sku=FLOW", token=token)
    movements = sorted((x["type"], x["quantity"]) for x in rows)
    require(final == received - line_out["quantity"] and movements == [("Allocate", 3), ("Inbound", 10)],
            "최종 재고 또는 수불 원장 불일치")
    return {"inbound": received, "shipped": line_out["quantity"], "balance": final}


def forecast(port: int, sku: str, token: str | None, expected: int) -> int:
    """HTTP 200만으로 성공을 정하지 않고, 상품과 예측 일수, 발주 제안의 존재도 확인한다."""
    code, result = request(port, f"/api/products/{sku}/replenishment?horizon=14",
                           token=token, expected=expected)
    if code == 200:
        require(result["sku"] == sku and len(result["forecast"]) == 14 and
                type(result["reorder"]["suggestedOrderQty"]) is int, "추천 응답의 필수 필드 오류")
    return code


def run(source: Path) -> dict:
    """새 임시 DB로 정상, 인증 누락, 이력 부족, 부분 장애, 복구 순서만 재현한다."""
    with tempfile.TemporaryDirectory(prefix="infrascope-wms-") as scratch:
        lab = Path(scratch).resolve()
        api = build(source, lab)
        wms, ai = free_ports()
        env = clean_env(lab)
        # WmsCore의 시드 계정 이름은 고정되어 있다. 비밀번호와 서명 키는 매번 새로 만든다.
        password = secrets.token_urlsafe(32)
        settings = {
            **env, "Seed__AdminPassword": password, "Seed__OperatorPassword": secrets.token_urlsafe(32),
            "Jwt__Key": secrets.token_urlsafe(48), "Database__Provider": "Sqlite",
            "ConnectionStrings__Default": "Data Source=lab.db",
            "ASPNETCORE_URLS": f"http://{HOST}:{wms}", "AiService__BaseUrl": f"http://{HOST}:{ai}",
        }
        ai_command = [sys.executable, "-I", "-m", "uvicorn", "app.main:app", "--host", HOST,
                      "--port", str(ai), "--no-access-log", "--log-level", "warning"]
        # 자체 포함 실행 파일을 직접 시작해 설치된 다른 런타임으로 대체되지 않게 한다.
        executable = api / ("WmsCore.Api.exe" if os.name == "nt" else "WmsCore.Api")
        with serving([str(executable)], api, settings, wms):
            _, auth = request(wms, "/api/auth/login", data={"userName": "admin", "password": password})
            token = auth["accessToken"]
            seed_history(api / "lab.db", wms, token)
            frames = []

            def capture(phase: str, expected: int) -> None:
                """단계별 실제 측정치만 허용 목록에 덧붙인다. 비밀 값이나 응답 객체는 복사하지 않는다."""
                health, _ = request(wms, "/health")
                ai_state = check_ai(ai)
                require(ai_state == ("refused" if phase == "down" else "ok"), "예측 서버 상태 불일치")
                code = forecast(wms, "SHORT" if phase == "short" else "LONG",
                                None if phase == "denied" else token, expected)
                control = forecast(wms, "LONG", token, 200) if phase == "short" else None
                stock = None
                if phase == "down":
                    stock = stock_roundtrip(wms, token)
                    # 실습 거래 중 재기동이 없었음을 확인하기 위해 같은 부하를 거래 뒤에도 검사한다.
                    forecast(wms, "LONG", token, 503)
                    require(check_ai(ai) == "refused", "출하 확인 중 예측 서비스 상태 변경")
                frames.append({
                    "phase": phase, "t": (time.monotonic_ns() - start) // 1_000_000,
                    "health": health, "forecast": code, "ai": ai_state, "stock": stock, "control": control,
                })

            with serving(ai_command, lab / "ai-service", env, ai):
                observed = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                start = time.monotonic_ns()
                capture("baseline", 200)
                capture("denied", 401)
                capture("short", 422)
            # 위 컨텍스트에서 시작한 예측 서버만 내려간 동안 WmsCore를 계속 사용한다.
            capture("down", 503)
            with serving(ai_command, lab / "ai-service", env, ai):
                for _ in range(3):
                    capture("recovery", 200)
    return {"version": 1, "mode": "wms-live", "commit": COMMIT, "captured_at": observed, "frames": frames}


def main() -> None:
    """완료된 실습 결과를 사용자 지정 새 파일로 내보낸다. 기존 데이터에는 덮어쓰지 않는다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="지정 커밋이 있는 WmsCore 저장소")
    parser.add_argument("--output", type=Path, required=True, help="새 캡처 JSON 파일 경로")
    args = parser.parse_args()
    if args.output.exists() or not args.output.parent.is_dir() or args.output.suffix.lower() != ".json":
        parser.error("이미 존재하는 폴더에 새 .json 파일 이름을 지정하세요.")
    result = run(args.source.resolve())
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print("WmsCore lab OK:", [frame["forecast"] for frame in result["frames"]])


if __name__ == "__main__":
    main()
