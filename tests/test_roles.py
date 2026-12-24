"""임시 DB의 계정만 사용하는 권한 회귀 검사. 네트워크나 실제 사용자 파일을 열지 않는다."""
import asyncio
import secrets
import time

import httpx
import pytest

from app.auth import digest
from app.live import Target
from app.main import create_app

LOCAL = "http://127.0.0.1:8020"


def credential(name):
    """테스트를 실행할 때마다 새로 생성한다. 고정 시연 비밀번호를 배포하지 않는다."""
    return {"username":name, "password":secrets.token_urlsafe(24)}


class Browser:
    """ASGI 전송 계층으로 창마다 별도의 쿠키와 CSRF 상태를 관리한다."""

    def __init__(self, app, base=LOCAL):
        self.app = app
        self.base = base
        self.cookies = httpx.Cookies()
        self.csrf = ""

    def call(self, path, data=None, *, headers=None):
        """로그인 응답의 쿠키 설정을 다음 요청에 적용하되 인증 정보는 출력하지 않는다."""
        async def send():
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport,base_url=self.base,cookies=self.cookies) as client:
                if data is None:
                    result = await client.get(path)
                else:
                    request_headers = {"X-Infra-CSRF":self.csrf, **(headers or {})}
                    result = await client.post(path,json=data,headers=request_headers)
                self.cookies = client.cookies
                return result
        return asyncio.run(send())

    def login(self, account):
        """서버가 새로 발행한 세션과 토큰을 함께 사용한다."""
        result = self.call("/api/login",account)
        assert result.status_code == 200
        info = self.call("/api/session").json()
        assert info["username"] == account["username"] and info["csrf"]
        self.csrf = info["csrf"]
        return result

    def add(self, account, role):
        """계정 생성 API와 로그인 경로 모두 실제 로직을 이용한다."""
        assert self.call("/api/admin/users",dict(account,role=role)).status_code == 201
        other = Browser(self.app)
        other.login(account)
        return other


def enroll(app):
    """초기 등록 후 관리자와 임시 자격 정보를 반환한다."""
    manager = Browser(app)
    account = credential("owner")
    creation = manager.call("/api/setup", dict(account,code=app.state.accounts.setup_code))
    assert creation.status_code == 201
    manager.login(account)
    return manager, account


def test_setup_code_is_private_and_single_use(tmp_path):
    """공개 응답에는 등록 가능 여부만 보여 주고 관리자 최초 등록은 한 번만 허용한다."""
    app = create_app(tmp_path/"first.sqlite3")
    browser = Browser(app)
    code = app.state.accounts.setup_code
    session = browser.call("/api/session")
    assert session.json()["setup"] and code not in session.text
    for path in ("/api/catalog","/api/live","/api/kubernetes","/api/admin/audit"):
        assert browser.call(path).status_code == 401
    account = credential("owner")
    result = browser.call("/api/setup",dict(account,code=secrets.token_urlsafe(18)))
    assert result.status_code == 403 and account["password"] not in result.text
    assert browser.call("/api/setup",dict(account,code=code)).status_code==201
    assert not browser.call("/api/session").json()["setup"]
    assert browser.call("/api/setup",dict(credential("second"),code=code)).status_code in (403,409)


def test_expired_code_and_validation_redaction(tmp_path):
    """설정 코드의 만료와 형식 오류를 구분하고 잘못된 입력을 응답에 되돌려주지 않는다."""
    app = create_app(tmp_path/"setup.sqlite3")
    client = Browser(app)
    access = app.state.accounts
    account = credential("owner")
    access.deadline = time.monotonic()-1
    assert client.call("/api/setup",dict(account,code=access.setup_code)).status_code == 403
    result = client.call("/api/setup",dict(account,code=access.setup_code,role="admin"))
    assert result.status_code==422
    assert account["password"] not in result.text and access.setup_code not in result.text


