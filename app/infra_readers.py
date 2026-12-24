"""읽기 전용 연동의 실제 관측. 브라우저로 보낼 수 있는 고정 필드만 새로 구성한다.

동일 대상마다 전용 스레드가 아래 함수를 호출한다. 이전 값은 처리량 계산에만 쓰며
인증 정보, 서버에서 받은 원문, 쿼리 문장과 인증서 내용은 스냅샷에 넣지 않는다.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import math
import os
import re
import socket
import ssl
import time
from urllib.parse import urlencode

from .infra_config import Agent, Certificate, Docker, Postgres, Prometheus, Snmp, Web, loopback
from .schema import unique_fields

# Docker 응답에 포함되는 이미지와 환경 설정 등은 허용 필드만 추출한 뒤 폐기한다.
# 긴 응답 본문 전체를 읽은 다음 크기를 비교하면 메모리 한도가 의미 없어진다.
MAX_BODY = 1024 * 1024


class NotObserved(Exception):
    """수집 결과가 없을 때 사용할 고정 문구. 반드시 코드에서 정한 메시지만 전달한다."""


def secret(name: str, minimum=1) -> str:
    """환경 변수로만 비밀값을 읽고 인증 헤더에 줄바꿈이 들어가지 않도록 한다."""
    value = os.environ.get(name, "")
    if not minimum <= len(value) <= 2048 or not value.isprintable():
        raise NotObserved("인증 환경 변수를 확인하세요.")
    return value


def number(value, *, low=0, high=None) -> int | float:
    """잘못된 수치가 JSON 전체나 시계열 예측을 오염시키지 않도록 응답 경계에서 확인한다."""
    if (type(value) not in (int, float) or not math.isfinite(value)
            or (low is not None and value < low) or (high is not None and value > high)):
        raise ValueError("유효하지 않은 계측값")
    return value


def rate(previous: dict, counters: dict, reset=None) -> dict:
    """누적 카운터 두 점의 차이를 실제 경과 초로 나눈다. 첫 값·재시작·역행은 계산에서 제외한다."""
    now = time.monotonic()
    result = {}
    if previous and previous["reset"] == reset:
        elapsed = now - previous["at"]
        if elapsed > 0:
            for key, value in counters.items():
                before = previous["values"].get(key)
                if before is not None and value >= before:
                    result[key] = round((value - before) / elapsed, 3)
    previous.update(at=now, reset=reset, values=counters)
    return result


class LocalDockerSocket(http.client.HTTPConnection):
    """리눅스에서 로컬 도커 소켓을 지정한 경우 HTTP 전송 경로만 Unix 소켓으로 바꾼다."""

    def __init__(self, path):
        """HTTPConnection의 자동 DNS 조회 대신 고정 파일 경로만 사용한다."""
        super().__init__("localhost", timeout=3)
        self.path = path

    def connect(self):
        """TCP 포트를 별도로 열지 않고 도커 API의 지정된 읽기 작업만 호출한다."""
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def json_get(config: Web, path: str) -> dict:
    """고정 API 경로에 GET 한 번만 보낸다. 리디렉션, 프록시 환경 변수 및 쿠키를 사용하지 않는다."""
    headers = {"Accept": "application/json", "Connection": "close", "User-Agent": "InfraScope/3"}
    if config.token_env:
        token = secret(config.token_env, 24 if isinstance(config, Agent) else 1)
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
            raise NotObserved("인증 토큰 형식을 확인하세요.")
        headers["Authorization"] = "Bearer " + token
    if isinstance(config, Docker) and config.unix_socket:
        if not hasattr(socket, "AF_UNIX"):
            raise NotObserved("이 환경에서는 Unix 소켓을 지원하지 않습니다.")
        conn = LocalDockerSocket(config.unix_socket)
    elif config.https:
        context = ssl.create_default_context(cafile=config.ca_file)
        if isinstance(config, Docker) and config.client_cert:
            # 암호화 키가 대화형 입력을 기다리며 루프를 멈추지 않도록 빈 암호만 지정한다.
            context.load_cert_chain(config.client_cert, config.client_key, password="")
        conn = http.client.HTTPSConnection(config.host, config.port, timeout=3, context=context)
    else:
        conn = http.client.HTTPConnection(config.host, config.port, timeout=3)
    try:
        conn.request("GET", path, headers=headers)
        with conn.getresponse() as response:
            if response.status != 200:
                if response.status in (401, 403):
                    raise NotObserved("연동 계정 인증 또는 조회 권한을 확인하세요.")
                if response.status == 404:
                    raise NotObserved("지정한 리소스를 찾을 수 없습니다.")
                raise NotObserved("연동 API에서 정상 응답을 받지 못했습니다.")
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise NotObserved("연동 응답이 1 MiB를 초과했습니다.")
            data = json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields)
            if not isinstance(data, dict):
                raise ValueError("JSON 구조를 확인하세요.")
            return data
    finally:
        conn.close()


def host_values(config: Agent):
    """Agent는 본문에 실측 시각을 포함한다. 오래된 응답은 차트와 예측에 넣지 않는다."""
    data = json_get(config, "/v1/metrics")
    if not -10 <= time.time() - number(data["at"]) <= max(30, config.interval * 2):
        raise NotObserved("Agent 측정 시각과 두 호스트의 시계를 확인하세요.")
    values = {k: number(data[k], high=100) for k in ("cpu", "ram", "disk")}
    total = number(data["disk_total"], low=1)
    values.update(disk_total=total, disk_used=number(data["disk_used"], high=total),
                  disk_free=number(data["disk_free"], high=total))
    # 파일 시스템의 예약 공간 때문에 used + free 가 total과 다를 수 있다.
    if values["disk_used"] + values["disk_free"] > total:
        raise ValueError("디스크 용량을 확인하세요.")
    warn = max(values[k] for k in ("cpu", "ram", "disk")) >= config.warn_pct
    return ("warn" if warn else "ok", "자원 사용률 기준 도달" if warn else "호스트 자원 수집", values)


def prometheus(config: Prometheus):
    """레이블 일치 조건을 정해진 문법으로 조합해 단일 시계열의 최근 값을 조회한다."""
    # 레이블 값에 따옴표가 있어도 새 질의식이 되지 않게 JSON 문자열 규칙으로 이스케이프한다.
    labels = [f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in sorted(config.labels.items())]
    expr = config.metric + ("{" + ",".join(labels) + "}" if labels else "")
    data = json_get(config, "/api/v1/query?" + urlencode({"query": expr, "timeout": "2s"}))
    if data["status"] != "success" or data["data"]["resultType"] != "vector" or data.get("warnings"):
        raise NotObserved("Prometheus의 조회 상태와 경고를 확인하세요.")
    rows = data["data"]["result"]
    if not isinstance(rows, list) or len(rows) != 1:
        raise NotObserved("Prometheus 레이블 조건이 시계열 한 개와 일치해야 합니다.")
    timestamp, raw = rows[0]["value"]
    if not -10 <= time.time() - number(timestamp) <= max(30, 2 * config.interval):
        raise NotObserved("Prometheus 평가 시각을 확인하세요.")
    value = number(float(raw), low=None)
    if config.metric == "up" and value == 0:
        return "fail", "Prometheus 수집 대상 응답 실패", {"value": value}
    warn = config.warn_above is not None and value > config.warn_above
    return ("warn" if warn else "ok", "지표 상한 초과" if warn else "단일 시계열 조회", {"value": value})


def certificate(config: Certificate):
    """호스트 이름과 체인을 검증한 TLS 연결에서 서버 인증서의 유효 기간을 계산한다."""
    context = ssl.create_default_context(cafile=config.ca_file)
    with socket.create_connection((config.host, config.port), timeout=3) as raw:
        with context.wrap_socket(raw, server_hostname=config.host) as secured:
            expires = ssl.cert_time_to_seconds(secured.getpeercert()["notAfter"])
    # 날짜 정수로 내리기 전 초 단위로 기준과 비교해서 30일 23시간을 30일로 오판하지 않는다.
    left = expires - time.time()
    values = {"days_left": round(left / 86400, 2), "expires_at": expires}
    if left <= 0:
        return "fail", "서버 인증서 만료", values
    if left <= config.warn_days * 86400:
        return "warn", "서버 인증서 만료 임박", values
    return "ok", "서버 인증서 유효", values


def docker(config: Docker, previous: dict):
    """단일 컨테이너의 실행 상태와 자원만 조사한다. 쉘, 로그, 재시작 명령을 제공하지 않는다."""
    path = f"/containers/{config.container}"
    info = json_get(config, path + "/json")
    state = info["State"]
    details = {"restarts": number(info["RestartCount"])}
    if state.get("Restarting") is True:
        return "warn", "컨테이너 재시작 중", details
    if state.get("Paused") is True:
        return "warn", "컨테이너 일시 정지", details
    if state["Running"] is False:
        return "fail", "컨테이너 실행 중지", details
    if state["Running"] is not True:
        raise ValueError("실행 상태를 확인하세요.")
    # one-shot 통계에는 이전 CPU 값이 없을 수 있다. 앞선 관측의 누적 카운터를 따로 쓴다.
    # 같은 이름의 새 컨테이너가 생기면 이전 CPU와 네트워크 값을 재사용하지 않는다.
    stats = json_get(config, path + "/stats?stream=false&one-shot=true")
    if stats.get("id") and stats["id"] != info["Id"]:
        raise NotObserved("조회 중 컨테이너가 교체되었습니다.")
    memory = stats["memory_stats"]
    usage = number(memory["usage"])
    limit = number(memory["limit"], low=1)
    details.update(memory_bytes=usage, memory_limit=limit, ram=round(100 * usage / limit, 2))
    cpu = stats["cpu_stats"]["cpu_usage"]["total_usage"]
    counters = {"cpu_ns_s": number(cpu)}
    if stats.get("networks"):
        for direction in ("rx", "tx"):
            counters[direction + "_bytes_s"] = sum(number(n[direction + "_bytes"]) for n in stats["networks"].values())
    rates = rate(previous, counters, (info["Id"], state["StartedAt"]))
    if "cpu_ns_s" in rates:
        # Linux 통계의 누적 나노초를 논리 코어 1개 기준 사용률로 표시한다. 100%를 넘을 수 있다.
        details["cpu_core_pct"] = round(rates.pop("cpu_ns_s") / 10_000_000, 2)
    details.update(rates)
    health = state.get("Health", {}).get("Status")
    if health == "unhealthy":
        return "fail", "컨테이너 상태 검사 실패", details
    if health == "starting":
        return "warn", "컨테이너 상태 검사 시작 중", details
    return "ok", "컨테이너 실행 중", details


def database(config: Postgres, previous: dict):
    """지정 DB의 접속 시간, 접속 세션 수와 커밋·롤백 처리량을 조회한다."""
    import psycopg

    # 원격은 인증서 이름까지 검사한다. 루프백 실습에만 CA가 없는 연결을 허용한다.
    secure = config.ca_file or not loopback(config.host)
    ssl_options = ({"sslmode": "verify-full", "sslrootcert": config.ca_file or "system"}
                   if secure else {"sslmode": "disable"})
    password = secret(config.password_env)
    start = time.monotonic()
    try:
        with psycopg.connect(host=config.host, port=config.port, user=config.user, dbname=config.database,
                             password=password, connect_timeout=3, autocommit=True,
                             application_name="InfraScope-observer",
                             options="-c default_transaction_read_only=on -c statement_timeout=2500",
                             **ssl_options) as conn:
            connected = time.monotonic()
            # 시스템 뷰에서 자신의 DB 한 행만 읽는다. SQL 본문·응용프로그램명·세션 주소를 조회하지 않는다.
            row = conn.execute("""
                SELECT numbackends, xact_commit, xact_rollback, stats_reset
                  FROM pg_catalog.pg_stat_database
                 WHERE datname = current_database()
            """).fetchone()
    except psycopg.Error:
        raise NotObserved("PostgreSQL 접속·권한·상태 조회를 확인하세요.") from None
    if not row:
        raise NotObserved("PostgreSQL 통계가 없습니다.")
    values = {"sessions": number(row[0]), "connect_ms": round(1000 * (connected - start), 2),
              "total_ms": round(1000 * (time.monotonic() - start), 2)}
    values.update(rate(previous, {"commits_s": number(row[1]), "rollbacks_s": number(row[2])}, row[3]))
    if "commits_s" in values and "rollbacks_s" in values:
        values["transactions_s"] = round(values["commits_s"] + values["rollbacks_s"], 3)
    slow = values["total_ms"] >= config.warn_ms
    return ("warn" if slow else "ok", "DB 점검 지연" if slow else "DB 통계 조회", values)


async def snmp_counters(config: Snmp) -> tuple[int, ...]:
    """IF-MIB 카운터 조회 한 번만 수행한다. GETNEXT·WALK·SET·네트워크 탐색 기능은 없다."""
    from pysnmp.hlapi.v3arch import asyncio as snmp

    auth = secret(config.auth_env, 8)
    private = secret(config.priv_env, 8)
    if auth == private:
        raise NotObserved("서로 다른 인증 키와 암호화 키를 지정하세요.")
    user = snmp.UsmUserData(config.user, auth, private,
                            authProtocol=snmp.USM_AUTH_HMAC192_SHA256,
                            privProtocol=snmp.USM_PRIV_CFB128_AES)
    address_type = snmp.Udp6TransportTarget if ":" in config.host else snmp.UdpTransportTarget
    endpoint = await address_type.create((config.host, config.port), timeout=2, retries=0)
    index = config.if_index
    # 관리자가 지정한 인터페이스의 동작 상태, 64비트 입출력 바이트, 마지막 카운터 리셋 시각만 조회한다.
    oids = (f"1.3.6.1.2.1.2.2.1.8.{index}", f"1.3.6.1.2.1.31.1.1.1.6.{index}",
            f"1.3.6.1.2.1.31.1.1.1.10.{index}", f"1.3.6.1.2.1.31.1.1.1.19.{index}")
    engine = snmp.SnmpEngine()
    try:
        calls = [snmp.ObjectType(snmp.ObjectIdentity(oid)) for oid in oids]
        problem, status, _, pairs = await snmp.get_cmd(engine, user, endpoint, snmp.ContextData(),
                                                       *calls, lookupMib=False)
        if problem or status or len(pairs) != len(oids):
            raise NotObserved("SNMPv3 권한·장비 응답·인터페이스 번호를 확인하세요.")
        if any(str(k) != oid for (k, value), oid in zip(pairs, oids)):
            raise NotObserved("SNMPv3 응답 항목이 요청과 다릅니다.")
        return tuple(number(int(value)) for _, value in pairs)
    finally:
        engine.close_dispatcher()


def snmp_port(config: Snmp, previous: dict):
    """바이트 누적량을 초당 바이트로 변환한다. 장비가 알린 카운터 단절 시에는 두 점을 다시 모은다."""
    async def request():
        """전송 라이브러리의 개별 요청 제한 위에 인증 단계까지 포함한 전체 제한을 둔다."""
        return await asyncio.wait_for(snmp_counters(config), timeout=6)

    status, received, sent, discontinuity = asyncio.run(request())
    values = {"if_status": status, "rx_bytes": received, "tx_bytes": sent}
    values.update(rate(previous, {"rx_bytes_s": received, "tx_bytes_s": sent}, discontinuity))
    if status == 1:
        return "ok", "인터페이스 연결됨", values
    if status in (2, 6, 7):
        return "fail", "인터페이스 비활성", values
    return "warn", "인터페이스 상태 확인 필요", values
