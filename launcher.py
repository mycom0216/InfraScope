"""InfraScope 실행기. 기본은 로컬, 외부 공유는 명시한 TLS 인증서와 계정이 필요하다."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import getpass
import ipaddress
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import sys
import threading
import webbrowser

import uvicorn
from fastapi import HTTPException

from app.main import create_app
from app.live import SelfTarget, load_targets, check_host
from app.kube import KubeClient
from app.auth import Accounts, Credentials
from app.scenarios import ROOT, catalog
from app.store import Ledger
from app.postgres import PostgresLedger, single_postgres
from app.dispatch import load_policy
from app.connectors import Connectors


# 옵션 없는 실행은 브라우저와 서버 모두 루프백을 사용한다.
HOST = "127.0.0.1"


def default_db_path() -> Path:
    """실행 파일을 교체해도 보존할 검토 이력을 사용자별 쓰기 가능한 위치에 둔다."""
    # PyInstaller 단일 파일의 리소스 경로는 종료되면 제거되는 임시 폴더다.
    # 실행 파일이 있는 폴더나 현재 작업 폴더 역시 쓰기가 가능하다고 가정하지 않는다.
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path.home() / ".local" / "share"
    return base / "InfraScope" / "history.sqlite3"


def _open_browser(url: str) -> None:
    """브라우저가 등록되지 않은 PC에서는 콘솔에 출력한 주소로 직접 접속할 수 있다."""
    try:
        if webbrowser.open(url):
            return
    except (webbrowser.Error, OSError):
        pass
    print("Browser unavailable. Open the address above manually.", file=sys.stderr, flush=True)


@contextmanager
def single_collector(db_path: Path):
    """같은 DB에 수집기가 두 번 떠서 복구 횟수를 중복 집계하지 않도록 한다."""
    db_path.parent.mkdir(parents=True,exist_ok=True)
    # 파일 존재 여부 대신 운영체제 잠금을 사용한다. 비정상 종료해도 파일 핸들이
    # 닫히면 잠금은 풀린다. 대기 중인 프로세스와의 경합을 피하려고 파일은 남긴다.
    with db_path.with_name(db_path.name+".lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("DB lock unavailable. 실행 중인 InfraScope와 폴더 권한을 확인하세요.") from exc
        yield


class LocalServer(uvicorn.Server):
    """Uvicorn이 애플리케이션 초기화와 요청 수신 준비를 마친 시점에 주소를 알린다."""

    def __init__(self, config: uvicorn.Config, *, open_browser: bool) -> None:
        """브라우저 자동 실행 여부와 주소를 이미 공지했는지를 별도로 관리한다."""
        super().__init__(config)
        self._open_browser = open_browser
        self._announced = False

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        """서버가 실제로 요청을 받을 준비가 끝난 뒤 접속 주소를 한 번만 표시한다."""
        # 단순히 포트를 선점한 직후나 임의의 시간만큼 대기한 뒤 열면 첫 요청이
        # 실패할 수 있다. 기본 startup이 실제 서버를 만든 경우에만 진행한다.
        await super().startup(sockets=sockets)
        if self.should_exit or not self.started or self._announced:
            return
        self._announced = True
        url = getattr(self,"address",f"http://{HOST}:{self.config.port}")
        print(f"InfraScope ready at {url}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        if self._open_browser:
            # 일부 OS의 브라우저 실행은 오래 걸린다. 첫 HTTP 요청 처리 및
            # Ctrl+C 종료가 그 호출의 반환을 기다리지 않도록 별도 스레드로 보낸다.
            threading.Thread(target=_open_browser, args=(url,), daemon=True).start()


    async def on_tick(self,counter: int) -> bool:
        """서비스 관리자의 중지 신호와 PostgreSQL 단일 실행 잠금을 웹 루프와 함께 확인한다."""
        stop = getattr(self,"service_stop",None)
        guard = getattr(self,"pg_guard",None)
        if guard and counter%100==0:
            # 잠금 세션이 끊기면 다른 인스턴스가 이미 수집 중일 수 있다. 중복 기록을 멈춘다.
            import asyncio
            try:
                await asyncio.wait_for(asyncio.to_thread(guard.execute,"SELECT 1"),timeout=6)
            except Exception:
                self.guard_lost = True
                return True
        return bool(stop and stop.is_set()) or await super().on_tick(counter)


def main(argv: list[str] | None = None, *, service_stop: threading.Event | None = None) -> int:
    """유효한 설정을 확인한 뒤에만 수집기와 웹 서버를 시작한다."""
    parser = argparse.ArgumentParser(description="Run InfraScope locally or serve a team over explicit HTTPS.")
    parser.add_argument("--port", type=int, default=0, help="TCP port (0 selects a free port).")
    parser.add_argument("--no-browser", action="store_true", help="Print the URL without opening it.")
    parser.add_argument("--db", type=Path, metavar="PATH", help="SQLite file for review history.")
    parser.add_argument("--read-only", action="store_true", help="Disable operational changes while allowing account self-service.")
    parser.add_argument("--capture", type=Path, metavar="JSON", help="Additional offline WmsCore capture.")
    parser.add_argument("--check", action="store_true", help="Check files, DB capability and port, then exit.")
    parser.add_argument("--init-admin",action="store_true",help="Create the first admin interactively, then exit.")
    parser.add_argument("--postgres",action="store_true",help="Use PostgreSQL via INFRASCOPE_DSN instead of SQLite.")
    parser.add_argument("--operations",type=Path,help="Operations policy, topology, notification and backup settings.")
    parser.add_argument("--connectors",type=Path,help="Authorized infrastructure sources.")
    parser.add_argument("--targets",type=Path,help="Local JSON file of explicitly authorized health targets.")
    parser.add_argument("--interval",type=int,default=5,help="Service check interval, 2 to 300 seconds.")
    parser.add_argument("--kube-context",help="Explicit trusted kubectl context.")
    parser.add_argument("--kube-namespace",help="One namespace from that context.")
    parser.add_argument("--bind",default=HOST,help="IPv4 bind address. Other addresses require HTTPS.")
    parser.add_argument("--server-name",help="HTTPS DNS name or IPv4 address matching the certificate.")
    parser.add_argument("--tls-cert",type=Path)
    parser.add_argument("--tls-key",type=Path)
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    if not 2<=args.interval<=300:
        parser.error("--interval must be 2..300")
    if bool(args.kube_context)!=bool(args.kube_namespace):
        parser.error("Pass --kube-context and --kube-namespace together.")
    tls = bool(args.tls_key or args.tls_cert or args.server_name or args.bind!=HOST)
    if tls and not all((args.tls_key,args.tls_cert,args.server_name,args.port)):
        parser.error("Network mode requires --server-name, --tls-cert, --tls-key and a fixed --port.")
    if args.init_admin and (args.check or args.read_only or tls):
        parser.error("--init-admin is a separate local initialization step.")

    try:
        ipaddress.IPv4Address(args.bind)
        db_path = (args.db or default_db_path()).expanduser().resolve()
        storage = PostgresLedger if args.postgres else Ledger
        if args.init_admin:
            # 비밀번호를 명령행 인수나 환경변수로 받지 않아 셸 기록에 넣지 않는다.
            if not sys.stdin.isatty():
                raise ValueError("대화형 터미널에서 초기 관리자를 등록하세요.")
            users = Accounts(storage(db_path,catalog()))
            if not users.empty():
                raise ValueError("이미 등록된 관리자가 있습니다.")
            name = input("Admin ID (lowercase, 3-32 characters): ").strip()
            secret = getpass.getpass("Password (12-128 characters): ")
            if secret != getpass.getpass("Confirm password: "):
                raise ValueError("비밀번호가 일치하지 않습니다.")
            try:
                entry = Credentials(username=name,password=secret)
            except ValueError:
                raise ValueError("아이디 또는 비밀번호 형식을 확인하세요.") from None
            try:
                users.add(entry,code=users.setup_code)
            except HTTPException as exc:
                # 예약 이름과 동시 초기 등록 충돌은 콘솔에도 이해할 수 있는 사유만 표시한다.
                raise ValueError(exc.detail) from None
            print("Admin created.")
            return 0
        if tls:
            import ssl
            check_host(args.server_name)
            if ":" in args.server_name:
                raise ValueError("HTTPS 이름은 DNS 또는 IPv4 주소를 사용하세요.")
            # 만료·신뢰 여부는 접속하는 클라이언트에서도 확인해야 한다.
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(args.tls_cert,args.tls_key)
        kube = KubeClient(args.kube_context,args.kube_namespace) if args.kube_context else None
        # 사전 점검은 임시 DB만 쓰므로 작동 중인 서버의 DB 잠금을 요구하지 않는다.
        guard = nullcontext() if args.check else single_postgres() if args.postgres else single_collector(db_path)
        with guard as guard_handle, socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            # Windows에서는 같은 주소와 포트를 다른 프로세스가 공유하지 않도록 한다.
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            # 0이면 OS가 빈 포트를 배정한다. 소켓을 닫고 다시 열 때 발생할 수 있는
            # 포트 경합을 피하려고 이 소켓 그대로 서버에 넘긴다.
            listener.bind((args.bind, args.port))
            port = listener.getsockname()[1]

            # 서버는 웹 화면에서 지정한 임의 주소를 조회하지 않는다.
            targets = load_targets(args.targets) if args.targets else []
            policy = load_policy(args.operations)
            connectors = Connectors(args.connectors) if args.connectors else None
            if not targets and not tls:
                targets = [SelfTarget(kind="http",name="InfraScope",url=f"http://127.0.0.1:{port}/health")]
            tls_host = None
            if tls:
                tls_host = args.server_name.lower() + (f":{port}" if port!=443 else "")
            if sqlite3.sqlite_version_info < (3, 38, 0):
                raise ValueError("SQLite 3.38 이상이 필요합니다.")
            for filename in ("index.html", "app.js", "style.css", "print.js", "live.html", "live.css", "live.js", "login.html", "login.js", "ai.js", "ai.css", "ops.js", "ops.html", "ops.css"):
                if not (ROOT / "web" / filename).is_file():
                    raise ValueError("웹 화면 파일이 누락됐습니다.")
            if not (ROOT / "data" / "wms-capture.json").is_file():
                raise ValueError("내장 실습 자료가 누락됐습니다.")
            from app.diagnosis import model_ready
            available = model_ready()
            if not available:
                # 배포 전 점검은 엄격하게 실패시킨다. 운영 중에는 수집과 경보가 우선이다.
                if args.check:
                    raise ValueError("원인 후보 모델 파일과 버전을 확인하세요.")
                print("AI unavailable. Monitoring continues.",file=sys.stderr,flush=True)
            if args.check:
                from app.ai_retrieval import answer
                if answer("HTTP 502",[])["status"]!="grounded":
                    raise ValueError("로컬 운영 매뉴얼의 자료 구조를 확인하세요.")
                # 기존 DB를 열거나 변경하지 않고 같은 저장 경로에 임시 DB를 만든다.
                if db_path.exists() and not db_path.is_file():
                    raise ValueError("DB 파일 경로가 올바르지 않습니다.")
                db_path.parent.mkdir(parents=True, exist_ok=True)
                runs = catalog(args.capture)
                with tempfile.TemporaryDirectory(dir=db_path.parent) as tmp:
                    from app.live import Monitor
                    probe_db = Ledger(Path(tmp) / "probe.sqlite3", runs)
                    Monitor(probe_db,targets,args.interval,kube,connectors,policy)
                if kube:
                    result = kube.snapshot()
                    if result["error"]:
                        raise ValueError("Kubernetes 점검 실패 · " + result["error"])
                if args.postgres:
                    # 일반 시작과 달리 사전 점검에서 운영 테이블을 생성하거나 변경하지 않는다.
                    from app.postgres import dsn, driver
                    pg = driver()
                    try:
                        with pg.connect(dsn(),connect_timeout=5) as connection:
                            connection.execute("SELECT 1")
                    except pg.Error:
                        raise ValueError("PostgreSQL 접속을 확인하세요.") from None
                    print("OK | PostgreSQL connection")
                print(f"OK | SQLite {sqlite3.sqlite_version} | {len(runs)} replays | {len(targets)} targets | AI | web | port {port} | temp DB")
                return 0
            api = create_app(db_path,capture=args.capture,read_only=args.read_only,
                             targets=targets,interval=args.interval,kube=kube,tls_host=tls_host,
                             policy=policy,connectors=connectors,
                             ledger=storage(db_path,catalog(args.capture)) if args.postgres else None)
            if service_stop is not None and api.state.accounts.setup_code:
                raise ValueError("서비스 실행 전 초기 관리자를 등록하세요.")
            if api.state.accounts.setup_code:
                print(f"InfraScope setup code (15 min): {api.state.accounts.setup_code}",flush=True)
            config = uvicorn.Config(
                api, host=args.bind,
                ssl_keyfile=str(args.tls_key) if tls else None,
                ssl_certfile=str(args.tls_cert) if tls else None,
                port=port,
                loop="asyncio",
                http="h11",
                ws="none",
                lifespan="on",
                proxy_headers=False,
                server_header=False,
                access_log=False,
                log_level="warning",
            )
            server = LocalServer(config, open_browser=not args.no_browser)
            server.service_stop = service_stop
            server.pg_guard = guard_handle if args.postgres else None
            if tls_host:
                server.address = f"https://{tls_host}"
            # 메인 스레드에서 실행해야 Uvicorn이 Ctrl+C를 받아 진행 중인 요청을
            # 정리한 뒤 FastAPI의 종료 처리를 실행할 수 있다.
            # lifespan에서 수집기가 먼저 시작된다. 첫 자체 점검도 요청 처리 준비까지
            # 대기할 수 있도록 같은 소켓을 미리 수신 대기 상태로 둔다.
            listener.listen(128)
            server.run(sockets=[listener])
            return 0 if server.started and not getattr(server,"guard_lost",False) else 1
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"InfraScope could not start: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
