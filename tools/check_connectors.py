"""선택 연동의 실제 프로토콜 검증. 지정한 실습 서비스에서만 명시적으로 실행한다.

python tools/check_connectors.py --snmp
python tools/check_connectors.py --postgres --docker --prometheus --tls
SNMP와 TLS는 일회용 루프백 실습 장비를 만든다. 나머지는 준비한 로컬 DB와 컨테이너만 조회한다.
"""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors import measure
from app.infra_config import Agent, Certificate, Docker, Postgres, Prometheus, Snmp


def require(ok, message):
    """최적화 모드에서도 검사 조건을 생략하지 않는다. 출력에는 원격 응답이나 자격 정보를 넣지 않는다."""
    if not ok:
        raise RuntimeError(message)


async def check_snmp():
    """별도 장비 없이 루프백의 실제 SNMPv3 authPriv 요청과 응답을 확인한다."""
    from pysnmp.carrier.asyncio.dgram import udp
    from pysnmp.entity import config, engine
    from pysnmp.entity.rfc3413 import cmdrsp, context
    from pysnmp.proto.rfc1902 import Counter64, Integer32, TimeTicks

    # 실습 서버의 소켓을 선점한 뒤 전송 계층에 넘겨 다른 사용자 장비와 충돌하지 않도록 한다.
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.bind(("127.0.0.1", 0))
    listener.setblocking(False)
    source = Snmp(kind="snmpv3", name="fixture", host="127.0.0.1", port=listener.getsockname()[1],
                  user="observer", auth_env="IS_CHECK_AUTH", priv_env="IS_CHECK_PRIV", if_index=1)
    values = {source.auth_env: secrets.token_hex(16), source.priv_env: secrets.token_hex(16)}
    server = engine.SnmpEngine()
    try:
        transport = udp.UdpTransport().open_server_mode(sock=listener)
        config.add_transport(server, udp.DOMAIN_NAME, transport)
        config.add_v3_user(server, source.user, config.USM_AUTH_HMAC192_SHA256, values[source.auth_env],
                           config.USM_PRIV_CFB128_AES, values[source.priv_env])
        config.add_vacm_user(server, 3, source.user, "authPriv", readSubTree=(1, 3, 6, 1, 2, 1))
        # 실제 장비가 보내는 IF-MIB 형식으로 4개 값만 공급한다. 설정 변경 명령은 등록하지 않는다.
        builder = server.get_mib_builder()
        Scalar, Instance = builder.import_symbols("SNMPv2-SMI", "MibScalar", "MibScalarInstance")
        entries = []
        for suffix, value in (((2, 2, 1, 8), Integer32(1)), ((31, 1, 1, 1, 6), Counter64(4200)),
                              ((31, 1, 1, 1, 10), Counter64(1200)), ((31, 1, 1, 1, 19), TimeTicks(0))):
            base = (1, 3, 6, 1, 2, 1) + suffix
            entries.extend((Scalar(base, value.clone()).setMaxAccess("read-only"), Instance(base, (1,), value)))
        builder.export_symbols("InfraScopeFixture", *entries)
        cmdrsp.GetCommandResponder(server, context.SnmpContext(server))
        with patch.dict(os.environ, values):
            # 서버 이벤트 루프가 요청을 처리하는 동안 별도 스레드에서 실제 수집기를 실행한다.
            row = await asyncio.to_thread(measure, source, {})
        require(row["state"] == "ok" and row["metrics"] == {"if_status": 1, "rx_bytes": 4200, "tx_bytes": 1200},
                "SNMPv3 루프백 검증 실패 · " + row["summary"])
        print("OK | SNMPv3 authPriv UDP loopback | fixed IF-MIB counters")
    finally:
        server.close_dispatcher()
        await asyncio.sleep(0)
        listener.close()


