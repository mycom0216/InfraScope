"""실시간 수집, 경보 보존, 권한 검사를 같은 SQLite 경로에서 검증한다.

실제 프로젝트 계정과 운영 서비스는 읽지 않는다. HTTP와 TCP는 테스트가 루프백에
직접 띄운 임시 서버만 사용하고, 시간 경계 검사는 대기 없이 관측 시각을 지정한다.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import socketserver
import threading
import time

from fastapi import HTTPException
import pytest

from app.auth import Access, Accounts, Credentials, NewUser
from app.live import Monitor, Target, load_targets, probe
from app.store import Ledger, encode

LOCAL = "127.0.0.1"


class _Handler(BaseHTTPRequestHandler):
    """요청 경로만 기록한다. 헤더와 내부 표시 문구가 관측 기록에 섞이면 안 된다."""

    def log_message(self, *args):
        # 테스트 서버 접근 로그가 실제 운영 사용자 활동처럼 보이지 않도록 끈다.
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        # 지정한 경우에만 응답 헤더 전송을 늦춘다. 실제 소켓 경로에서 지연과 오류를 함께 만든다.
        if delay := getattr(self.server, "delay", 0):
            time.sleep(delay)
        self.send_response(self.server.code)
        self.send_header("X-Internal", "TEST-HEADER")
        if self.server.code == 302:
            self.send_header("Location", "/unexpected")
        self.end_headers()


class _Listener(socketserver.BaseRequestHandler):
    """점검 대상이 받은 데이터를 저장한다. TCP 점검은 연결 후 바로 닫아야 한다."""

    def handle(self):
        self.request.settimeout(3)
        self.server.payload = self.request.recv(1)
        self.server.finished.set()


@contextmanager
def _running(server):
    """이미 포트 0으로 바인딩한 소켓을 유지해 포트 재선점 경쟁을 피한다."""
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(3)
            assert not thread.is_alive()


@pytest.fixture
def web():
    """각 테스트가 직접 응답 코드를 변경할 수 있는 전용 로컬 서버를 준비한다."""
    with _running(HTTPServer((LOCAL, 0), _Handler)) as http:
        http.code, http.paths = 200, []
        target = Target(name="API",kind="http",url=f"http://{LOCAL}:{http.server_port}/internal-lab",
                        slow_ms=60_000)
        yield http, target


@pytest.fixture
def db(tmp_path):
    """표준 앱과 같은 스키마를 만들고 가상의 재생 이력 없이 실시간 데이터만 기록한다."""
    return Ledger(tmp_path / "monitor.sqlite3", {})


@pytest.fixture
def local_target():
    """저장·시계 테스트는 네트워크에 접속하지 않고 같은 키의 가상 관측값을 넣는다."""
    return Target(name="로컬 API",kind="http",url=f"http://{LOCAL}/health")


def _sample(state):
    """시간 연속성 등 네트워크 속도와 무관한 검사를 위한 고정 입력이다."""
    return {"kind":"http","state":state,"code":{"fail":503,"ok":200,"warn":401}[state],
            "error":None if state=="ok" else "http_error","ms":1.2,"slow":False}


def test_http_changes_and_redirects_do_not_leak(web, db):
    """진짜 HTTP 요청으로 상태가 바뀌고 302를 받더라도 두 번째 요청은 없어야 한다."""
    server, target = web
    monitor = Monitor(db, [target], interval=2)
    codes = [200, 401, 302, 503, 503, 200, 200, 200]
    for i, code in enumerate(codes):
        server.code = code
        report = probe(target)
        monitor.record(target, report, monitor.started+i)
    assert server.paths == ["/internal-lab"] * len(codes)
    snap = monitor.snapshot(internal=True, now=monitor.started+len(codes))
    history = snap["targets"][0]["history"]
    assert [item["code"] for item in history] == codes
    assert [item["state"] for item in history] == ["ok","warn","warn","fail","fail","ok","ok","ok"]
    assert len(snap["incidents"]) == 1
    assert snap["incidents"][0]["closed"] == monitor.started+7
    with db.connection() as sql:
        payloads = [row[0] for row in sql.execute("SELECT payload FROM samples")]
    result = json.dumps(snap) + str(payloads)
    for value in ("TEST-HEADER", "internal-lab", "unexpected", LOCAL):
        assert value not in result

    # 이전 버전은 오류 응답이 늦어도 slow=False로 기록했다. 이 때문에 학습 평가에서만
    # 나오던 '게이트웨이 오류와 지연' 조합이 실제 HTTP 수집·저장·추론까지 이어지는지 검사한다.
    from app.diagnosis import facts_from_probe, predict
    server.delay, server.code = 0.1, 502
    stricter = target.model_copy(update={"slow_ms":50})
    monitor.record(stricter, probe(stricter), monitor.started+len(codes)+1)
    current = monitor.snapshot(internal=True, now=monitor.started+len(codes)+2)["targets"][0]["current"]
    assert current["state"] == "fail" and current["code"] == 502 and current["slow"]
    assert {c["key"] for c in predict(facts_from_probe(current))["candidates"]} == {"gateway","latency"}


def test_tcp_connects_without_data():
    """임시 포트에 실제로 접속하며 인증·애플리케이션 데이터를 보내지 않는다."""
    with _running(socketserver.TCPServer((LOCAL,0), _Listener)) as tcp:
        tcp.finished = threading.Event()
        target = Target(name="소켓",kind="tcp",host=LOCAL,port=tcp.server_address[1],slow_ms=60_000)
        result = probe(target)
        assert result["state"] == "ok" and result["code"] is None and result["error"] is None
        assert tcp.finished.wait(3) and tcp.payload == b""


def test_reading_target_file_and_distinct_keys(tmp_path):
    """한글과 UTF-8 BOM을 읽으며 같은 이름이라도 주소나 기대 응답이 바뀌면 별도 키를 사용한다."""
    path = tmp_path/"scope.json"
    data = [{"name":"발주", "kind":"http","url":f"http://{LOCAL}/check","expected":204},
            {"name":"재고", "kind":"tcp","host":"::1","port":9000}]
    path.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8-sig")
    first, second = load_targets(path)
    assert first.expected == 204 and second.host == "::1"
    assert first.key != Target(**(data[0] | {"expected":200})).key
    assert first.key != Target(**(data[0] | {"url":f"http://{LOCAL}/ready"})).key


@pytest.mark.parametrize("content", [
    "[]", "{}", "[", " " * 65537,
    '[{"name":"a","name":"b","kind":"tcp","host":"127.0.0.1","port":9000}]',
    json.dumps([{"name":x,"kind":"tcp","host":LOCAL,"port":9000} for x in ("API","api")]),
    json.dumps([{"name":str(n),"kind":"tcp","host":LOCAL,"port":9000} for n in range(17)]),
])
def test_configuration_file_limits(content,tmp_path):
    """빈 목록, 중복 항목, 읽기 한도 및 대상 수를 검사한다."""
    path = tmp_path/"limits.json"
    path.write_text(content,encoding="utf-8")
    with pytest.raises(ValueError):
        load_targets(path)


@pytest.mark.parametrize("target", [
    {"kind":"http","url":"http://user:TEST-PRIVATE@127.0.0.1"},
    {"kind":"http","url":"http://127.0.0.1/status?key=TEST-PRIVATE"},
    {"kind":"http","url":"http://127.0.0.1/#notes"},
    {"kind":"http","url":"http://127.0.0.1:0/"},
    {"kind":"http","url":"file:///etc"},
    {"kind":"http","url":"http://127.0.0.1/","port":8888},
    {"kind":"tcp","host":"*.invalid","port":80},
    {"kind":"tcp","host":"127.0.0.0/8","port":80},
    {"kind":"tcp","host":"::","port":80},
    {"kind":"tcp","host":LOCAL,"port":"80"},
    {"kind":"tcp","host":LOCAL,"port":65536},
    {"kind":"tcp","host":LOCAL,"port":80,"expected":200},
])
def test_reject_ambiguous_or_sensitive_targets(target,tmp_path):
    """설정 오류에 실제 경로·자격 정보가 노출되지 않아야 한다. 외부 요청은 보내지 않는다."""
    path = tmp_path/"invalid.json"
    path.write_text(json.dumps([{"name":"lab",**target}]),encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        load_targets(path)
    assert "TEST-PRIVATE" not in str(caught.value)


def test_gap_and_future_do_not_preserve_stale_success(db, local_target):
    """마지막 성공이 경계 시간을 넘기면 미확인으로 바뀌고 새 표본부터 다시 센다."""
    m = Monitor(db,[local_target],interval=5)
    start = m.started
    assert m.ttl == 15 and m.snapshot(internal=False)["targets"][0]["stale"]
    for i, state in enumerate(["fail","ok","ok"]):
        m.record(local_target,_sample(state),start+i)
    before = m.snapshot(internal=True, now=start+2+m.ttl)
    assert before["incidents"][0]["streak"] == 2
    for now in [start-2,start+3+m.ttl]:
        after = m.snapshot(internal=True,now=now)
        assert after["incidents"][0]["streak"] == 0
        assert after["incidents"][0]["closed"] is None
        assert after["targets"][0]["current"]["state"]=="unknown"
    m.record(local_target,_sample("ok"),start+3+m.ttl)
    assert m.snapshot(internal=True,now=start+4+m.ttl)["incidents"][0]["streak"]==1


def test_restart_drops_old_streak_but_keeps_history(db, local_target):
    """다시 시작하기 전 2번의 성공과 이후 1번의 성공을 합쳐 복구로 잘못 기록하지 않는다."""
    m = Monitor(db,[local_target],interval=2)
    m.started -= 5
    for i, state in enumerate(["fail","ok","ok"]):
        m.record(local_target,_sample(state),m.started+i)
    m.close()
    reopened = Monitor(Ledger(db.path,{}),[local_target],interval=2)
    snap = reopened.snapshot(internal=True)
    assert snap["targets"][0]["stale"] and len(snap["targets"][0]["history"])==3
    assert snap["incidents"][0]["streak"] == 0
    reopened.record(local_target,_sample("ok"),reopened.started+1)
    incident = reopened.snapshot(internal=True,now=reopened.started+2)["incidents"][0]
    assert incident["streak"]==1 and incident["closed"] is None


def test_repeated_or_reversed_samples_and_warning(db, local_target):
    """동일한 시각·역순은 무시하고 인증 경고가 오면 연속 성공을 끊는다."""
    m = Monitor(db,[local_target],interval=2)
    for tick, state in [(0,"fail"),(1,"ok"),(1,"ok"),(0.5,"ok"),(2,"warn"),(3,"ok")]:
        m.record(local_target,_sample(state),m.started+tick)
    observed = m.snapshot(internal=False,now=m.started+4)
    assert len(observed["targets"][0]["history"]) == 4
    assert observed["incidents"][0]["streak"] == 1


def test_window_and_retention_are_per_target(db,local_target):
    """보관 상한은 대상당 360건이고 화면은 최신 60건을 오래된 순서로 보여 준다."""
    other = Target(name="보조",kind="tcp",host=LOCAL,port=9090)
    m = Monitor(db,[local_target,other],interval=2)
    start = m.started
    # 360번의 디스크 커밋을 피하고 한계에 닿기 직전 DB를 미리 구성한다.
    with db.connection() as sql:
        sql.executemany("INSERT INTO samples(target,at,state,payload) VALUES(?,?,?,?)",
                        [(local_target.key,start+n,"ok",encode(_sample("ok"))) for n in range(360)])
    m.record(other,dict(_sample("ok"),kind="tcp",code=None),start+2)
    m.record(local_target,_sample("ok"),start+360)
    with db.connection() as sql:
        assert sql.execute("SELECT count(*) FROM samples WHERE target=?", (local_target.key,)).fetchone()[0]==360
    primary, secondary = m.snapshot(internal=False,now=start+360)["targets"]
    assert [x["at"] for x in primary["history"]] == [start+n for n in range(301,361)]
    assert len(secondary["history"]) == 1


def test_roles_ack_once_and_record_the_authenticated_user(db, local_target):
    """실제 계정을 만들어 동시 접수, 권한 회수와 인계 기록의 공개 범위를 확인한다."""
    users = Accounts(db)
    owner = Credentials(username="leader",password=secrets.token_urlsafe(24))
    users.add(owner,code=users.setup_code)
    admin = users.current(users.login(owner,LOCAL))

    def member(role):
        """각 역할에 서로 다른 임시 비밀번호와 세션을 부여한다."""
        info = NewUser(username=role,role=role,password=secrets.token_urlsafe(24))
        users.add(info,actor=admin)
        return users.current(users.login(info,LOCAL))

    operator, viewer = member("operator"), member("viewer")
    m = Monitor(db,[local_target],interval=2)
    m.record(local_target,_sample("fail"),m.started)
    issue = m.snapshot(internal=True)["incidents"][0]["id"]
    with pytest.raises(HTTPException) as wrong:
        m.ack(viewer,issue)
    assert wrong.value.status_code == 403

    def attempt_ack(actor):
        """두 명이 같은 경보를 접수해도 먼저 처리된 한 명만 기록한다."""
        try:
            m.ack(actor,issue)
            return actor.username
        except HTTPException as exc:
            assert exc.status_code == 409
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [x for x in pool.map(attempt_ack, [operator,admin]) if x]
    assert len(winners) == 1
    internal = m.snapshot(internal=True)["incidents"][0]
    assert internal["ack_by"]==winners[0] and internal["closed"] is None
    assert "ack_by" not in m.snapshot(internal=False)["incidents"][0]
    entries = [e for e in users.listing(admin,logs=True) if e["event"]=="incident.ack"]
    assert len(entries)==1 and entries[0]["actor"]==winners[0] and entries[0]["subject"]==str(issue)
    users.update(admin,operator.username,Access(role="viewer",active=True,expected_role="operator",expected_active=True))
    with pytest.raises(HTTPException) as stale:
        m.ack(operator,issue)
    assert stale.value.status_code==403


def test_real_threads_cache_http_host_and_kube_then_stop(web,db):
    """브라우저가 열리지 않아도 첫 관측을 수행하며 종료 뒤 새 관측을 등록하지 않는다."""
    _, target = web

    class Cluster:
        """실제 kubectl을 실행하지 않는다. 전용 kind 테스트는 별도 워크플로에서 수행한다."""
        namespace="lab"

        def snapshot(self):
            return {"namespace":self.namespace,"state":"ok","error":None,"pods":[]}

    m=Monitor(db, [target],interval=30,kube=Cluster())
    assert m.kubernetes()["error"]=="loading"
    m.start()
    try:
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            status=m.snapshot(internal=True)
            if status["host"] and status["targets"][0]["current"]["state"]=="ok" and m.kubernetes()["state"]=="ok":
                break
            time.sleep(0.03)
        else:
            pytest.fail("호스트·HTTP·Kubernetes 초기 수집 실패")
        assert 0<=status["host"]["ram"]<=100 and 0<=status["host"]["disk"]<=100
    finally:
        m.close()
    assert all(not thread.is_alive() for thread in m.threads)
    m.record(target,_sample("fail"),time.time()+1)
    assert not m.snapshot(internal=True)["incidents"]
    m.cluster={**m.cluster,"at":time.time()-100}
    assert m.kubernetes()["state"]=="unknown" and m.kubernetes()["error"]=="stale"
