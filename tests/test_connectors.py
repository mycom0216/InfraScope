"""외부 장비나 사용자 자격 정보 없이 연동기 분리, 보존, 실패 처리를 검증한다.

HTTP와 UDP는 이 테스트가 연 루프백을 사용한다. SNMPv3·HTTPS·Docker·PostgreSQL·Prometheus의
독립 프로토콜 실험은 tools/check_connectors.py에서 명시한 경우에만 실행한다.
"""
import json
import secrets
import socket
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app import infra_readers as readers
from app.connectors import Connectors, classify, measure, snapshot_row, syslog_row
from app.infra_config import Agent, Docker, Prometheus, Syslog, read_config


def setup_file(tmp_path, *entries):
    """실제 설정과 같은 JSON 형식을 별도 임시 폴더에 쓴다."""
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def test_examples_do_not_connect_or_expose_settings():
    """구성만 읽을 때는 통신하지 않는다. 미관측 결과는 이름·상태 외에는 빈 값이다."""
    config = Path(__file__).resolve().parents[1] / "examples/connectors.example.json"
    connectors = Connectors(config)
    rows = connectors.snapshot()
    assert {row["kind"] for row in rows} == {"agent", "prometheus", "snmpv3", "syslog", "tls", "postgres", "docker"}
    assert all(row["at"] is None and row["state"] == "unknown" and not row["metrics"] for row in rows)
    assert "127.0.0.1" not in str(rows) and "INFRASCOPE_" not in str(rows)


@pytest.mark.parametrize("entry", [
    dict(kind="agent", host="example.invalid", https=False),
    dict(kind="agent", host="127.0.0.1", port=0),
    dict(kind="agent", host="http://127.0.0.1"),
    dict(kind="prometheus", host="lab", metric="sum(up)"),
    dict(kind="prometheus", host="lab", labels={"__name__": "up"}),
    dict(kind="tls", host="*", warn_days=0),
    dict(kind="postgres", host="lab", database="host=lab", user="tester", password_env="VAR"),
    dict(kind="snmpv3", host="192.0.2.1", user="reader", if_index=1, auth_env="AUTH", priv_env="AUTH"),
    dict(kind="docker", host="lab", container="demo"),
    dict(kind="docker", host="127.0.0.1", container="../demo"),
    dict(kind="syslog", bind="0.0.0.0", source="127.0.0.1"),
    dict(kind="syslog", bind="127.0.0.1", source="127.0.0.0/8"),
])
def test_invalid_scope_is_not_echoed(tmp_path, entry):
    """설정 실수로 원격 평문 연결, 범위 조회, 임의 API 경로, 명령문이 들어오는 것을 차단한다."""
    path = setup_file(tmp_path, dict(name="privateAlias", **entry))
    with pytest.raises(ValueError) as caught:
        read_config(path)
    assert "privateAlias" not in str(caught.value)


def test_duplicates_and_oversized_settings(tmp_path):
    """설정이 조용히 덮어써지거나 하나의 UDP 주소를 두 대상이 열 수 없어야 한다."""
    entry = dict(name="logs", kind="syslog", bind="127.0.0.1", source="127.0.0.1")
    for second in (dict(entry, name="LOGS", port=6601), dict(entry, name="other")):
        with pytest.raises(ValueError):
            read_config(setup_file(tmp_path, entry, second))
    path = setup_file(tmp_path, entry)
    for content in ('[{"name":"x","name":"y"}]', ' ' * 65537):
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            read_config(path)