def check_agent_tls(openssl):
    """실습용 인증서로 실제 에이전트를 시작해 인증·자원·만료 경보를 함께 확인한다."""
    import uvicorn
    from tools.infra_agent import build_agent

    with tempfile.TemporaryDirectory() as folder, socket.socket() as sock:
        cert = str(Path(folder) / "trial.crt")
        key = str(Path(folder) / "trial.key")
        subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-out", cert, "-keyout", key], timeout=20, check=True, stderr=subprocess.DEVNULL)
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        token = secrets.token_urlsafe(32)
        app = build_agent(token, Path(folder))
        config = uvicorn.Config(app, host=host, port=port, ssl_certfile=cert, ssl_keyfile=key,
                                log_level="warning", access_log=False, ws="none")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            require(server.started, "실습용 TLS Agent를 열 수 없습니다.")
            cfg = Agent(kind="agent", host=host, port=port, ca_file=cert, name="host", token_env="IS_CHECK_AGENT")
            with patch.dict(os.environ, {cfg.token_env: secrets.token_urlsafe(32)}):
                denied = measure(cfg, {})
            with patch.dict(os.environ, {cfg.token_env: token}):
                seen = measure(cfg, {})
            require(denied["state"] == "unknown" and denied["metrics"] == {}, "Agent 인증 거절 실패")
            require(seen["state"] in ("ok", "warn") and seen["metrics"]["disk_total"] > 0,
                    "Agent HTTPS 자원 수집 실패")
            watched = Certificate(kind="tls", host=host, port=port, ca_file=cert, name="certificate")
            expiry = measure(watched, {})
            require(expiry["state"] == "warn" and 0 < expiry["metrics"]["days_left"] <= 2, "인증서 만료 임박 감지 실패")
            print("OK | HTTPS Agent | bearer denied, CPU/RAM/disk, TLS expiry warning")
        finally:
            server.should_exit = True
            thread.join(8)


def check_prometheus():
    """공식 기본 이미지의 자체 수집 결과가 나타나기까지 최대 45초 동안 기다린다."""
    cfg = Prometheus(kind="prometheus", name="prom", host="127.0.0.1", port=9090, https=False,
                     metric="up", labels={"job": "prometheus"})
    deadline = time.monotonic() + 45
    while True:
        row = measure(cfg, {})
        if row["state"] == "ok" and row["metrics"].get("value") == 1:
            print("OK | Prometheus | self scrape up=1")
            return
        require(time.monotonic() < deadline, "Prometheus 실제 지표 조회 실패 · " + row["summary"])
        time.sleep(1)


def check_postgres():
    """준비된 실습 DB의 누적 카운터를 두 번 읽고 처리량 산출 경로까지 확인한다."""
    source = Postgres(kind="postgres", name="database", host="127.0.0.1", port=5432,
                      user=os.environ["PGUSER"], database=os.environ["PGDATABASE"], password_env="PGPASSWORD")
    previous = {}
    first = measure(source, previous)
    require(first["state"] in ("ok", "warn") and "transactions_s" not in first["metrics"],
            "PostgreSQL 접속과 초기 관측을 확인하세요.")
    time.sleep(1.2)
    second = measure(source, previous)
    require(second["metrics"].get("transactions_s", -1) >= 0 and second["metrics"].get("sessions", -1) >= 1,
            "PostgreSQL 통계 조회를 확인하세요.")
    print("OK | PostgreSQL | sessions, latency, transactions per second")


def check_docker():
    """일회용 CI 컨테이너에서 고정 GET 경로와 두 번째 CPU 표본까지 확인한다."""
    source = Docker(kind="docker", name="container", host="127.0.0.1", https=False,
                    unix_socket="/var/run/docker.sock", container="infrascope-check")
    previous = {}
    first = measure(source, previous)
    require(first["state"] == "ok" and "memory_bytes" in first["metrics"],
            "Docker 첫 관측 실패 · " + first["summary"])
    time.sleep(1.2)
    second = measure(source, previous)
    require(second["state"] == "ok" and second["metrics"].get("cpu_core_pct", -1) >= 0,
            "Docker CPU 변화량 조회에 실패했습니다.")
    print("OK | Docker | running, memory and CPU samples")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snmp", action="store_true")
    parser.add_argument("--postgres", action="store_true")
    parser.add_argument("--docker", action="store_true")
    parser.add_argument("--prometheus", action="store_true")
    parser.add_argument("--tls", action="store_true")
    parser.add_argument("--openssl", default="openssl")
    options = parser.parse_args()
    if not any((options.snmp, options.postgres, options.docker, options.prometheus, options.tls)):
        parser.error("검증할 로컬 연동을 지정하세요.")
    if options.snmp:
        asyncio.run(check_snmp())
    if options.tls:
        check_agent_tls(options.openssl)
    if options.postgres:
        check_postgres()
    if options.docker:
        check_docker()
    if options.prometheus:
        check_prometheus()
