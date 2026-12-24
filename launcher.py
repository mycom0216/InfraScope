"""InfraScope를 현재 PC에서만 실행하고 준비된 주소를 기본 브라우저에 한 번 연다."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import sys
import threading
import webbrowser

import uvicorn

from app.main import create_app
from app.scenarios import ROOT, catalog
from app.store import Ledger


# IPv4 루프백을 고정한다. 실행 옵션으로 외부 네트워크에 서버를 공개할 수 없다.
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


class LocalServer(uvicorn.Server):
    """Uvicorn이 애플리케이션 초기화와 요청 수신 준비를 마친 시점에 주소를 알린다."""

    def __init__(self, config: uvicorn.Config, *, open_browser: bool) -> None:
        super().__init__(config)
        self._open_browser = open_browser
        self._announced = False

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        # 단순히 포트를 선점한 직후나 임의의 시간만큼 대기한 뒤 열면 첫 요청이
        # 실패할 수 있다. 기본 startup이 실제 서버를 만든 경우에만 진행한다.
        await super().startup(sockets=sockets)
        if self.should_exit or not self.started or self._announced:
            return
        self._announced = True
        url = f"http://{HOST}:{self.config.port}"
        print(f"InfraScope ready at {url}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        if self._open_browser:
            # 일부 OS의 브라우저 실행은 오래 걸린다. 첫 HTTP 요청 처리 및
            # Ctrl+C 종료가 그 호출의 반환을 기다리지 않도록 별도 스레드로 보낸다.
            threading.Thread(target=_open_browser, args=(url,), daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    """로컬로만 바인딩하며 --check를 쓰면 실제 사용자 메모에 접근하지 않는다."""
    parser = argparse.ArgumentParser(description="Run InfraScope on this computer only.")
    parser.add_argument("--port", type=int, default=0, help="TCP port (0 selects a free port).")
    parser.add_argument("--no-browser", action="store_true", help="Print the URL without opening it.")
    parser.add_argument("--db", type=Path, metavar="PATH", help="SQLite file for review history.")
    parser.add_argument("--read-only", action="store_true", help="Disable note submission.")
    parser.add_argument("--capture", type=Path, metavar="JSON", help="Additional offline WmsCore capture.")
    parser.add_argument("--check", action="store_true", help="Check files, DB capability and port, then exit.")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            # Windows에서는 같은 주소와 포트를 다른 프로세스가 공유하지 않도록 한다.
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            # 0이면 OS가 빈 포트를 배정한다. 소켓을 닫고 다시 열 때 발생할 수 있는
            # 포트 경합을 피하려고 이 소켓 그대로 서버에 넘긴다.
            listener.bind((HOST, args.port))
            port = listener.getsockname()[1]

            db_path = (args.db or default_db_path()).expanduser().resolve()
            if sqlite3.sqlite_version_info < (3, 38, 0):
                raise ValueError("SQLite 3.38 이상이 필요합니다.")
            for filename in ("index.html", "app.js", "style.css", "print.js"):
                if not (ROOT / "web" / filename).is_file():
                    raise ValueError("웹 화면 파일이 누락됐습니다.")
            if not (ROOT / "data" / "wms-capture.json").is_file():
                raise ValueError("내장 실습 자료가 누락됐습니다.")
            if args.check:
                # 기존 DB를 열거나 변경하지 않고 같은 저장 경로에 임시 DB를 만든다.
                if db_path.exists() and not db_path.is_file():
                    raise ValueError("DB 파일 경로가 올바르지 않습니다.")
                db_path.parent.mkdir(parents=True, exist_ok=True)
                runs = catalog(args.capture)
                with tempfile.TemporaryDirectory(dir=db_path.parent) as tmp:
                    Ledger(Path(tmp) / "probe.sqlite3", runs)
                print(f"OK | SQLite {sqlite3.sqlite_version} | {len(runs)} replays | web | port {port} | temp DB")
                return 0
            config = uvicorn.Config(
                create_app(db_path, capture=args.capture, read_only=args.read_only),
                host=HOST,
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
            # 메인 스레드에서 실행해야 Uvicorn이 Ctrl+C를 받아 진행 중인 요청을
            # 정리한 뒤 FastAPI의 종료 처리를 실행할 수 있다.
            server.run(sockets=[listener])
            return 0 if server.started else 1
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"InfraScope could not start: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
