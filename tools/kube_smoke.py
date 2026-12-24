"""CI 전용 읽기 검증. 실제 운영자의 현재 컨텍스트나 운영 워크로드를 사용하지 않는다."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time

import httpx

# 수집기와 앱을 동일한 저장소에서 불러온다. 실행 중인 사용자의 서버에 연결하지 않는다.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.kube import KubeClient
from app.main import create_app

CONTEXT = "infrascope-ci-reader"
NAMESPACE = "infrascope-demo"


def require(condition: bool, detail: str):
    """-O 옵션과 무관하게 실패하며 원본 응답을 검사 로그에 남기지 않는다."""
    if not condition:
        raise RuntimeError(detail)


async def check_api(reader: KubeClient, expected: dict) -> None:
    """실제 수집 스레드와 임시 계정으로 조회한다. 클러스터와 앱의 권한은 서로 구분한다."""
    with tempfile.TemporaryDirectory(prefix="infra-kube-api-") as tmp:
        app = create_app(Path(tmp) / "smoke.sqlite3", kube=reader)
        # HTTP 클라이언트가 자동으로 불러 주지 않는 앱 시작·종료 절차를 명시한다.
        # 임시 루프백 주소는 쿠키 범위 확인에만 사용하며 앱의 TCP 포트를 열지 않는다.
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8020"
        ) as http:
            path = "/api/kubernetes"
            require((await http.get(path)).status_code == 401, "미인증 조회 차단 실패")
            # 등록 코드, 비밀번호와 쿠키 원문은 검사 프로세스 밖으로 내보내지 않는다.
            admin = {"username": "initial-admin", "password": secrets.token_urlsafe(32)}
            viewer = {"username": "ci-viewer", "password": secrets.token_urlsafe(32)}
            setup = await http.post("/api/setup", json={**admin, "code": app.state.accounts.setup_code})
            require(setup.status_code == 201, "임시 관리자 구성 실패")
            require((await http.post("/api/login", json=admin)).status_code == 200, "임시 관리자 로그인 실패")
            headers = {"X-Infra-CSRF": (await http.get("/api/session")).json()["csrf"]}
            created = await http.post("/api/admin/users", json={**viewer, "role": "viewer"}, headers=headers)
            require(created.status_code == 201, "조회 계정 생성 실패")
            require((await http.post("/api/logout", json={}, headers=headers)).status_code == 200, "로그아웃 실패")
            require((await http.post("/api/login", json=viewer)).status_code == 200, "조회 계정 로그인 실패")
            require((await http.get("/api/admin/users")).status_code == 403, "관리자 경로 접근 제한 실패")

            # 앱 내부 캐시를 직접 채우지 않는다. 첫 실제 kubectl 실행을 기다린다.
            deadline = time.monotonic() + 15
            while True:
                response = await http.get(path)
                require(response.status_code == 200, "인증된 조회 실패")
                current = response.json()
                if current.get("error") != "loading":
                    break
                require(time.monotonic() < deadline, "앱의 Kubernetes 첫 수집 시간 초과")
                await asyncio.sleep(0.2)
            require(current["enabled"] and not current["error"] and current["namespace"] == NAMESPACE,
                    "수집기의 조회 범위 또는 응답 상태 오류")
            require(current["counts"] == expected["counts"] and current["state"] == expected["state"],
                    "직접 조회와 앱 응답 불일치")
            require(current["services"] == expected["services"], "Service 요약 전달 실패")
            pods = {pod["name"]: pod for pod in current["pods"]}
            for observed in expected["pods"]:
                pod = pods[observed["name"]]
                require(pod["status"] == observed["status"], "Pod 상태 전달 실패")
                diagnosis = pod["diagnosis"]
                if "Unschedulable" in observed["reasons"]:
                    # 후보가 같은 Pod에서 확인한 예약 실패 증거를 실제로 인용하는지 검증한다.
                    ids = {row["id"] for row in diagnosis["evidence"] if row["fact"] == "pod_unschedulable"}
                    linked = any(item["key"] == "scheduling" and ids.intersection(item["evidence_ids"])
                                 for item in diagnosis["candidates"])
                    require(diagnosis["status"] == "ranked" and linked, "Pod 배치 근거 연결 실패")
                else:
                    require(diagnosis["status"] == "abstain" and not diagnosis["candidates"],
                            "정상 Pod에 잘못된 원인 후보 표시")
            deployment = next(d for d in current["deployments"] if d["name"] == "unscheduled")
            # 갱신 대기 중인 복제본 부족은 일시적일 수 있다. 실제 배포 기한을 넘긴
            # 상태에서만 후보가 붙어야 하므로 컨트롤러의 실패와 사용자 API를 모두 대조한다.
            require(deployment["rollout"] == "deadline" and deployment["available"] == 0,
                    "배포 기한 초과와 가용 수 전달 실패")
            require(any(c["key"] == "replicas" for c in deployment["diagnosis"]["candidates"]),
                    "가용 복제본 부족 진단 실패")
            print("OK | authenticated /api/kubernetes | viewer 200, anonymous 401, admin route 403")
            print("OK | AI evidence | scheduling linked, healthy pod abstains, deadline exceeded, replicas candidate")


def check() -> None:
    """배포 직후의 짧은 상태 전이를 허용하되 기대한 관측값이 끝내 없으면 실패한다."""
    require(os.environ.get("GITHUB_ACTIONS") == "true", "GitHub Actions의 일회용 kind 실습에서만 실행하세요.")
    reader = Path(os.environ["RUNNER_TEMP"]) / "is-reader.json"
    require(Path(os.environ["KUBECONFIG"]) == reader and reader.is_file(), "실습용 조회 계정 설정이 필요합니다.")
    client = KubeClient(CONTEXT, NAMESPACE)
    deadline = time.monotonic() + 60
    while True:
        result = client.snapshot()
        if result["error"]:
            raise RuntimeError(f"수집 실패 코드 {result['error']}")
        deployments = {row["name"]: row for row in result["deployments"]}
        if (deployments.get("sample", {}).get("state") == "ok" and
                deployments.get("unscheduled", {}).get("state") == "fail" and
                deployments["unscheduled"].get("rollout") == "deadline" and
                any("Unschedulable" in pod["reasons"] for pod in result["pods"])):
            break
        require(time.monotonic() < deadline, "정상 및 예약 불가 워크로드를 함께 확인하지 못했습니다.")
        time.sleep(2)

    require(result["state"] == "fail", "배포 실패가 요약에 반영되지 않았습니다.")
    require(result["counts"] == {"pods": 2, "deployments": 2, "services": 1}, "실습 객체 수 불일치")
    require(any(pod["name"].startswith("sample-") and pod["ready"] == pod["total"] == 1
                and pod["state"] == "ok" for pod in result["pods"]), "실행 중인 Pod 확인 실패")
    require(result["services"] == [{"name": "sample", "type": "ClusterIP", "port_count": 1}],
            "Service 요약이 다릅니다.")
    print("OK | kind | 1 ready pod, 1 unschedulable pod, 2 deployments, 1 service")

    # 같은 계정으로 범위 바깥에서 조회해 오류 코드와 반환된 행 수를 검증한다.
    outside = KubeClient(CONTEXT, "default").snapshot()
    require(outside["state"] == "unknown" and outside["error"] == "forbidden", "다른 네임스페이스 접근 차단 실패")
    require(not any(outside["counts"].values()), "권한 범위 밖의 결과가 남아 있습니다.")
    print("OK | other namespace blocked | no partial data")
    asyncio.run(check_api(client, result))


if __name__ == "__main__":
    check()
