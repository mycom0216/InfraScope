"""운영 환경을 설치하거나 변경하지 않고 상태 검사와 종료 절차를 검증한다."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from app.auth import Accounts, Credentials
from app.store import Ledger
from tools import watchdog


def test_failure_bodies_and_redirects():
    """리디렉션을 따라간 거짓 성공, 큰 응답과 문자열 true를 거부한다."""
    class Endpoint(BaseHTTPRequestHandler):
        def do_GET(self):
            """테스트가 지정한 고정 응답만 제공하고 요청 경로를 기록한다."""
            requests.append(self.path)
            status, data, kind = self.server.reply
            self.send_response(status)
            self.send_header("Content-Type", kind)
            if status == 302:
                self.send_header("Location", "/other")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            """테스트 요청의 주소와 임시 포트를 출력을 통해 공유하지 않는다."""

    requests = []
    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        url = f"http://127.0.0.1:{server.server_port}/ready"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            valid = b'{"ready":true}'
            for code, body, media, ok in (
                    (200, valid, "application/json; charset=utf-8", True),
                    (503, valid, "application/json", False),
                    (302, valid, "application/json", False),
                    (200, valid, "text/html", False),
                    (200, b'{"ready":"true"}', "application/json", False),
                    (200, b'{"ready":false}', "application/json", False),
                    (200, b" "*4097 + valid, "application/json", False),
                    (200, b"{", "application/json", False)):
                server.reply = code, body, media
                assert watchdog.ready(url) is ok
            assert requests == ["/ready"] * 8
        finally:
            server.shutdown()
            worker.join(2)


def test_only_local_readiness_endpoints():
    """범위 밖 요청은 네트워크를 열기 전에 거부한다."""
    assert watchdog.endpoint("https://127.0.0.1:8443/ready") == ("https", "127.0.0.1", 8443)
    assert watchdog.endpoint("http://localhost/ready") == ("http", "localhost", 80)
    for value in ("http://example.invalid/ready", "http://127.0.0.1/health", "http://guest@localhost/ready",
                  "http://localhost/ready?token=test", "http://localhost/ready#", "ftp://localhost/ready",
                  "http://127.0.0.1:0/ready", "http://127.0.0.1:8040/ready\n"):
        with pytest.raises(ValueError):
            watchdog.endpoint(value)


def test_health_loop_waits_for_consecutive_failures(monkeypatch):
    """준비 전 실패와 준비 후 연속 실패를 분리하며 중간 성공 시 실패 횟수를 초기화한다."""
    probes = iter([False, True, False, False, True, False, False, False])
    sent = []
    class Stop:
        """시간을 실제로 기다리지 않고 검사 간격과 시그널 상태만 검증한다."""
        flagged = False

        def wait(self, interval):
            assert interval in (1, watchdog.CHECK_EVERY)
            return self.flagged

        def is_set(self):
            return self.flagged

        def set(self):
            self.flagged = True

    monkeypatch.setattr(watchdog, "ready", lambda url: next(probes))
    monkeypatch.setattr(watchdog, "notify", sent.append)
    stop = Stop()
    failed = threading.Event()
    watchdog.health_loop(watchdog.DEFAULT_URL, False, stop, failed)
    assert stop.is_set() and failed.is_set()
    assert sent == ["READY=1\nWATCHDOG=1", "WATCHDOG=1"]
    assert next(probes, None) is None


def test_service_requires_admin_before_unattended_start(tmp_path):
    """서비스가 새 DB를 만들어 최초 등록 코드를 로그에 남기지 않아야 한다."""
    with pytest.raises(FileNotFoundError):
        watchdog.service_args(tmp_path, tmp_path, 8040)
    Ledger(tmp_path/"history.sqlite3", {})
    with pytest.raises(ValueError):
        watchdog.service_args(tmp_path, tmp_path, 8040)


def test_real_service_worker_start_and_graceful_stop(tmp_path):
    """실제 서버를 임시 DB로 실행한다. 설치 없이 Windows 제어 파이프와 Linux 알림을 검사한다."""
    if sys.platform not in ("win32", "linux"):
        pytest.skip("Windows 또는 Linux용 서비스")
    state = tmp_path / "service state"
    users = Accounts(Ledger(state/"history.sqlite3", {}))
    users.add(Credentials(username="operator", password=secrets.token_urlsafe(22)), code=users.setup_code)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}/ready"
    options = ["--state-dir", str(state), "--config-dir", str(tmp_path), "--url", url]
    environment = os.environ.copy()
    # AF_UNIX 파일 이름은 길이 제한이 낮다. 짧은 임시 폴더를 사용한다.
    with tempfile.TemporaryDirectory() as directory:
        channel = None
        if sys.platform == "linux":
            options.append("--systemd")
            channel = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            address = str(Path(directory) / "notify.sock")
            channel.bind(address)
            channel.settimeout(10)
            environment["NOTIFY_SOCKET"] = address
        else:
            options.append("--windows")
        command = [sys.executable, "-B", "-X", "utf8", "tools/watchdog.py", *options]
        proc = subprocess.Popen(command, cwd=watchdog.ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=environment)
        try:
            deadline = time.monotonic() + 25
            while not watchdog.ready(url):
                assert proc.poll() is None and time.monotonic() < deadline, "서비스 준비 실패"
                time.sleep(0.1)
            if channel is not None:
                assert channel.recv(256) == b"READY=1\nWATCHDOG=1"
                proc.terminate()  # Linux에서는 실제 systemd가 보내는 SIGTERM과 같다.
            else:
                # 최초 /ready 성공 직후에도 supervisor의 첫 주기가 남아 있을 수 있다.
                time.sleep(1.5)
                proc.stdin.write(b"STOP\n")
                proc.stdin.flush()
            out, _ = proc.communicate(timeout=25)
            assert b"setup code" not in out
            if sys.platform == "win32":
                assert b"INFRASCOPE_READY" in out and proc.returncode == 0
            else:
                # Uvicorn은 종료 작업 후 SIGTERM을 원래 처리기로 전달할 수 있다.
                assert proc.returncode in (0, -15)
            assert not watchdog.ready(url)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(10)
            if channel is not None:
                channel.close()
