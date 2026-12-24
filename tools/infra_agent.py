"""Windows·Linux의 로컬 자원만 조회하는 독립 수집 에이전트.

python tools/infra_agent.py --port 9128
인증 토큰은 INFRASCOPE_AGENT_TOKEN 환경 변수로만 받는다. 설정과 배포 예시는
docs/connectors.md에 있다. 프로세스 명령, 경로, 시스템 이름은 반환하지 않는다.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
from pathlib import Path
import re
import secrets
import ssl
import threading
import time

import psutil
import uvicorn
from fastapi import FastAPI, HTTPException, Request


def build_agent(token: str, disk: Path) -> FastAPI:
    """읽기 전용 한 경로만 제공하며 인증 실패는 항상 측정하기 전에 거절한다."""
    if not re.fullmatch(r"[A-Za-z0-9_.~-]{24,256}", token or ""):
        raise ValueError("INFRASCOPE_AGENT_TOKEN에 무작위 토큰 24~256자를 설정하세요.")
    if not disk.is_dir():
        raise ValueError("측정할 볼륨의 디렉터리가 존재하지 않습니다.")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    expected = ("Bearer " + token).encode("ascii")
    lock = threading.Lock()
    cache = {}
    refreshed = -float("inf")

    @app.get("/v1/metrics")
    def read(request: Request):
        """토큰이 맞으면 미리 지정한 볼륨과 호스트의 관측값만 반환한다."""
        nonlocal refreshed
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not secrets.compare_digest(values[0].encode(), expected):
            raise HTTPException(401, "인증이 필요합니다.")
        # 짧은 시간 안에 관제기가 동시에 조회해도 실제 측정은 1초에 한 번만 한다.
        # 잠금 안에서 새 사본을 만들고 오류가 나면 과거 값으로 대체하지 않는다.
        with lock:
            if time.monotonic() - refreshed >= 1:
                try:
                    cpu = psutil.cpu_percent(interval=0.15)
                    ram = psutil.virtual_memory()
                    volume = psutil.disk_usage(str(disk))
                except (OSError, psutil.Error):
                    raise HTTPException(503, "자원 수치를 읽을 수 없습니다.") from None
                cache.update(cpu=cpu, ram=ram.percent, disk=volume.percent,
                             disk_used=volume.used, disk_free=volume.free, disk_total=volume.total,
                             at=time.time())
                refreshed = time.monotonic()
            return dict(cache)

    return app


def main():
    """로컬 실습은 루프백을 사용하고 다른 PC의 접속은 지정 IP·인증서를 요구한다."""
    parser = argparse.ArgumentParser(description="InfraScope read-only host agent")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9128)
    parser.add_argument("--disk", type=Path, default=Path.home())
    parser.add_argument("--tls-cert")
    parser.add_argument("--tls-key")
    args = parser.parse_args()
    try:
        address = ipaddress.ip_address(args.bind)
        if address.is_unspecified or address.is_multicast or not 1 <= args.port <= 65535:
            raise ValueError("단일 IP와 유효한 포트를 지정하세요.")
        if (not address.is_loopback or args.tls_cert or args.tls_key) and not (args.tls_key and args.tls_cert):
            raise ValueError("외부 접속에는 --tls-cert와 --tls-key가 모두 필요합니다.")
        if args.tls_cert:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(args.tls_cert, args.tls_key)
        app = build_agent(os.environ.get("INFRASCOPE_AGENT_TOKEN", ""), args.disk)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    # 접근 로그에는 요청 URL과 클라이언트 주소가 남으므로 기본 동작에서 제외한다.
    uvicorn.run(app, host=args.bind, port=args.port, ssl_certfile=args.tls_cert,
                ssl_keyfile=args.tls_key, proxy_headers=False, access_log=False,
                server_header=False, ws="none", limit_concurrency=12, timeout_keep_alive=3,
                headers=[("Cache-Control", "no-store")])


if __name__ == "__main__":
    main()
