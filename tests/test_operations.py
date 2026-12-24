"""운영센터의 실제 ASGI 요청, SQLite 이력과 알림 예약을 함께 확인한다.

실습용 사용자와 임시 DB만 사용한다. HTTP/TCP 관측은 명시한 시각의 표본을 직접 넣고,
알림은 메모리에 둔 가짜 발송기로 바꾼다. 실제 사용자에게 메시지를 보내지 않는다.
"""
from datetime import datetime, timezone
import json
import secrets
from types import SimpleNamespace
import time
from unittest.mock import MagicMock

import pytest

from app import dispatch
from app import operations as ops
from app.dispatch import Mail, Policy
from app.live import Monitor, Target
from app.main import create_app
from app.store import Ledger
from test_roles import Browser, credential, enroll

OPS = "/api/ops"
TARGET = Target(name="주문 API", kind="http", url="http://127.0.0.1/health")
SECOND = Target(name="보조 TCP", kind="tcp", host="127.0.0.1", port=9300)


def point(state):
    """두 가지 HTTP 응답과 단순 주의·공백 표본을 구분한다."""
    return dict(kind="http", state=state, code=503 if state == "fail" else 200,
                ms=1.5, slow=state == "warn", error="http_error" if state == "fail" else None)


def at(date):
    """기기 시간대와 상관없이 달력 경계 시험의 기준을 UTC로 통일한다."""
    return int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp())


def prepare(tmp_path, *, policy=None):
    """주기 작업을 시작하지 않아 원하는 표본만 기록되는 SQLite 관제기를 준비한다."""
    return Monitor(Ledger(tmp_path / "events.sqlite3", {}), [TARGET], interval=5, policy=policy)


def test_operations_access_for_each_role_and_readonly(tmp_path):
    """메뉴 노출과 무관하게 각 API가 직접 호출되어도 권한을 확인한다."""
    path = tmp_path / "private.sqlite3"
    app = create_app(path, targets=[TARGET, SECOND], policy=Policy(edges=[[TARGET.name, SECOND.name]]))
    owner, credentials = enroll(app)
    reader = owner.add(credential("reader"), "viewer")
    operator = owner.add(credential("worker"), "operator")
    for url in (OPS, OPS + "/tickets/1", OPS + "/report", OPS + "/analysis"):
        assert Browser(app).call(url).status_code == 401
        assert reader.call(url).status_code == 403
    assert reader.call("/ops").status_code == 403
    assert reader.call(OPS + "/feedback", {}).status_code == 403
    details = operator.call(OPS).json()
    assert details["edges"] == [[TARGET.name, SECOND.name]]
    assert {row["key"] for row in details["nodes"]} == {TARGET.key, SECOND.key}
    assert details["storage"] == "SQLite"
    assert operator.call(OPS + "/analysis?source=" + TARGET.key).status_code == 404
    assert operator.call(OPS + "/report?period=quarterly").status_code == 422
    assert operator.call(OPS + "/tickets/0").status_code == 422
    assert operator.call(OPS + "/tickets/1", {}, headers={"X-Infra-CSRF": ""}).status_code == 403
    readonly = Browser(create_app(path, targets=[TARGET], read_only=True))
    readonly.login(credentials)
    assert readonly.call(OPS).status_code == 200
    for url in ("/maintenance", "/maintenance/1/cancel", "/feedback", "/tickets/1"):
        assert readonly.call(OPS + url, {}).status_code == 403


def test_ticket_conflict_recovery_and_completion(tmp_path):
    """새 경보를 담당자가 처리한 뒤 실제 복구를 확인하고 조치 이력을 마무리한다."""
    app = create_app(tmp_path / "case.sqlite3", targets=[TARGET])
    owner, _ = enroll(app)
    watcher = owner.add(credential("oncall"), "operator")
    monitor = app.state.monitor
    start = monitor.started
    for tick in (1, 2):
        monitor.record(TARGET, point("fail"), start + tick)
    tasks = owner.call(OPS).json()["tickets"]
    assert len(tasks) == 1 and tasks[0]["status"] == "open" and tasks[0]["severity"] == "Critical"
    number = tasks[0]["incident"]
    url = f"{OPS}/tickets/{number}"
    change = dict(status="working", detail="연결 점검", severity="Major", version=0)
    assert watcher.call(OPS + "/tickets/1234", change).status_code == 404
    assert owner.call(url, dict(change, status="archived")).status_code == 403
    assert watcher.call(url, dict(change, status="done")).status_code == 409
    assert watcher.call(url, dict(change, detail="   ")).status_code == 422
    assert watcher.call(url, change).json()["version"] == 1
    assert owner.call(url, change).status_code == 409
    # 조치 기록은 접수 표시만 바꾸며 연속 정상 3회가 오기 전에 복구를 선언하지 않는다.
    incident = monitor.snapshot(internal=True, now=start+2)["incidents"][0]
    assert incident["ack_by"] == "oncall" and incident["closed"] is None
    for tick in (3, 4, 5):
        monitor.record(TARGET, point("ok"), start + tick)
    ticket = watcher.call(OPS).json()["tickets"][0]
    assert ticket["recovered"] == start + 5 and ticket["finished"] is None and ticket["version"] == 2
    assert watcher.call(url, dict(change, version=1, status="done")).status_code == 409
    assert watcher.call(url, dict(change, version=2, status="done")).status_code == 200
    assert owner.call(url, dict(change, version=3)).status_code == 409
    assert [e["action"] for e in owner.call(url).json()] == ["open", "working", "recovered", "done"]


