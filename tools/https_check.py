"""루프백에서만 임시 인증서, HTTPS 로그인과 DB당 단일 수집기 동작을 확인한다.

개발 검증 도구다. OpenSSL 실행 파일과 requirements-dev.txt의 패키지가 필요하다.
기존 계정·설정·인증서 저장소를 건드리지 않고 임시 폴더에 만든 자료만 사용한다.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.auth import Accounts, Credentials
from app.scenarios import catalog
from app.store import Ledger


def check(folder: Path, openssl: str, executable: Path | None):
    """자체 서명한 테스트 인증서를 이 프로세스의 전용 검증 컨텍스트에서만 신뢰한다."""
    db, crt, key = [folder / name for name in ("trial.sqlite3", "demo.crt", "demo.key")]
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "1", "-keyout", str(key), "-out", str(crt),
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, timeout=20, stderr=subprocess.DEVNULL)
    users = Accounts(Ledger(db, catalog()))
    credentials = Credentials(username="demo", password=secrets.token_urlsafe(24))
    users.add(credentials, code=users.setup_code)
    # HTTPS 접속는 고정 포트가 필요하다. 기존 서비스와 충돌하면 검사를 실패시킨다.
    host = "127.0.0.1"
    with socket.socket() as listener:
        listener.bind((host, 0))
        port = listener.getsockname()[1]
    url = f"https://{host}:{port}"
    command = [str(executable.resolve(strict=True))] if executable else [sys.executable, "-X", "utf8", "launcher.py"]
    command.extend(["--no-browser", "--db", str(db)])
    server = subprocess.Popen(command+["--server-name", host, "--bind", host, "--port", str(port),
                             "--tls-cert", str(crt), "--tls-key", str(key)], cwd=ROOT)
    try:
        # verify=False를 쓰지 않는다. 인증서의 IP와 발급자를 확인한 요청만 성공으로 간주한다.
        trust = ssl.create_default_context(cafile=str(crt))
        with httpx.Client(base_url=url, verify=trust, trust_env=False, timeout=5) as client:
            deadline = time.monotonic() + 40
            while True:
                try:
                    ready = client.get("/health")
                    assert ready.json()["ready"]
                    break
                except httpx.ConnectError:
                    if server.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(0.2)
            assert client.get("/api/live").status_code == 401
            response = client.post("/api/login", json=credentials.model_dump(), headers={"Origin":url})
            assert response.status_code == 200
            cookie = response.headers["set-cookie"].lower()
            assert cookie.startswith("__host-infrascope=") and "secure" in cookie and "httponly" in cookie
            assert client.get("/api/session").json()["role"] == "admin"
            assert client.get("/api/live").status_code == 200
            # 두 번째 실행기는 같은 DB에 추가 관측을 기록하기 전에 종료되어야 한다.
            duplicate = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=25)
            assert duplicate.returncode == 1 and b"DB lock unavailable" in duplicate.stderr
            assert client.get("/api/live").status_code == 200
            print("OK | verified HTTPS loopback | 401 -> login -> 200 | Secure cookie | duplicate stopped")
    finally:
        # 이 검사에서 만든 서버만 종료한다. Windows 가상환경과 단일 EXE는 자식 프로세스를 사용한다.
        if server.poll() is None:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(server.pid), "/T", "/F"], check=True)
            else:
                server.terminate()
        server.wait(15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl", default="openssl")
    parser.add_argument("--binary", type=Path)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as workspace:
        check(Path(workspace), options.openssl, options.binary)
