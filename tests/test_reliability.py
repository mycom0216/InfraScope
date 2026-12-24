"""2.0에서 재현된 장애를 다시 만들고 화면에 도달하기 전의 값까지 검증한다."""
from unittest.mock import MagicMock, patch
import socket
import ssl

import pytest

import launcher
from app import diagnosis as ai
from app.kube import _deployment
from app.live import Monitor, Target, probe
from app.store import Ledger


def target(limit=800):
    """같은 서비스의 지연 기준만 바꾼 두 버전을 만든다. 실제 연결은 하지 않는다."""
    return Target(name="API", kind="http", url="http://127.0.0.1/health", slow_ms=limit)


def test_failed_collection_breaks_recovery(tmp_path):
    """DB에 저장할 수 없던 한 주기가 있어도 성공 횟수를 그대로 이어서는 안 된다."""
    t = target()
    monitor = Monitor(Ledger(tmp_path/"test.db", {}), [t], 5)
    for i, state in enumerate(("fail", "ok", "ok")):
        monitor.record(t, {"state": state}, monitor.started+i*5)
    monitor.cycle(t.key, lambda: (_ for _ in ()).throw(OSError("synthetic storage error")))
    assert monitor.snapshot(internal=True, now=monitor.started+15)["incidents"][0]["streak"] == 0
    for i in (4, 5, 6):
        at = monitor.started+i*5
        monitor.cycle(t.key, lambda: monitor.record(t, {"state":"ok"}, at))
        event = monitor.snapshot(internal=True, now=at)["incidents"][0]
        assert event["streak"] == i-3
        assert (event["closed"] is not None) == (i == 6)


def test_threshold_change_keeps_incident(tmp_path):
    """경보가 열린 상태에서 정책만 수정하면 같은 경보와 이전 기준을 모두 보존한다."""
    ledger = Ledger(tmp_path/"test.db", {})
    first = Monitor(ledger, [target()], 5)
    first.record(target(), {"state":"fail"}, first.started)
    second = Monitor(ledger, [target(900)], 5)
    second.record(target(900), {"state":"fail"}, second.started+1)
    data = second.snapshot(internal=True, now=second.started+2)
    assert [row["id"] for row in data["incidents"]] == [1]
    assert [row["slow_ms"] for row in data["targets"][0]["history"]] == [800, 900]


def test_model_failure_isolated_from_service(tmp_path, monkeypatch):
    """진단 모델이 없으면 엄격 점검만 실패하고 기본 관제는 시작할 수 있다."""
    monkeypatch.setattr(ai, "MODEL_PATH", tmp_path/"missing.json")
    ai._load.cache_clear()
    args = ["--no-browser", "--db", str(tmp_path/"test.db")]
    assert launcher.main([*args, "--check"]) == 1
    def ready(server, **kwargs):
        # 서빙 루프 진입 직전에 관제 API가 생성됐는지만 확인한다.
        server.started = True
        assert server.config.app.state.monitor is not None
    with patch.object(launcher.LocalServer,"run",ready):
        assert launcher.main(args) == 0
    assert ai.predict(["forecast_503","ai_refused"])["status"] == "abstain"


def test_rollout_failure_despite_available_service():
    """기존 복제본이 트래픽을 받아도 새 버전의 배포 기한 초과를 숨기지 않는다."""
    status = dict(observedGeneration=2, readyReplicas=1, availableReplicas=1, updatedReplicas=1,
                  conditions=[dict(type="Progressing", status="False", reason="ProgressDeadlineExceeded")])
    row = _deployment(dict(metadata=dict(generation=2), spec=dict(replicas=1), status=status))
    assert row["state"]=="fail" and row["available"]==1 and row["rollout"]=="deadline"

    # 같은 세대에서 배포가 진행 중인 경우와 명시적인 실패 조건을 구분한다.
    # 기존 버전이 일부 요청을 받을 수 있어도 새 버전의 배포 성공으로 해석하면 안 된다.
    status["conditions"] = [dict(type="Progressing", status="True", reason="ReplicaSetUpdated")]
    updating = _deployment(dict(metadata=dict(generation=2), spec=dict(replicas=2), status=status))
    assert updating["state"]=="warn" and updating["rollout"]=="updating"
    assert not ai.facts_from_deployment(updating)
    status["conditions"] = [dict(type="ReplicaFailure", status="True")]
    failed = _deployment(dict(metadata=dict(generation=2), spec=dict(replicas=2), status=status))
    assert failed["rollout"]=="failed" and failed["state"]=="fail"
    assert "deployment_unavailable" in ai.facts_from_deployment(failed)