def test_ticket_ack_and_removed_target_archive(tmp_path):
    """제거된 대상의 미해결 티켓은 관리자가 보관할 수 있으나 복구로 집계할 수 없다."""
    path = tmp_path / "archive.sqlite3"
    old = create_app(path, targets=[TARGET])
    manager, account = enroll(old)
    credentials = credential("operator")
    writer = manager.add(credentials, "operator")
    source = old.state.monitor
    source.record(TARGET, point("fail"), time.time())
    assert writer.call("/api/incidents/1/ack", {}).status_code == 200
    assert manager.call(OPS).json()["tickets"][0]["owner"] == "operator"
    source.close()
    new = create_app(path, targets=[SECOND])
    writer, manager = Browser(new), Browser(new)
    writer.login(credentials)
    manager.login(account)
    row = manager.call(OPS).json()["tickets"][0]
    assert not row["managed"] and row["name"] == TARGET.name
    change = dict(status="archived", detail="관제 종료 승인", severity="Minor", version=row["version"])
    assert writer.call(OPS + "/tickets/1", change).status_code == 403
    assert manager.call(OPS + "/tickets/1", change).status_code == 200
    finished = manager.call(OPS).json()["tickets"][0]
    assert finished["finished"] is not None and finished["recovered"] is None
    assert manager.call(OPS + "/report").json()["recoveries"] == 0


def test_maintenance_boundaries_and_cancel(tmp_path, monkeypatch):
    """점검 시작·종료 경계와 시간 중첩을 검증하고 취소 전의 관측은 점검으로 유지한다."""
    app = create_app(tmp_path / "plan.sqlite3", targets=[TARGET])
    owner, _ = enroll(app)
    monitor = app.state.monitor
    base = time.time()
    monkeypatch.setattr(ops, "time", SimpleNamespace(time=lambda: base))
    url = OPS + "/maintenance"
    item = dict(target=TARGET.key, starts=base+10, ends=base+40, detail="배포 점검")
    assert owner.call(url, dict(item, target="missing")).status_code == 422
    assert owner.call(url, dict(item, ends=base+60*ops.DAY)).status_code == 422
    assert owner.call(url, item).status_code == 201
    assert owner.call(url, dict(item, starts=base+39)).status_code == 409
    assert owner.call(url, dict(item, starts=base+40, ends=base+60)).status_code == 201
    monitor.record(TARGET, point("fail"), base+10)
    assert not owner.call(OPS).json()["tickets"]
    values = monitor.snapshot(internal=True, now=base+11)["targets"][0]
    assert values["current"]["state"] == "maintenance" and values["current"]["observed"] == "fail"
    monkeypatch.setattr(ops, "time", SimpleNamespace(time=lambda: base+20))
    assert owner.call(url + "/1/cancel", {}).status_code == 200
    assert owner.call(url + "/1/cancel", {}).status_code == 409
    with monitor.ledger.connection() as db:
        assert ops.window_active(db, TARGET.key, base+10)
        assert not ops.window_active(db, TARGET.key, base+20)
        assert ops.window_active(db, TARGET.key, base+40)
        assert not ops.window_active(db, TARGET.key, base+60)
    monitor.record(TARGET, point("fail"), base+21)
    assert len(owner.call(OPS).json()["tickets"]) == 1


@pytest.mark.parametrize(("cancel_at", "recovered"), [(None, False), (2.5, True), (3.5, False)])
def test_short_maintenance_between_samples(tmp_path, cancel_at, recovered):
    """두 관측 사이 짧은 점검은 성공 연속성을 끊는다. 시작 전 취소된 일정은 영향이 없다."""
    m = prepare(tmp_path)
    base = m.started
    with m.ledger.connection() as db:
        db.execute("""INSERT INTO maintenance(target,starts,ends,reason,actor,cancelled)
                    VALUES(?,?,?,?,?,?)""", (TARGET.key, base+3, base+4, "시험", "owner",
                                            base+cancel_at if cancel_at else None))
    for tick, state in [(0, "fail"), (1, "ok"), (2, "ok"), (5, "ok")]:
        m.record(TARGET, point(state), base+tick)
    row = m.snapshot(internal=True, now=base+5)["incidents"][0]
    assert (row["closed"] is not None) is recovered
    assert row["streak"] == (3 if recovered else 1)


