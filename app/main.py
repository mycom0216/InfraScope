"""관제, 실습 재생, 계정과 보고서 요청에 같은 접근 제어 정책을 적용한다."""
from __future__ import annotations

import secrets
import sqlite3
import unicodedata
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, field_validator

from .engine import metrics
from .scenarios import ROOT, catalog, listing
from .schema import Contract
from .store import Ledger, Conflict
from .auth import Accounts, Credentials, Bootstrap, NewUser, Access, PasswordChange, LIFETIME
from .live import Monitor
from . import operations
import time
from .diagnosis import (predict, model_ready, facts_from_frame, facts_from_probe, facts_from_pod,
                        facts_from_deployment, facts_from_kube_error)


class Entry(Contract):
    """사용자의 메모는 동작 명령으로 해석하지 않으며 판정 결과를 변경할 수 없다."""

    frame: int = Field(ge=0)
    version: int = Field(ge=0)
    action: Literal["ack", "memo", "handover"]
    body: str = Field(min_length=1, max_length=500)

    @field_validator("body")
    @classmethod
    def clean_text(cls, value):
        """공백만 있는 메모와 보이지 않는 제어문자를 거절한다. 줄바꿈은 허용한다."""
        value = value.strip()
        if not value or any(unicodedata.category(c) in ("Cc","Cs") and c not in "\t\r\n" for c in value):
            raise ValueError("메모 내용을 확인하세요.")
        return value


