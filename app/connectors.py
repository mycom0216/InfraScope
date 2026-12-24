"""독립된 연동 수집 루프와 읽기 전용 스냅샷.

Connectors(Path(...))는 파일만 검사한다. start() 이후에만 지정한 연동과 통신한다.
snapshot()은 완성된 결과만 복사하므로 화면을 여러 개 열어도 장비 요청 수는 늘지 않는다.
"""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from pathlib import Path
import re
import socket
import ssl
import threading
import time

from . import infra_readers as read
from .infra_config import (Agent, Certificate, Config, Docker, Postgres, Prometheus,
                           Snmp, Syslog, read_config)

# 메시지의 사용자명, 호스트, IP, 경로, 토큰 등을 제외하려고 원문을 지우는 방식 대신
# 아래에서 검출한 고정 분류명만 저장한다. 여러 패턴이 겹치면 먼저 확인한 한 가지를 쓴다.
LOG_CODES = (
    ("timeout", r"\btime(?:d ?out|out)\b|시간 ?초과"),
    ("connection refused", r"\bconnection refused\b|연결 ?거부"),
    ("dns failed", r"\b(?:dns (?:failed|error)|nxdomain|name resolution failed)\b"),
    ("tls failed", r"\b(?:tls|ssl|certificate) (?:error|failure|failed|expired)\b"),
    ("disk full", r"\b(?:no space left on device|disk full)\b|디스크 ?부족"),
    ("out of memory", r"\b(?:out of memory|oomkilled|oom-kill)\b|메모리 ?부족"),
    ("deadlock", r"\bdeadlock\b|교착 ?상태"),
    ("authentication failed", r"\b(?:authentication failed|login failed)\b|인증 ?실패"),
)
WINDOW = 300
HISTORY = 40


def classify(packet: bytes) -> tuple[int, str] | None:
    """Syslog의 PRI에서 심각도를 추출한다. 잘리거나 PRI가 없으면 정상 표본으로 세지 않는다."""
    if len(packet) > 4096:
        return None
    match = re.match(rb"^<(0|[1-9][0-9]{0,2})>(?=.)", packet)
    if not match or int(match[1]) > 191:
        return None
    # PRI는 facility * 8 + severity 이므로 나머지가 0(긴급)~7(디버그)의 심각도다.
    severity = int(match[1]) % 8
    text = packet[match.end():].decode("utf-8", errors="replace").lower()
    code = re.search(r"\b(?:http(?:/[0-9.]+)?\s+|status[=: ]+)(401|403|404|429|500|502|503|504)\b", text)
    if code:
        return severity, "HTTP " + code[1]
    for label, pattern in LOG_CODES:
        if re.search(pattern, text):
            return severity, label
    return severity, "other"


def snapshot_row(config: Config, state: str, summary: str, metrics=None, *, at=None, logs=None):
    """응답의 허용 필드만 조합한다. 설정 객체와 인증 관련 값은 변환 대상에 포함하지 않는다."""
    return {"name": config.name, "kind": config.kind, "state": state, "summary": summary,
            "metrics": metrics or {}, "logs": logs or [], "at": at}


def syslog_row(config: Syslog, history: deque, now: float):
    """최근 5분·최대 40건의 수신 창을 사용한다. 수신 이력이 없으면 정상으로 단정하지 않는다."""
    while history and not 0 <= now - history[0][0] <= WINDOW:
        history.popleft()
    if not history:
        return snapshot_row(config, "unknown", "최근 5분 내 허용된 Syslog 없음")
    urgent = sum(severity <= 3 for _, severity, _ in history)
    warning = sum(severity == 4 for _, severity, _ in history)
    logs = [f"severity={severity} {label}" for _, severity, label in reversed(history)]
    state = "fail" if urgent else "warn" if warning else "ok"
    return snapshot_row(config, state, "Syslog 수신 창", {"messages": len(logs), "errors": urgent,
                                                        "warnings": warning}, at=history[-1][0], logs=logs)


def measure(config: Config, previous: dict):
    """프로토콜에 맞는 고정 조회 함수를 실행하고 예외 원문 대신 정해진 조치 문구를 전달한다."""
    try:
        if isinstance(config, Certificate):
            result = read.certificate(config)
        elif isinstance(config, Agent):
            result = read.host_values(config)
        elif isinstance(config, Prometheus):
            result = read.prometheus(config)
        elif isinstance(config, Postgres):
            result = read.database(config, previous)
        elif isinstance(config, Docker):
            result = read.docker(config, previous)
        elif isinstance(config, Snmp):
            result = read.snmp_port(config, previous)
        else:
            raise ValueError("수신 방식은 별도 루프에서 관리합니다.")
    except read.NotObserved as exc:
        result = ("unknown", str(exc), {})
    except ssl.SSLCertVerificationError as exc:
        # 인증서 검증 자체를 점검하는 경우와 다른 서비스에서 측정 전에 막힌 경우를 구분한다.
        label = "서버 인증서 만료" if exc.verify_code == 10 else "인증서 체인·이름·기간 확인 필요"
        result = ("fail" if isinstance(config, Certificate) else "unknown", label, {})
    except ImportError:
        result = ("unknown", "선택 연동 라이브러리 설치 필요", {})
    except (TimeoutError, ConnectionRefusedError, socket.gaierror):
        result = ("unknown", "연동 서버 연결 실패 또는 응답 지연", {})
    except (KeyError, ValueError, TypeError, IndexError, OverflowError, RecursionError):
        result = ("unknown", "연동 응답 형식 또는 계측값 확인 필요", {})
    except Exception:
        # 외부 드라이버 예외에는 보호해야 할 경로·인증 정보가 포함될 수 있다.
        # 이 대상만 미확인 처리하고 다른 대상과 다음 주기의 관측은 계속한다.
        result = ("unknown", "연동 설정과 대상 가용성 확인 필요", {})
    if result[0] == "unknown":
        previous.clear()
    return snapshot_row(config, *result, at=time.time())