@pytest.mark.parametrize(("period", "now", "previous", "start", "end"), [
    ("daily", "2025-01-01", True, "2024-12-31", "2025-01-01"),
    ("weekly", "2025-01-01", False, "2024-12-30", "2025-01-06"),
    ("weekly", "2025-01-06", True, "2024-12-30", "2025-01-06"),
    ("monthly", "2024-03-01", True, "2024-02-01", "2024-03-01"),
    ("monthly", "2025-01-01", True, "2024-12-01", "2025-01-01"),
])
def test_utc_periods(period, now, previous, start, end):
    """현지 표준시가 달라도 윤일과 연말·연초 및 월요일 경계를 일관되게 해석한다."""
    assert ops.bounds(period, at(now), previous) == (at(start), at(end))


def test_sla_exclusions_mttr_mtbf_and_publication(tmp_path):
    """미확인·계획 점검과 서로 다른 대상의 장애는 분모와 복구 간격에 섞이지 않아야 한다."""
    m = prepare(tmp_path)
    base = at("2025-06-01")
    with m.ledger.connection() as db:
        ops.register(db, [SECOND])
        for state in ("ok", "warn", "fail", "unknown"):
            ops.count_sample(db, TARGET.key, base, state, False)
        ops.count_sample(db, TARGET.key, base, "fail", True)
        ops.count_sample(db, SECOND.key, base, "fail", True)
        ops.count_sample(db, SECOND.key, base + ops.DAY, "ok", False)
        for n, (key, start, stop) in enumerate([(TARGET.key, 10, 20), (TARGET.key, 80, 100),
                                                (SECOND.key, 30, None), (SECOND.key, ops.DAY, None)], 1):
            db.execute("""INSERT INTO tickets(incident,target,opened,recovered,severity,status,summary)
                       VALUES(?,?,?,?,'Major','open','test')""",
                       (n, key, base+start, base+stop if stop is not None else None))
        result = ops.report(db, "daily", base, 70)
        services = {s["name"]: s for s in result["services"]}
        row = services[TARGET.name]
        assert (row["good"], row["total"], row["excluded"]) == (2, 3, 1)
        assert row["availability"] == pytest.approx(200/3) and not row["met"]
        assert services[SECOND.name]["availability"] is None and services[SECOND.name]["met"] is None
        assert result["incidents"] == 3 and result["recoveries"] == 2
        assert result["mttr"] == 15 and result["mtbf"] == 60 and result["gaps"] == 1
    # 재기동으로 두 번 발행해도 같은 기간을 다시 쓰거나 소급해서 목표를 변경하지 않는다.
    ops.publish_reports(m.ledger, 70, now=base + ops.DAY)
    ops.publish_reports(m.ledger, 95, now=base + ops.DAY)
    with m.ledger.connection() as db:
        assert db.execute("SELECT count(*) FROM reports").fetchone()[0] == 3
        saved = db.execute("SELECT payload FROM reports WHERE period='daily' AND start=?", (base,)).fetchone()
        assert json.loads(saved[0]) == result


def test_feedback_only_real_stored_values(tmp_path):
    """클라이언트가 표본을 만들 수 없도록 실제 보존 시점과 임계치를 서버에서 확인한다."""
    app = create_app(tmp_path / "ratings.sqlite3", targets=[TARGET])
    owner, _ = enroll(app)
    m = app.state.monitor
    recent = int(time.time()) - 1
    for index in range(13):
        ops.telemetry(m.ledger, "host", dict(at=recent-60+index*5, cpu=80 if index == 12 else 20, ram=35, disk=60))
    # 같은 시점 데이터가 다시 들어와도 먼저 저장한 80%가 살아 있어야 한다.
    ops.telemetry(m.ledger, "host", dict(at=recent, cpu=10, ram=10, disk=10))
    path = OPS + "/feedback"
    entry = dict(source="host", metric="cpu", at=recent, actual=True)
    assert owner.call(path, dict(entry, at=recent-5)).status_code == 409
    assert owner.call(path, dict(entry, at=recent+1)).status_code == 409
    assert owner.call(path, dict(entry, value=50)).status_code == 422
    assert owner.call(path, entry).status_code == 201
    assert owner.call(path, dict(entry, actual=False)).status_code == 409
    analysis = owner.call(OPS + "/analysis").json()
    assert analysis["comparison"]["evaluated"] == 1
    scores = {item["key"]: item for item in analysis["comparison"]["models"]}
    assert scores["mad"]["tp"] == 1 and scores["fixed"]["fn"] == 1