def create_app(db_path: Path, *, capture: Path | None = None, read_only: bool = False,
               targets=(), interval=5, kube=None, tls_host: str | None = None,
               connectors=None, policy=None, ledger=None) -> FastAPI:
    """하나의 실행기에 수집기 한 세트를 연결한다. 로그아웃해도 관제는 이어진다."""
    runs = catalog(capture)
    ledger = ledger or Ledger(db_path,runs)
    accounts = Accounts(ledger)
    monitor = Monitor(ledger,targets,interval,kube,connectors,policy)
    web = ROOT / "web"
    cookie = "__Host-InfraScope" if tls_host else "InfraScope"
    if tls_host and accounts.empty():
        raise ValueError("원격 실행 전 --init-admin으로 첫 관리자를 등록하세요.")

    @asynccontextmanager
    async def lifespan(app):
        """수집 루프는 인증 요청과 분리하며 앱 종료 시 한 번만 정리한다."""
        monitor.start()
        try:
            yield
        finally:
            await run_in_threadpool(monitor.close)

    app = FastAPI(docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
    app.state.accounts, app.state.monitor = accounts, monitor

    def denied(status, text):
        """실패 응답도 캐시되지 않게 하여 이전 사용자의 요청 상태가 남지 않도록 한다."""
        return JSONResponse({"detail":text},status_code=status,headers={"Cache-Control":"no-store"})

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """비공개 경로가 추가될 때 인증 누락이 없도록 공개 경로만 나열한다."""
        path = request.url.path
        host = request.headers.get("host","").lower()
        host_name, sep, port = host.partition(":")
        local = host_name in ("127.0.0.1","localhost") and (not sep or (port.isascii() and port.isdigit()))
        scheme = "https" if tls_host else "http"
        if (tls_host and (host!=tls_host or request.url.scheme!="https")) or (not tls_host and not local):
            return denied(400,"허용되지 않은 주소입니다.")
        if request.headers.get("origin") not in (None, f"{scheme}://{host}"):
            return denied(403,"출처가 일치하지 않습니다.")
        if request.headers.get("sec-fetch-site") == "cross-site" and request.method != "GET":
            return denied(403,"다른 사이트에서 보낸 요청입니다.")
        public = path in ("/login","/api/login","/api/setup","/api/session","/health","/ready") or path.startswith("/static/")
        raw = request.cookies.get(cookie,"")
        actor = await run_in_threadpool(accounts.current,raw) if raw else None
        request.state.actor = actor
        if not public and not actor:
            if path in ("/","/replay","/ops"):
                return RedirectResponse("/login",303,headers={"Cache-Control":"no-store"})
            return denied(401,"로그인이 필요합니다.")
        if (path=="/ops" or path.startswith("/api/ops")) and not actor.operator:
            return denied(403,"운영센터는 운영자 이상만 조회할 수 있습니다.")
        if path.startswith("/api/admin/") and (not actor or actor.role!="admin"):
            return denied(403,"관리자 권한이 필요합니다.")
        if request.method == "POST":
            # 로그인과 초기 등록은 세션 생성 전이다. JSON 요청과 동일 출처를 요구한다.
            if path not in ("/api/login","/api/setup"):
                supplied = request.headers.get("x-infra-csrf","")
                if not actor or not secrets.compare_digest(supplied.encode(), actor.csrf.encode()):
                    return denied(403,"세션이 변경됐습니다. 새로고침하세요.")
                if path not in ("/api/logout","/api/password") and (read_only or not actor.operator):
                    return denied(403,"기록할 권한이 없습니다.")
            if request.headers.get("content-type","").split(";")[0].strip().lower() != "application/json":
                return denied(415,"JSON 요청만 허용합니다.")
            size = request.headers.get("content-length","")
            if not size.isascii() or not size.isdigit() or len(size)>5 or int(size)>8192:
                return denied(413,"요청 크기를 확인하세요.")
        response = await call_next(request)
        response.headers.update({
            "Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer",
            "Content-Security-Policy":"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request,exc):
        """Pydantic 기본 오류의 input에 포함될 수 있는 비밀번호·등록 코드·메모를 제거한다."""
        return denied(422,"필수 항목, 입력 형식과 길이를 확인하세요.")

    @app.exception_handler(sqlite3.OperationalError)
    async def unavailable(request, exc):
        """임시 잠금 및 저장소 오류를 애플리케이션의 업무 장애로 기록하지 않는다."""
        return JSONResponse({"detail": "기록 저장소를 열 수 없습니다. 잠시 후 다시 시도하세요."}, status_code=503)

    def find(rid: str, frame: int | None = None) -> dict:
        """시나리오 ID는 목록 키로만 조회한다. URL의 값을 파일 경로로 연결하지 않는다."""
        if rid not in runs:
            raise HTTPException(404, "해당 기록이 없습니다.")
        if frame is not None and not 0 <= frame < runs[rid]["count"]:
            raise HTTPException(422, "선택한 시점이 범위를 벗어났습니다.")
        return runs[rid]

    @app.get("/")
    def dashboard():
        """실제 서비스 관제와 과거 기록의 재생을 서로 다른 화면으로 구분한다."""
        return FileResponse(web / "live.html")

    @app.get("/replay")
    def replay_page():
        """로그인을 확인한 사용자에게만 과거 기록 선택·재생 화면을 제공한다."""
        return FileResponse(web / "index.html")

    @app.get("/login")
    def login_page():
        """상태는 별도 세션 API에서 읽고 HTML 파일에는 초기 코드나 계정 정보를 넣지 않는다."""
        return FileResponse(web / "login.html")

    @app.get("/api/session")
    def session(request: Request):
        """토큰이 없는 경우 초기 등록이 가능한지만 전달한다."""
        actor = request.state.actor
        if not actor:
            return {"authenticated":False,"setup":accounts.empty() and not bool(tls_host)}
        return dict(authenticated=True,username=actor.username,role=actor.role,csrf=actor.csrf,
                    writable=actor.operator and not read_only,read_only=read_only)

    @app.post("/api/setup",status_code=201)
    def setup(request: Request, entry: Bootstrap):
        """서버를 실행한 사용자가 가진 15분짜리 일회용 코드로 첫 관리자를 등록한다."""
        if tls_host:
            raise HTTPException(403,"초기 등록은 서버에서만 가능합니다.")
        accounts.throttle(request.client.host)
        accounts.add(entry,code=entry.code)
        return {"created":True}

    @app.post("/api/login")
    def login(request: Request, entry: Credentials):
        """세션 원문은 HttpOnly 쿠키에만 전달한다. 사용자명은 감사 기록에서 사용한다."""
        raw = accounts.login(entry,request.client.host)
        response = JSONResponse({"authenticated":True})
        response.set_cookie(cookie,raw,max_age=LIFETIME,httponly=True,samesite="strict",secure=bool(tls_host),path="/")
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        """해당 브라우저의 세션을 서버와 브라우저 양쪽에서 제거한다."""
        accounts.logout(request.state.actor)
        response = JSONResponse({"authenticated":False})
        response.delete_cookie(cookie,path="/",secure=bool(tls_host),httponly=True,samesite="strict")
        return response

    @app.post("/api/password")
    def password(request: Request, entry: PasswordChange):
        """본인 확인을 통과하면 다른 브라우저를 포함해 기존 세션을 모두 종료한다."""
        accounts.throttle(request.client.host)
        accounts.change(request.state.actor,entry)
        return {"authenticated":False}

    @app.get("/api/admin/users")
    def users(request: Request):
        """계정 목록은 관리자에게만 제공한다. 반환 필드는 저장소 계층에서 한 번 더 제한한다."""
        return accounts.listing(request.state.actor)

    @app.get("/api/admin/audit")
    def logs(request: Request):
        """비밀번호와 메모 원문이 없는 최근 감사 이벤트를 관리자에게 반환한다."""
        return accounts.listing(request.state.actor,logs=True)

    @app.post("/api/admin/users",status_code=201)
    def create_user(request: Request, entry: NewUser):
        """첫 관리자 이외의 계정은 로그인한 관리자가 역할을 지정해서 만든다."""
        accounts.add(entry,actor=request.state.actor)
        return {"created":True}

    @app.post("/api/admin/users/{username}")
    def update_user(request: Request, username: str, entry: Access):
        """조회 당시 역할과 활성 여부가 바뀌었으면 수정하지 않고 409를 반환한다."""
        accounts.update(request.state.actor,username,entry)
        return {"updated":True}

    @app.post("/api/admin/model/reload")
    def reload_model():
        """파일 경로는 서버 고정값이다. 사용자가 업로드한 모델은 실행하지 않는다."""
        return {"ready":model_ready(reload=True)}

    @app.get("/api/live")
    def live(request: Request):
        """AI에는 한 대상의 최신 관측만 전달한다. 여러 호스트 징후를 무작위로 조합하지 않는다."""
        snapshot = monitor.snapshot(internal=request.state.actor.operator)
        snapshot["model_ready"]=model_ready()
        for t in snapshot["targets"]:
            t["diagnosis"]=predict(["stale"] if t["stale"] else facts_from_probe(t["current"]))
        return snapshot

    @app.post("/api/incidents/{incident}/ack")
    def acknowledge(request: Request, incident: int):
        """경보 접수자는 세션에서 구한다. 이미 접수된 건의 담당자를 덮어쓰지 않는다."""
        monitor.ack(request.state.actor,incident)
        return {"acknowledged":True}

    @app.get("/api/kubernetes")
    def kubernetes():
        """공유 캐시를 직접 수정하지 않는다. 모든 분석 결과는 리소스 단위로 분리한다."""
        info = monitor.kubernetes()
        if not info["enabled"]:
            return info
        return {**info, "diagnosis":predict(facts_from_kube_error(info)),
                "pods":[{**p,"diagnosis":predict(facts_from_pod(p))} for p in info["pods"]],
                "deployments":[{**d,"diagnosis":predict(facts_from_deployment(d))} for d in info["deployments"]]}

    @app.get("/ready")
    def ready():
        """프로세스 생존과 수집 가능 상태를 분리한다. 개별 고객 서비스 실패로 서버를 재시작하지 않는다."""
        host = monitor.host
        healthy = host is not None and 0<=time.time()-host["at"]<=monitor.ttl and "host" not in monitor.errors
        try:
            with ledger.connection() as db:
                db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()
            healthy = healthy and all(t.is_alive() for t in monitor.threads)
        except Exception:
            healthy = False
        return JSONResponse({"ready":healthy},status_code=200 if healthy else 503)

    @app.get("/health")
    def health():
        """이 앱의 준비 상태다. WmsCore의 건강 여부와는 별개다."""
        return {"ready": True, "runs": len(runs)}

    @app.get("/api/catalog")
    def list_runs(request: Request):
        """세션에 귀속된 쓰기 토큰과 역할에 따른 표시 가능 범위를 함께 반환한다."""
        actor=request.state.actor
        return {"runs": listing(runs), "writable": actor.operator and not read_only, "csrf": actor.csrf,
                "internal":actor.operator}

    @app.get("/api/runs/{rid}")
    def get_run(request: Request,rid: str):
        """원본에 이번 요청 시점의 메모를 붙인다. 공유 딕셔너리는 수정하지 않는다."""
        item = find(rid)
        history = ledger.history(rid) if request.state.actor.operator else {"notes":[],"version":0}
        # 1.0 스냅샷에 모델 결과를 영구 삽입하면 기존 메모 식별자가 변하므로 응답에만 합친다.
        frames = [{**f,"diagnosis":predict(facts_from_frame(f))} for f in item["frames"]]
        return {**item,**history,"frames":frames}

    @app.get("/api/runs/{rid}/metrics")
    def summary(rid: str, frame: int | None = Query(default=None, ge=0)):
        """선택한 시점 이후의 복구 기록이 집계에 새지 않도록 먼저 잘라낸다."""
        frames = find(rid, frame)["frames"]
        return metrics(frames if frame is None else frames[:frame+1])

    @app.post("/api/runs/{rid}/notes", status_code=201)
    def add_entry(request: Request,rid: str, entry: Entry):
        """공유 버전이 달라진 요청은 사용자의 입력을 덮어쓰지 않고 거절한다."""
        find(rid, entry.frame)
        try:
            return ledger.append(rid, **entry.model_dump(),actor=request.state.actor)
        except Conflict:
            raise HTTPException(409, "다른 창에서 먼저 저장했습니다. 최신 기록을 확인하세요.") from None

    @app.get("/reports/{rid}/{audience}", response_class=HTMLResponse)
    def report(request: Request,rid: str, audience: Literal["technical", "customer"], frame: int = Query(ge=0)):
        """고객용은 메모를 조회하지 않는다. 기술용만 담당자가 기록한 메모를 전달한다."""
        from .reports import render_report
        if audience=="technical" and not request.state.actor.operator:
            raise HTTPException(403,"기술자용 보고서 권한이 필요합니다.")
        run = find(rid, frame)
        notes = ledger.history(rid)["notes"] if audience == "technical" else []
        return render_report(run, frame, audience, notes)

    operations.install(app,monitor,web)
    app.mount("/static", StaticFiles(directory=web), name="assets")
    return app
