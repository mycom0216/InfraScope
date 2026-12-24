"""프로세스나 실사용 DB를 건드리지 않고 ASGI 요청·저장·보고서를 함께 검사한다."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import secrets
import asyncio
import httpx
import pytest

from app.main import create_app
from app.store import Ledger
from app.scenarios import catalog

BASE = "http://127.0.0.1:8020"


class LocalClient:
    """동기 pytest 테스트에서 같은 FastAPI 앱에 직접 요청한다. 네트워크 연결은 열지 않는다."""

    def __init__(self, file, read_only=False, credentials=None):
        self.app = create_app(file, read_only=read_only)
        # 최초 실행과 읽기 전용 재시작에서 같은 임시 관리자로 접속한다.
        self.cookies = {}
        self.creds = credentials or {"username":"apitest","password":secrets.token_urlsafe(20)}
        if self.app.state.accounts.setup_code:
            assert self.request("/api/setup","POST",json=dict(self.creds,code=self.app.state.accounts.setup_code)).status_code==201
        login = self.request("/api/login","POST",json=self.creds)
        assert login.status_code==200
        self.cookies = dict(login.cookies)
        self.info = self.request("/api/catalog").json()
        self.rid = self.info["runs"][0]["id"]
        self.url = "/api/runs/" + self.rid

    def request(self, path, method="GET", **params):
        async def call():
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport,base_url=BASE,cookies=self.cookies) as client:
                return await client.request(method, path, **params)
        return asyncio.run(call())

    def add(self, **overrides):
        fields = {"version":0, "frame":3, "body":"담당자 확인", "action":"memo"}
        return self.request(self.url+"/notes","POST",headers={"X-Infra-CSRF":self.info["csrf"]},json=fields|overrides)


@pytest.fixture
def api(tmp_path):
    """각 테스트가 완전히 새로운 기록 저장소에서 시작하도록 한다."""
    return LocalClient(tmp_path/"test.sqlite3")


def test_launch_catalog_and_assets(api):
    """첫 화면, 로컬 정적 파일, 모든 시나리오의 초점 위치를 검사한다."""
    assert api.request("/health").json() == {"ready":True,"runs":6}
    for path in ["/","/static/app.js","/static/style.css","/static/print.js"]:
        res = api.request(path)
        assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    for row in api.info["runs"]:
        run = api.request("/api/runs/"+row["id"]).json()
        assert run["count"]==len(run["frames"]) and 0<=run["focus"]<run["count"]
    assert api.request("/api/runs/invalid").status_code==404


@pytest.mark.parametrize("changes",[
    {"version":-1},{"version":True},{"frame":100},{"frame":-1},{"action":"resolve"},
    {"body":"  "},{"body":"a"*501},{"body":"\u0000"},{"body":None},{"other":1},
])
def test_notes_validation(api,changes):
    """잘못된 기록 요청이 기존 메모 버전을 변경하지 않는지 확인한다."""
    assert api.add(**changes).status_code == 422
    assert api.request(api.url).json()["version"] == 0


def test_two_tabs_compete_for_same_version(api):
    """두 창이 동시에 저장하면 한 창만 성공하고 다른 창은 새 버전을 확인해야 한다."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda v:api.add(body=v).status_code, ["첫째","둘째"]))
    assert sorted(results)==[201,409]
    assert api.add(body="인수인계",action="handover",version=1).json()["version"]==2


def test_read_only_and_restart(tmp_path):
    """재실행 시 기록을 보존하고 읽기 전용 실행에서는 추가 등록을 거부한다."""
    db=tmp_path/"demo.sqlite3"
    a=LocalClient(db)
    assert a.add(body="재기동 전").status_code==201
    b=LocalClient(db,True,a.creds)
    assert not b.info["writable"] and b.add(version=1).status_code==403
    assert b.request(b.url).json()["notes"][0]["body"]=="재기동 전"


def test_report_separation(api):
    """고객용에는 메모가 없어야 하며 기술용도 미래 시점의 메모를 가져오지 않는다."""
    api.add(body="내부메모 <b>점검</b>")
    api.add(version=1,frame=6,body="이후기록")
    def get(kind, i):
        return api.request(f"/reports/{api.rid}/{kind}?frame={i}").text
    customer = get("customer",3)
    assert "고객용 업무" in customer and "내부메모" not in customer and api.rid not in customer
    report = get("technical",3)
    assert "이후기록" not in report and "&lt;b&gt;점검&lt;/b&gt;" in report
    assert "이후기록" in get("technical",6)
    assert api.request(f"/reports/{api.rid}/customer?frame=7").status_code==422


def test_metrics_bound(api):
    """복구 전 시점에서는 대응 중인 구간의 소요 시간을 확정하지 않는다."""
    assert api.request(api.url+"/metrics?frame=3").json()["groups"][0]["elapsed_ms"] is None
    assert api.request(api.url+"/metrics").json()["groups"][0]["elapsed_ms"]>0


def test_local_browser_boundaries(api):
    """출처·호스트·세션 토큰 검사는 내용 파싱보다 앞서야 한다."""
    assert api.request("/",headers={"Host":"other.invalid"}).status_code==400
    assert api.request("/",headers={"Origin":"https://other.invalid"}).status_code==403
    url = api.url+"/notes"
    assert api.request(url,"POST",json={}).status_code==403
    headers={"X-Infra-CSRF":api.info["csrf"]}
    assert api.request(url,"POST",headers=headers,content="text").status_code==415
    assert api.request(url,"POST",headers=headers,json={"body":"a"*8200}).status_code==413


def test_preserve_other_database(tmp_path):
    """다른 도구의 데이터베이스를 열어도 기존 데이터를 변경하지 않는다."""
    path=tmp_path/"other.db"
    db=sqlite3.connect(path)
    db.execute("CREATE TABLE unrelated(x)")
    db.close()
    before=path.read_bytes()
    with pytest.raises(ValueError):
        Ledger(path,catalog())
    assert path.read_bytes()==before


def test_trigger_and_snapshot(tmp_path):
    """메모의 직접 수정·삭제와 원본 프레임 변조를 구분해 검사한다."""
    path=tmp_path/"ledger.db"
    runs=catalog()
    ledger=Ledger(path,runs)
    ledger.append(next(iter(runs)),1,0,"ack","확인")
    with ledger.connection() as db:
        for query in ["DELETE FROM notes","UPDATE notes SET body='수정'"]:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(query)
        db.execute("UPDATE frames SET payload='{}' WHERE idx=0")
    with pytest.raises(ValueError):
        Ledger(path,runs)