def test_no_plain_credentials_and_logout(tmp_path):
    """DB에는 원본 세션을 보존하지 않고 로그아웃한 세션을 다시 사용할 수 없어야 한다."""
    app = create_app(tmp_path/"sessions.sqlite3")
    manager, account = enroll(app)
    session = manager.cookies.get("InfraScope")
    with app.state.accounts.ledger.connection() as db:
        assert db.execute("SELECT digest FROM sessions").fetchone()[0] == digest(session)
        assert db.execute("SELECT password_hash FROM accounts").fetchone()[0] != account["password"]
    for path in ("/api/admin/users","/api/admin/audit"):
        text = manager.call(path).text
        assert all(s not in text for s in (session,account["password"],"password_hash","$argon2",manager.csrf))
    assert manager.call("/api/logout",{}).status_code==200
    assert not manager.call("/api/session").json()["authenticated"]
    assert app.state.accounts.current(session) is None


def test_failed_login_does_not_start_session(tmp_path):
    """등록 계정의 단일 인증 실패와 감사 이벤트를 확인한다."""
    app = create_app(tmp_path/"denied.sqlite3")
    manager, owner = enroll(app)
    another = Browser(app)
    result = another.call("/api/login",credential(owner["username"]))
    assert result.status_code == 401 and not another.cookies
    assert manager.call("/api/admin/audit").json()[0]["event"] == "login.denied"


def test_csrf_origin_and_cookie_boundaries(tmp_path):
    """같은 계정이라도 서로 다른 세션의 쓰기 토큰은 공유할 수 없다."""
    app = create_app(tmp_path/"csrf.sqlite3")
    owner, account = enroll(app)
    other = Browser(app)
    login = other.login(account)
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert owner.csrf != other.csrf
    for headers in ({"X-Infra-CSRF":""},{"X-Infra-CSRF":owner.csrf},
                    {"Origin":"https://other.invalid"},{"Sec-Fetch-Site":"cross-site"}):
        assert other.call("/api/logout",{},headers=headers).status_code==403
    assert other.call("/api/logout",{}).status_code==200
    assert owner.call("/api/session").json()["authenticated"]


def test_operator_viewer_data_separation(tmp_path):
    """조회 계정은 기술 메모·관리 화면·기술 보고서에 접근할 수 없어야 한다."""
    app = create_app(tmp_path/"roles.sqlite3")
    owner, _ = enroll(app)
    writer = owner.add(credential("staff"),"operator")
    viewer = owner.add(credential("reader"),"viewer")
    catalog = viewer.call("/api/catalog").json()
    assert not catalog["writable"] and not catalog["internal"]
    rid = catalog["runs"][0]["id"]
    path = f"/api/runs/{rid}"
    marker = "내부확인" + secrets.token_hex(6)
    entry = dict(version=0,frame=0,action="memo",body=marker)
    assert writer.call(path+"/notes",entry).status_code == 201
    assert viewer.call(path+"/notes",entry).status_code == 403
    assert owner.call(path).json()["notes"][0]["author"]=="staff"
    assert viewer.call(path).json()["notes"]==[]
    tech = f"/reports/{rid}/technical?frame=0"
    assert viewer.call(tech).status_code == 403
    public = viewer.call(f"/reports/{rid}/customer?frame=0")
    assert public.status_code == 200 and marker not in public.text
    assert marker in writer.call(tech).text
    for client in (writer, viewer):
        assert client.call("/api/admin/users").status_code==403
        assert client.call("/api/admin/audit").status_code==403
        assert client.call("/api/admin/users",dict(credential("new"),role="viewer")).status_code==403
    logs = owner.call("/api/admin/audit")
    assert marker not in logs.text
    assert any(item["actor"]=="staff" and item["event"]=="note.memo" for item in logs.json())


def test_role_change_and_deactivation_revoke_sessions(tmp_path):
    """권한을 낮추기 전의 모든 세션을 폐기하고 정지된 계정의 재로그인을 차단한다."""
    app = create_app(tmp_path/"update.sqlite3")
    manager, _ = enroll(app)
    account = credential("worker")
    first = manager.add(account,"operator")
    second = Browser(app)
    second.login(account)
    path = "/api/admin/users/worker"
    assert manager.call(path,dict(role="viewer",active=True,expected_role="operator",expected_active=True)).status_code == 200
    for browser in (first,second):
        assert browser.call("/api/catalog").status_code == 401
    first.login(account)
    assert first.call("/api/session").json()["role"]=="viewer"
    expected = dict(expected_role="viewer", expected_active=True)
    assert manager.call(path,dict(role="viewer",active=False,**expected)).status_code == 200
    # 이전 화면에서 역할만 바꾸려던 요청이 정지된 계정을 다시 켜면 안 된다.
    assert manager.call(path,dict(role="operator",active=True,**expected)).status_code == 409
    assert first.call("/api/live").status_code == 401
    assert second.call("/api/login",account).status_code == 401
    assert manager.call("/api/admin/users/owner",dict(role="viewer",active=False,expected_role="admin",expected_active=True)).status_code == 409