def test_alarm_delivery_order_and_retries(tmp_path, monkeypatch):
    """발생 알림이 재시도 중이면 동일 경보의 복구 알림을 먼저 전송하지 않는다."""
    policy = Policy(slack_env="TEMP_ENDPOINT")
    m = prepare(tmp_path, policy=policy)
    base = m.started
    for tick, state in enumerate(("fail", "fail", "ok", "ok", "ok")):
        m.record(TARGET, point(state), base+tick)
    with m.ledger.connection() as db:
        dispatch.queue(db, policy, 1, "장애", base, TARGET.name, "Critical")
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 2
    calls = []

    def send(_, channel, body):
        """외부 HTTP 호출이나 실제 발송 없이 첫 요청만 실패시킨다."""
        calls.append((channel, body))
        if len(calls) == 1:
            raise OSError("fixture")

    monkeypatch.setattr(dispatch, "send", send)
    assert dispatch.deliver_one(m.ledger, policy, now=base+5)
    assert not dispatch.deliver_one(m.ledger, policy, now=base+19)
    assert dispatch.deliver_one(m.ledger, policy, now=base+20)
    assert dispatch.deliver_one(m.ledger, policy, now=base+20)
    assert not dispatch.deliver_one(m.ledger, policy, now=base+21)
    assert [body.split()[-1] for _, body in calls] == ["장애", "장애", "복구"]
    assert all(TARGET.url not in body for _, body in calls)


def test_retry_exhaustion_and_disabled_channel(tmp_path, monkeypatch):
    """전송이 계속 실패할 때 대기 시간을 늘리고 종료한다. 비활성 채널의 남은 예약은 취소한다."""
    policy = Policy(discord_env="DISCORD_FIXTURE")
    m = prepare(tmp_path, policy=policy)
    secret = secrets.token_hex(20)
    fake = MagicMock(side_effect=RuntimeError(secret))
    monkeypatch.setattr(dispatch, "send", fake)
    with m.ledger.connection() as db:
        dispatch.queue(db, policy, 1, "장애", 1, "실습", "Major")
    for tick in [1, 16, 46, 106, 226]:
        assert dispatch.deliver_one(m.ledger, policy, tick)
    assert not dispatch.deliver_one(m.ledger, policy, 999)
    with m.ledger.connection() as db:
        row = dict(db.execute("SELECT * FROM outbox").fetchone())
        assert row["state"] == "failed" and row["attempts"] == 5 and secret not in str(row)
        dispatch.queue(db, policy, 2, "장애", 500, "실습", "Major")
    assert dispatch.deliver_one(m.ledger, Policy(), 999)
    with m.ledger.connection() as db:
        assert db.execute("SELECT state FROM outbox WHERE incident=2").fetchone()[0] == "cancelled"
    assert fake.call_count == 5


def test_notification_formats_with_mock_transports(monkeypatch):
    """전송 계층을 완전히 대체하고 웹훅 JSON 형식과 메일의 TLS 시작 순서만 검증한다."""
    mail = Mail(host="mail.invalid", sender="sender@example.invalid", recipient="team@example.invalid",
                user_env="MOCK_USER", password_env="MOCK_PASS")
    policy = Policy(slack_env="MOCK_SLACK", discord_env="MOCK_DISCORD", email=mail)
    https, smtp = MagicMock(), MagicMock()
    monkeypatch.setattr(dispatch.http.client, "HTTPSConnection", https)
    monkeypatch.setattr(dispatch.smtplib, "SMTP", smtp)
    monkeypatch.setenv("MOCK_USER", "test")
    monkeypatch.setenv("MOCK_PASS", secrets.token_hex(16))
    monkeypatch.setenv("MOCK_SLACK", "https://hooks.slack.com/services/dummy")
    monkeypatch.setenv("MOCK_DISCORD", "https://discord.com/api/webhooks/dummy")
    response = https.return_value.getresponse.return_value.__enter__.return_value
    response.status = 204
    for channel, key in [("slack", "text"), ("discord", "content")]:
        dispatch.send(policy, channel, "실습")
        payload = json.loads(https.return_value.request.call_args.kwargs["body"])
        assert payload[key] == "실습"
        if channel == "discord":
            assert payload["allowed_mentions"] == {"parse": []}
    response.status = 429
    with pytest.raises(OSError):
        dispatch.send(policy, "slack", "실습")
    monkeypatch.setenv("MOCK_DISCORD", "https://example.invalid/api/webhooks/dummy")
    with pytest.raises(ValueError):
        dispatch.send(policy, "discord", "실습")
    dispatch.send(policy, "email", "실습")
    assert [call[0] for call in smtp.return_value.__enter__.return_value.method_calls] == [
        "starttls", "login", "send_message"]
