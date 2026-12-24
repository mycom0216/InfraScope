"""로컬 InfraScope 준비 상태 확인과 선택적인 OS 서비스 실행.

기본 명령은 http://127.0.0.1:8040/ready 한 곳을 검사하고 종료한다. 서비스 모드는
상태를 알리고 앱을 정상 종료하는 역할만 하며 재시작 권한은 OS 관리자에게 둔다.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import threading
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_URL = "http://127.0.0.1:8040/ready"
BOOT_GRACE = 60
CHECK_EVERY = 10
MAX_MISSES = 3


def endpoint(url: str) -> tuple[str, str, int]:
    """타 주소로 전달될 자격 정보나 매개변수 없이 이 PC의 준비 경로만 허용한다."""
    if not url.isascii() or any(ord(ch) < 33 or ord(ch) > 126 or ch in "?#@\\%" for ch in url):
        raise ValueError("허용되는 준비 주소를 확인하세요.")
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost")
            or parsed.path != "/ready" or parsed.netloc.endswith(":") or parsed.port == 0):
        raise ValueError("이 PC의 HTTP 또는 HTTPS /ready 주소가 필요합니다.")
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def ready(url: str) -> bool:
    """정확한 200과 JSON 불리언 true를 함께 요구한다. 3xx와 HTML 로그인 화면은 실패다."""
    scheme, host, port = endpoint(url)
    # 표준 HTTPConnection은 리디렉션을 따라가지 않는다. HTTPS 검증도 기본값 그대로다.
    connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    try:
        with closing(connection(host, port, timeout=3)) as client:
            client.request("GET", "/ready", headers={"Connection": "close", "Accept": "application/json"})
            with client.getresponse() as response:
                if response.status != 200 or response.getheader("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                    return False
                raw = response.read(4097)
                if len(raw) > 4096:
                    return False
                doc = json.loads(raw.decode("utf-8"))
                return isinstance(doc, dict) and doc.get("ready") is True
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        # 실패한 서버의 응답 본문과 인증 정보가 시스템 로그에 들어가지 않는다.
        return False


def service_args(state: Path, config: Path, port: int) -> list[str]:
    """무인 실행기는 기존 로컬 DB와 고정된 설정 파일 이름만 읽는다."""
    db = (state / "history.sqlite3").resolve(strict=True)
    if not db.is_file() or not config.is_dir():
        raise ValueError("서비스 DB와 설정 폴더를 미리 준비하세요.")
    # mode=ro로 열어 오타가 난 빈 DB를 만들지 않고, 초기 코드가 서비스 로그에
    # 출력되지 않도록 관리자 등록이 끝난 DB만 선택한다.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM accounts WHERE active=1 AND role='admin' LIMIT 1").fetchone():
            raise ValueError("서비스 실행 전 활성 관리자가 필요합니다.")
    args = ["--db", str(db), "--no-browser", "--port", str(port)]
    for key in ("targets", "operations", "connectors"):
        path = config / (key + ".json")
        if path.exists():
            if not path.is_file():
                raise ValueError("설정 파일 경로를 확인하세요.")
            args.extend(["--" + key, str(path.resolve())])
    return args


def notify(message: str) -> None:
    """systemd가 넘긴 알림 소켓으로 현재 프로세스의 상태만 보낸다."""
    location = os.environ["NOTIFY_SOCKET"]
    if location.startswith("@"):
        # Linux 추상 소켓 이름의 첫 글자는 실제로는 NUL 바이트다.
        location = "\0" + location[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.settimeout(2)
        channel.sendto(message.encode("ascii"), location)


def health_loop(url: str, windows: bool, stop: threading.Event, failed: threading.Event) -> None:
    """시작 유예와 실행 중 연속 실패를 구분한다. 한 번의 느린 응답으로 재기동하지 않는다."""
    deadline = time.monotonic() + BOOT_GRACE
    announced = False
    misses = 0
    try:
        while not stop.wait(CHECK_EVERY if announced else 1):
            if ready(url):
                if windows:
                    # SCM 래퍼는 이 한 줄만 해석한다. 어떤 외부 명령도 입력받지 않는다.
                    print("INFRASCOPE_READY", flush=True)
                else:
                    notify("WATCHDOG=1" if announced else "READY=1\nWATCHDOG=1")
                announced, misses = True, 0
            elif not announced:
                if time.monotonic() >= deadline:
                    break
            else:
                misses += 1
                if misses >= MAX_MISSES:
                    break
        else:
            return
    except (OSError, KeyError):
        # 서비스 관리자와의 연결이 끊겼다면 관리되지 않는 서버를 남기지 않는다.
        pass
    if not stop.is_set():
        failed.set()
        stop.set()


def read_stop(stop: threading.Event) -> None:
    """Windows 래퍼의 전용 파이프에서 STOP 또는 파이프 종료를 받아 서버에 전달한다."""
    try:
        # 프로세스 종료 중 표준 입력 버퍼의 잠금과 경합하지 않게 전용 파이프를 직접 읽는다.
        if os.read(sys.stdin.fileno(), 64).strip() != b"STOP":
            print("Service control pipe closed.", file=sys.stderr, flush=True)
    finally:
        stop.set()


def supervise(url: str, args: list[str], windows: bool) -> int:
    """서버를 메인 스레드에서 실행해 종료 시 수집기와 DB 잠금을 정상적으로 정리한다."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from launcher import main as launch

    stop, failed = threading.Event(), threading.Event()
    if windows:
        threading.Thread(target=read_stop, args=(stop,), daemon=True).start()
    monitor = threading.Thread(target=health_loop, args=(url, windows, stop, failed), daemon=True)
    monitor.start()
    try:
        exit_code = launch(args, service_stop=stop)
    finally:
        stop.set()
        monitor.join(timeout=5)
    # 서버가 정리 루틴을 모두 실행했더라도 준비 검사로 인해 종료한 경우는 실패다.
    return 1 if failed.is_set() else exit_code


def main(argv: list[str] | None = None) -> int:
    """일회성 검사와 관리 서비스 실행은 동시에 수행하지 않는다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--windows", action="store_true")
    mode.add_argument("--systemd", action="store_true")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--config-dir", type=Path)
    options = parser.parse_args(argv)
    try:
        scheme, host, port = endpoint(options.url)
    except ValueError:
        parser.error("로컬 HTTP(S) /ready 주소를 확인하세요.")
    if not (options.windows or options.systemd):
        status = ready(options.url)
        print("READY" if status else "UNAVAILABLE")
        return 0 if status else 1
    if not (scheme == "http" and host == "127.0.0.1" and options.state_dir and options.config_dir):
        parser.error("서비스 모드에는 로컬 HTTP 주소와 상태·설정 경로가 필요합니다.")
    if options.systemd and (not sys.platform.startswith("linux") or not os.environ.get("NOTIFY_SOCKET")):
        parser.error("systemd의 알림 소켓이 필요합니다.")
    if options.windows and (sys.platform != "win32" or not sys.stdin or sys.stdin.isatty()):
        parser.error("Windows 서비스 래퍼의 제어 파이프가 필요합니다.")
    try:
        args = service_args(options.state_dir, options.config_dir, port)
    except (OSError, ValueError, sqlite3.Error):
        print("Check service DB, active administrator and configuration directory.", file=sys.stderr)
        return 1
    return supervise(options.url, args, options.windows)


if __name__ == "__main__":
    raise SystemExit(main())