def test_password_change_requires_current_and_revokes_all(tmp_path):
    """비밀번호 교체에는 본인 확인이 필요하고 교체 후 다른 창도 다시 인증해야 한다."""
    app = create_app(tmp_path/"change.sqlite3")
    first, account = enroll(app)
    other = Browser(app)
    other.login(account)
    replacement = credential("owner")
    change = dict(current=account["password"],password=replacement["password"])
    assert first.call("/api/password",dict(change,current=secrets.token_urlsafe(24))).status_code == 403
    assert first.call("/api/password",change).status_code == 200
    for client in (first,other):
        assert client.call("/api/admin/users").status_code == 401
    assert first.call("/api/login",account).status_code == 401
    first.login(replacement)
    assert first.call("/api/admin/audit").status_code == 200


def test_viewer_cannot_ack_or_identify_operator(tmp_path):
    """실시간 경보 접수는 한 번만 허용하고 조회용 응답에서는 작업자 이름을 제거한다."""
    target = Target(kind="tcp",host="127.0.0.1",port=12345,name="격리실험")
    app = create_app(tmp_path/"incident.sqlite3",targets=[target])
    owner, _ = enroll(app)
    writer = owner.add(credential("operator1"),"operator")
    viewer = owner.add(credential("reader1"),"viewer")
    # 비동기 수집기는 실행하지 않고 임시 저장소에 테스트 표본만 직접 기록한다.
    app.state.monitor.record(target,dict(kind="tcp",code=None,state="fail",error="refused",ms=2,slow=False),time.time())
    info = writer.call("/api/live").json()
    inc = info["incidents"][0]["id"]
    path = f"/api/incidents/{inc}/ack"
    assert viewer.call(path,{}).status_code == 403
    assert writer.call(path,{}).status_code == 200
    assert writer.call(path,{}).status_code == 409
    assert owner.call("/api/live").json()["incidents"][0]["ack_by"]=="operator1"
    assert "ack_by" not in viewer.call("/api/live").json()["incidents"][0]


def test_read_only_disables_record_writes(tmp_path):
    """읽기 전용 모드에서 관리자도 업무 기록과 계정을 변경할 수 없어야 한다."""
    path = tmp_path/"readonly.sqlite3"
    _, account = enroll(create_app(path))
    app = create_app(path,read_only=True)
    client = Browser(app)
    client.login(account)
    catalog = client.call("/api/catalog").json()
    assert not catalog["writable"]
    rid = catalog["runs"][0]["id"]
    assert client.call(f"/api/runs/{rid}/notes",dict(version=0,frame=0,body="시험",action="memo")).status_code==403
    assert client.call("/api/admin/users",dict(credential("extra"),role="viewer")).status_code==403
    assert client.call("/api/logout",{}).status_code==200


def test_tls_mode_requires_existing_admin_and_secure_cookie(tmp_path):
    """실제 인증서·접속 주소 없이 ASGI의 HTTPS 요청 범위에서만 역할과 쿠키 속성을 검사한다."""
    path = tmp_path/"tls.sqlite3"
    name = "demo.invalid:8443"
    with pytest.raises(ValueError):
        create_app(path,tls_host=name)
    _, account = enroll(create_app(path))
    app = create_app(path,tls_host=name)
    remote = Browser(app,"https://"+name)
    login = remote.login(account)
    cookie = login.headers["set-cookie"].lower()
    assert cookie.startswith("__host-infrascope=") and "secure" in cookie and "path=/" in cookie
    assert "domain=" not in cookie
    assert remote.call("/api/setup",dict(credential("next"),code=secrets.token_urlsafe())).status_code == 403
    assert Browser(app,"http://"+name).call("/api/session").status_code==400