def test_udp_loopback_redaction_lifecycle(tmp_path):
    """실제 UDP 요청을 수신하고 원문이 남지 않는지, 중복 시작과 종료가 안전한지 확인한다."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        endpoint = reservation.getsockname()
    cfg = dict(kind="syslog", name="log", bind=endpoint[0], source=endpoint[0], port=endpoint[1])
    monitor = Connectors(setup_file(tmp_path, cfg))
    monitor.start()
    monitor.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                sender.sendto(b"<11>internal-user HTTP/1.1 503 key=private", endpoint)
                time.sleep(0.05)
                row = monitor.snapshot()[0]
                if row["state"] == "fail":
                    break
        assert row["metrics"]["errors"] >= 1 and row["logs"][0] == "severity=3 HTTP 503"
        assert "internal-user" not in str(row) and "private" not in str(row)
        # 호출자가 반환 목록을 수정해도 수집기의 캐시와 다른 사용자의 응답은 유지된다.
        row["logs"].clear()
        assert monitor.snapshot()[0]["logs"]
    finally:
        monitor.close()
    assert monitor.snapshot()[0]["state"] == "unknown"
    assert len(monitor._workers) == 1 and not monitor._workers[0].is_alive()


def test_syslog_no_data_and_fixed_labels():
    """최근 수신 창을 벗어나면 정상으로 추정하지 않고 메시지를 제거한다."""
    cfg = Syslog(kind="syslog", name="Lab", source="127.0.0.1", bind="127.0.0.1")
    assert classify(b"<4>database deadlock on sample") == (4, "deadlock")
    assert classify(b"<13>secret 127.0.0.1 no space left on device") == (5, "disk full")
    assert classify(b"<1>timeout") == (1, "timeout")
    assert classify(b"<192>bad") is None and classify(b"<1>" + b"x"*4096) is None
    entries = deque([(20, 4, "deadlock")])
    assert syslog_row(cfg, entries, 321)["state"] == "unknown"
    assert not entries


def test_prometheus_exact_filter_and_no_redirect():
    """HTTP 실습 서버에서 레이블 인코딩과 단일 지표, 302 응답의 미추적을 확인한다."""
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            """첫 응답은 실제 Prometheus 형식이고 다음은 같은 호스트의 다른 경로로 리디렉션한다."""
            calls.append(self.path)
            if len(calls) == 1:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
                    {"metric": {"job": "private"}, "value": [time.time(), "0"]}
                ]}}).encode())
            else:
                self.send_response(302)
                self.send_header("Location", "/should-not-follow")
                self.end_headers()

        def log_message(self, *args):
            """실습 서버의 원문은 검사 로그에 남기지 않는다."""

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            config = Prometheus(kind="prometheus", name="prom", host="127.0.0.1", port=server.server_port,
                                https=False, labels={"job": 'x"y'})
            first = measure(config, {})
            assert first["state"] == "fail" and "private" not in str(first)
            assert measure(config, {})["state"] == "unknown"
            assert len(calls) == 2
            assert parse_qs(urlsplit(calls[0]).query)["query"] == ['up{job="x\\"y"}']
        finally:
            server.shutdown()
            th.join(4)


def test_agent_ignores_internal_fields(monkeypatch):
    """외부 Agent가 임의의 문자열을 추가하더라도 수치만 보존한다."""
    cfg = Agent(kind="agent", name="desk", host="localhost")
    data = dict(cpu=80, ram=91, disk=60, disk_used=600, disk_total=1000, disk_free=380,
                at=time.time(), extra="private")
    monkeypatch.setattr(readers, "json_get", lambda *a: data)
    row = measure(cfg, {})
    assert row["state"] == "warn" and "private" not in str(row)
    data["at"] -= 3600
    assert measure(cfg, {})["state"] == "unknown"
    data.update(cpu=float("nan"), at=time.time())
    assert measure(cfg, {})["metrics"] == {}


def test_docker_two_reads_and_no_container_metadata(monkeypatch):
    """도커의 inspect 응답에 들어 있는 환경 변수·이미지 등을 관제 응답에 복사하지 않는다."""
    cfg = Docker(kind="docker", name="app", host="127.0.0.1", container="web")
    info = {"State": {"Running": True, "StartedAt": "now"}, "RestartCount": 1,
            "Id": "example", "Config": {"Env": ["DO_NOT_SHARE"]}}
    stats = {"cpu_stats": {"cpu_usage": {"total_usage": 100}},
             "memory_stats": {"usage": 300, "limit": 1200}, "id": "example"}
    paths = []

    def fake(config, path):
        """경로를 기록해 컨테이너별 GET 두 개만 사용되는지 검증한다."""
        paths.append(path)
        return info if path.endswith("/json") else stats

    monkeypatch.setattr(readers, "json_get", fake)
    prev = {}
    row = measure(cfg, prev)
    assert row["state"] == "ok" and "DO_NOT_SHARE" not in str(row) and row["metrics"]["ram"] == 25
    assert paths == ["/containers/web/json", "/containers/web/stats?stream=false&one-shot=true"]
    info["State"]["Health"] = {"Status": "unhealthy"}
    assert measure(cfg, prev)["state"] == "fail"
    info["State"]["Running"] = False
    assert measure(cfg, prev)["state"] == "fail" and paths[-1].endswith("/json")


def test_counter_reset_does_not_create_false_rate(monkeypatch):
    """누적량이 감소하거나 통계가 리셋되면 그 구간의 처리량은 보류한다."""
    clock = iter([10, 12, 14, 16])
    monkeypatch.setattr(readers.time, "monotonic", lambda: next(clock))
    previous = {}
    assert readers.rate(previous, {"tx": 9}, 1) == {}
    assert readers.rate(previous, {"tx": 19}, 1) == {"tx": 5}
    assert readers.rate(previous, {"tx": 1}, 1) == {}
    assert readers.rate(previous, {"tx": 50}, 2) == {}


def test_failure_and_stale_cache_do_not_disclose_values(tmp_path, monkeypatch):
    """비밀값, 내부 오류 전문과 오래된 호스트 지표를 반환하지 않는다."""
    value = secrets.token_hex(24)
    cfg = dict(name="host", kind="agent", host="127.0.0.1", interval=60)
    monitor = Connectors(setup_file(tmp_path, cfg))
    agent = monitor.configs[0]

    def fail(_):
        """외부 드라이버가 원문을 예외에 담은 경우를 재현한다."""
        raise RuntimeError(value)

    monkeypatch.setattr(readers, "host_values", fail)
    assert value not in str(measure(agent, {}))
    assert monitor.ttl_for("host") == 180 and monitor.ttl_for("other") == 90
    monitor._publish(agent, snapshot_row(agent, "ok", "stale", {"cpu": 1}, at=time.time()-181))
    stale = monitor.snapshot()[0]
    assert stale["state"] == "unknown" and not stale["metrics"] and stale["at"] is None