class Connectors:
    """한 설정 파일 안의 최대 16개 대상에 각각 독립적인 반복 수집기를 둔다."""

    def __init__(self, path: Path):
        """실제 통신과 파일 검사를 분리한다. 종료된 인스턴스는 재사용하지 않는다."""
        self.configs = read_config(Path(path))
        self._ttls = {c.name: WINDOW if isinstance(c, Syslog) else max(20, c.interval * 3)
                      for c in self.configs}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._workers = []
        self._latest = {}

    def start(self):
        """서버가 준비되면 한 번만 실행한다. 타이머가 밀려도 같은 장비에 중복 요청하지 않는다."""
        with self._lock:
            if self._workers or self._stopping.is_set():
                return
            for i, item in enumerate(self.configs):
                run = self._listen if isinstance(item, Syslog) else self._poll
                worker = threading.Thread(target=run, args=(item,), daemon=True, name=f"infra-source-{i}")
                self._workers.append(worker)
                worker.start()

    def _publish(self, config: Config, row: dict):
        """완성된 응답 단위로만 교체한다. 정지 이후 도착한 지연 응답은 기록하지 않는다."""
        with self._lock:
            if not self._stopping.is_set():
                self._latest[config.name] = row

    def _poll(self, config: Config):
        """이전 누적값은 이 루프만 소유한다. 조회 시간이 주기보다 길면 한 주기 쉬었다 요청한다."""
        previous = {}
        while not self._stopping.is_set():
            started = time.monotonic()
            self._publish(config, measure(config, previous))
            spent = time.monotonic() - started
            self._stopping.wait(config.interval - spent if spent < config.interval else config.interval)

    def _listen(self, config: Syslog):
        """명시한 인터페이스의 UDP 소켓만 연다. 원문을 쓰지 않고 허용된 송신자의 분류만 보존한다."""
        history = deque(maxlen=HISTORY)
        while not self._stopping.is_set():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
                    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    listener.settimeout(0.4)
                    listener.bind((config.bind, config.port))
                    self._publish(config, syslog_row(config, history, time.time()))
                    while not self._stopping.is_set():
                        try:
                            # 큰 데이터그램도 한 번에 소비하고 4096바이트를 넘긴 메시지는 통째로 거절한다.
                            packet, peer = listener.recvfrom(65535)
                        except TimeoutError:
                            self._publish(config, syslog_row(config, history, time.time()))
                            continue
                        if peer[0] != config.source:
                            continue
                        parsed = classify(packet)
                        if parsed:
                            now = time.time()
                            history.append((now, *parsed))
                            self._publish(config, syslog_row(config, history, now))
            except OSError:
                self._publish(config, snapshot_row(config, "unknown", "Syslog 수신 주소·포트 확인 필요"))
                self._stopping.wait(config.interval)

    def ttl_for(self, name: str) -> int:
        """화면과 장애 복구 계산이 같은 관측 공백 기준을 사용한다. 기본값은 Kubernetes의 90초다."""
        return self._ttls.get(name, 90)

    def snapshot(self) -> list[dict]:
        """브라우저 조회 시 통신하지 않는다. 이전 정상 표본이 만료되면 분석 입력에서도 제외한다."""
        with self._lock:
            rows = self._latest.copy()
        now = time.time()
        result = []
        for item in self.configs:
            row = rows.get(item.name)
            limit = self.ttl_for(item.name)
            if row is None or self._stopping.is_set():
                row = snapshot_row(item, "unknown", "수집 대기")
            elif row["at"] is not None and not 0 <= now - row["at"] <= limit:
                row = snapshot_row(item, "unknown", "연동 관측 만료")
            result.append(deepcopy(row))
        return result

    def close(self):
        """전체 종료 대기 시간에 상한을 둔다. 기한 이후 반환되는 결과도 화면에 다시 게시하지 않는다."""
        self._stopping.set()
        end = time.monotonic() + 4
        for worker in self._workers:
            worker.join(max(0, end - time.monotonic()))
