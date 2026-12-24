"""로컬 전용 API. 브라우저는 측정 기록을 읽고 메모만 추가할 수 있다."""
from __future__ import annotations

import secrets
import sqlite3
import unicodedata
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, field_validator

from .engine import metrics
from .scenarios import ROOT, catalog, listing
from .schema import Contract
from .store import Ledger, Conflict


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


def create_app(db_path: Path, *, capture: Path | None = None, read_only: bool = False) -> FastAPI:
    """입력 파일, DB, 난수 토큰을 앱 인스턴스별로 격리한다."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    runs = catalog(capture)
    ledger = Ledger(db_path, runs)
    token = secrets.token_urlsafe(32)
    web = ROOT / "web"

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """다른 웹 페이지가 로컬 기록을 읽거나 메모를 작성하는 것을 막는다."""
        host = request.headers.get("host", "")
        host_name, sep, port = host.partition(":")
        if host_name not in ("127.0.0.1", "localhost") or (sep and not port.isdigit()):
            return JSONResponse({"detail": "허용되지 않은 주소입니다."}, status_code=400)
        if request.headers.get("origin") not in (None, f"http://{host}"):
            return JSONResponse({"detail": "출처가 일치하지 않습니다."}, status_code=403)
        if request.method == "POST":
            supplied = request.headers.get("x-infra-csrf", "")
            if read_only or not secrets.compare_digest(supplied.encode(), token.encode()):
                return JSONResponse({"detail": "기록할 권한이 없습니다. 화면을 새로 열어 주세요."}, status_code=403)
            if request.headers.get("content-type","").split(";")[0].strip().lower() != "application/json":
                return JSONResponse({"detail": "JSON 요청만 허용합니다."}, status_code=415)
            # 업로드 경로는 제공하지 않는다. 브라우저가 보내는 짧은 메모만 허용한다.
            size = request.headers.get("content-length", "")
            if not size.isascii() or not size.isdigit() or len(size) > 5 or int(size) > 8192:
                return JSONResponse({"detail": "요청 크기를 확인하세요."}, status_code=413)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        })
        return response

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
    def index():
        """기본 화면과 정적 자원은 서버에 동봉한 파일만 읽는다."""
        return FileResponse(web / "index.html")

    @app.get("/health")
    def health():
        """이 앱의 준비 상태다. WmsCore의 건강 여부와는 별개다."""
        return {"ready": True, "runs": len(runs)}

    @app.get("/api/catalog")
    def list_runs():
        """목록을 열 때 이번 실행에서만 유효한 메모 작성용 토큰을 제공한다."""
        return {"runs": listing(runs), "writable": not read_only, "csrf": token if not read_only else ""}

    @app.get("/api/runs/{rid}")
    def get_run(rid: str):
        """원본에 이번 요청 시점의 메모를 붙인다. 공유 딕셔너리는 수정하지 않는다."""
        return {**find(rid), **ledger.history(rid)}

    @app.get("/api/runs/{rid}/metrics")
    def summary(rid: str, frame: int | None = Query(default=None, ge=0)):
        """선택한 시점 이후의 복구 기록이 집계에 새지 않도록 먼저 잘라낸다."""
        frames = find(rid, frame)["frames"]
        return metrics(frames if frame is None else frames[:frame+1])

    @app.post("/api/runs/{rid}/notes", status_code=201)
    def add_entry(rid: str, entry: Entry):
        """공유 버전이 달라진 요청은 사용자의 입력을 덮어쓰지 않고 거절한다."""
        find(rid, entry.frame)
        try:
            return ledger.append(rid, **entry.model_dump())
        except Conflict:
            raise HTTPException(409, "다른 창에서 먼저 저장했습니다. 최신 기록을 확인하세요.") from None

    @app.get("/reports/{rid}/{audience}", response_class=HTMLResponse)
    def report(rid: str, audience: Literal["technical", "customer"], frame: int = Query(ge=0)):
        """고객용은 메모를 조회하지 않는다. 기술용만 담당자가 기록한 메모를 전달한다."""
        from .reports import render_report
        run = find(rid, frame)
        notes = ledger.history(rid)["notes"] if audience == "technical" else []
        return render_report(run, frame, audience, notes)

    app.mount("/static", StaticFiles(directory=web), name="assets")
    return app