@pytest.mark.parametrize("metadata", [{"generation":2}, {"generation":1,"deletionTimestamp":"now"}])
def test_transitional_deployment_is_not_diagnosed(metadata):
    """이전 세대이거나 삭제 중인 자료를 새 목표와 비교해 부족으로 판정하지 않는다."""
    row = _deployment(dict(metadata=metadata, spec={"replicas":3}, status={"observedGeneration":1}))
    assert row["state"] == "warn" and not ai.facts_from_deployment(row)


@pytest.mark.parametrize("result,expected", [
    (429,"quota"), (502,"gateway"), (404,"route"), (401,"access"), (504,"gateway"),
    (socket.gaierror(), "dns"), (ssl.SSLError(), "tls"), (TimeoutError(),"latency"),
])
def test_error_can_also_be_slow(result,expected):
    """합성 평가 중 과거 수집기로 만들지 못한 8개 조합을 실제 변환 경로에 통과시킨다."""
    conn = MagicMock()
    if isinstance(result,int):
        conn.getresponse.return_value.__enter__.return_value.status = result
    else:
        conn.request.side_effect = result
    with patch("app.live.http.client.HTTPConnection",return_value=conn), \
         patch("app.live.time.monotonic",side_effect=[10,11.5]):
        item = probe(target())
    assert item["slow"] and item["error"] and item["ms"]==1500
    candidates = ai.predict(ai.facts_from_probe(item))["candidates"]
    assert {x["key"] for x in candidates} == {expected, "latency"}


def test_http_error_excluded_from_available_count(tmp_path):
    """상태 표시와 SLA를 분리한다. 401과 정상 응답 지연은 같은 주의라도 의미가 다르다."""
    from app.operations import report
    ledger=Ledger(tmp_path/"trial.db",{})
    monitor=Monitor(ledger,[target()],5)
    at=1767225600
    for n,sample in enumerate([dict(state="warn",error="http_error",code=401),
                               dict(state="warn",error=None,code=200,slow=True),dict(state="unknown")]):
        monitor.record(target(),sample,at+n)
    with ledger.connection() as db:
        item=report(db,"daily",at,99.9)["services"][0]
        assert (item["total"],item["availability"],item["unknown"])==(2,50.0,1)


def test_slow_intervals_are_independent(tmp_path):
    """일반 5초 점검과 120초마다 오는 Agent 표본의 공백 기준을 구별한다."""
    from types import SimpleNamespace
    connectors=SimpleNamespace(snapshot=lambda:[dict(name="agent1",kind="agent")],ttl_for=lambda name:360)
    monitor=Monitor(Ledger(tmp_path/"trial.db",{}),[],5,connectors=connectors)
    node=monitor.extra[0]
    for n,state in enumerate(["fail","ok","ok","ok"]):
        monitor.external(node,dict(at=monitor.started+n*120,state=state))
    with monitor.ledger.connection() as db:
        assert db.execute("SELECT recovered FROM tickets").fetchone()[0]==monitor.started+360


def test_readiness_distinguishes_collector_from_endpoint(tmp_path):
    """업무 응답 장애가 정상 동작 중인 관제 서버를 재시작시키지 않도록 분리한다."""
    import time
    from app.main import create_app
    from test_roles import Browser
    app=create_app(tmp_path/"ready.db", targets=[target()])
    browser=Browser(app)
    m=app.state.monitor
    assert browser.call("/ready").status_code==503
    m.host={"at":time.time()}
    m.record(target(),dict(state="fail"),time.time())
    assert browser.call("/ready").status_code==200
    m.host["at"]-=m.ttl+1
    assert browser.call("/ready").status_code==503


def test_runtime_model_reload_requires_admin(tmp_path):
    """사용자 등급 검사를 거친 후에만 서버에 동봉된 모델을 다시 읽는다."""
    from app.main import create_app
    from test_roles import enroll,credential
    app=create_app(tmp_path/"reload.db")
    admin,_=enroll(app)
    operator=admin.add(credential("operator3"),"operator")
    url="/api/admin/model/reload"
    assert operator.call(url,{}).status_code==403
    assert admin.call(url,{}).json()=={"ready":True}
