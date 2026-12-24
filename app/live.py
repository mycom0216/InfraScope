"""명시한 서비스만 정기적으로 관측하고 최근 이력과 경보를 선택한 저장소에 보존한다.

대상 주소는 서버 시작 시 관리자가 준비한 파일에서만 읽는다. 웹 요청의 URL이나
브라우저 입력을 네트워크 접속 대상으로 사용하지 않는다. HTTP 리디렉션은 따라가지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal

import psutil
from fastapi import HTTPException
from pydantic import Field, model_validator

from .auth import audit, require_actor
from . import operations as ops
from .dispatch import Policy, deliver_one
from .schema import Contract, unique_fields
from .store import encode

SQL = """
CREATE TABLE IF NOT EXISTS samples(
    id INTEGER PRIMARY KEY, target TEXT NOT NULL, at REAL NOT NULL,
    state TEXT NOT NULL, payload TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS sample_order ON samples(target,id DESC);
CREATE TABLE IF NOT EXISTS incidents(
    id INTEGER PRIMARY KEY, target TEXT NOT NULL, opened REAL NOT NULL,
    closed REAL, streak INTEGER NOT NULL DEFAULT 0, ack_by TEXT, ack_at REAL
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS one_active ON incidents(target) WHERE closed IS NULL;
"""
# 포트 범위·호스트 패턴을 받지 않는다. 각 항목은 정확히 한 서비스의 주소만 나타낸다.
DNS_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def check_host(host: str) -> None:
    """IPv4·IPv6 리터럴 또는 단일 DNS 호스트만 허용한다."""
    if not host or len(host) > 253 or "%" in host:
        raise ValueError("호스트 이름을 확인하세요.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not all(DNS_LABEL.fullmatch(part) for part in host.split(".")):
            raise ValueError("주소 범위와 와일드카드는 지원하지 않습니다.") from None
    else:
        if ip.is_multicast or ip.is_unspecified:
            raise ValueError("한 서비스의 주소를 지정하세요.")


class Target(Contract):
    """주기와 파일은 서버에서만 관리한다. TCP 점검은 연결 후 데이터를 보내지 않는다."""

    name: str = Field(min_length=1,max_length=40,pattern=r"^[가-힣A-Za-z0-9 _.-]+$")
    kind: Literal["http","tcp"]
    url: str | None = Field(default=None,max_length=1024)
    host: str | None = None
    port: int | None = Field(default=None,ge=1,le=65535)
    expected: int = Field(default=200,ge=200,le=399)
    slow_ms: int = Field(default=800,ge=1,le=60000)

    @model_validator(mode="after")
    def specific(self):
        """쿼리·계정정보·앵커가 포함된 URL과 혼용된 설정을 거절한다."""
        if self.name.strip()!=self.name:
            raise ValueError("대상 이름 앞뒤의 공백을 제거하세요.")
        if self.kind == "tcp":
            if not self.host or not self.port or self.url is not None or "expected" in self.model_fields_set:
                raise ValueError("TCP는 host와 port가 필요합니다.")
            check_host(self.host)
        else:
            if not self.url or self.host is not None or self.port is not None:
                raise ValueError("HTTP는 url만 사용합니다.")
            if not self.url.isascii() or any(ord(c)<=32 or ord(c)>=127 or c in "?#\\" for c in self.url):
                raise ValueError("쿼리·공백 없는 상태 점검 경로가 필요합니다.")
            u = urlsplit(self.url)
            if u.scheme not in ("http","https") or not u.hostname or "@" in u.netloc or u.port==0:
                raise ValueError("HTTP(S) 주소를 확인하세요.")
            check_host(u.hostname)
        return self

    @property
    def key(self):
        """지연 기준은 측정 정책이다. 이름·주소·기대 코드가 같으면 기존 경보를 이어 간다."""
        # 2.0 기본 정책(800ms)의 키와 호환한다. 지정했던 다른 기준은 초기화 시 이전한다.
        return self.model_copy(update={"slow_ms":800}).legacy_key

    @property
    def legacy_key(self):
        """이전 버전에서 현재 설정 그대로 저장한 키를 재현한다."""
        return hashlib.sha256(encode(self.model_dump()).encode()).hexdigest()[:24]


class SelfTarget(Target):
    """자체 점검은 자동 포트가 매번 달라져도 한 대상의 보존 한도를 공유한다."""

    @property
    def key(self):
        return "local-self"


def load_targets(path: Path) -> list[Target]:
    """최대 16개의 명시적 서비스만 허용하고 파일 내용은 오류 메시지에 싣지 않는다."""
    try:
        if not path.is_file():
            raise ValueError
        with path.open("rb") as f:
            data = f.read(65537)
        if len(data)>65536:
            raise ValueError
        raw = json.loads(data.decode("utf-8-sig"),object_pairs_hook=unique_fields)
        if not isinstance(raw,list) or not 1<=len(raw)<=16:
            raise ValueError
        result = [Target.model_validate(obj) for obj in raw]
        if len({t.name.casefold() for t in result}) != len(result):
            raise ValueError
        return result
    except (OSError,ValueError,RecursionError,OverflowError):
        raise ValueError("관제 대상 파일을 확인하세요. 중복 없는 HTTP 또는 TCP 서비스 1~16개가 필요합니다.") from None


def probe(target: Target) -> dict:
    """한 번 연결하고 상태 코드와 소요 시간만 반환한다. 본문, 헤더, 실제 주소는 보존하지 않는다."""
    start = time.monotonic()
    code = error = None
    try:
        if target.kind=="tcp":
            with socket.create_connection((target.host,target.port),timeout=3):
                pass
        else:
            u = urlsplit(target.url)
            cls = http.client.HTTPSConnection if u.scheme=="https" else http.client.HTTPConnection
            conn = cls(u.hostname,u.port,timeout=3)
            try:
                conn.request("GET",u.path or "/",headers={"User-Agent":"InfraScope/3","Connection":"close"})
                with conn.getresponse() as response:
                    code = response.status
                    if code != target.expected:
                        error = "http_error"
            finally:
                conn.close()
    except socket.gaierror:
        error="dns_failed"
    except TimeoutError:
        error="timeout"
    except ssl.SSLError:
        error="tls_failed"
    except ConnectionRefusedError:
        error="refused"
    except (OSError,http.client.HTTPException):
        error="tcp_failed"
    ms = round((time.monotonic()-start)*1000,1)
    # 요청 실패와 대기 시간은 독립된 관측이다. 실패한 5xx에 지연이 겹쳐도 장애를 낮추지 않는다.
    slow = ms>=target.slow_ms
    # 4xx는 실제 요청이 거절된 사실을 보이되, 서버 중단으로 단정하지 않는다.
    if error:
        state = "warn" if code is not None and code<500 else "fail"
    else:
        state = "warn" if slow else "ok"
    return {"kind":target.kind,"state":state,"code":code,"error":error,"slow":slow,"ms":ms}


def host_metrics(path: Path) -> dict:
    """서버 자체의 자원만 읽는다. 원격 서비스의 CPU나 디스크로 표시하지 않는다."""
    memory = psutil.virtual_memory()
    # 첫 호출에서도 이전 호출과의 차이를 가정하지 않고 150ms 구간을 직접 잰다.
    disk = psutil.disk_usage(str(path.parent))
    return {"cpu":psutil.cpu_percent(interval=0.15),"ram":memory.percent,"disk":disk.percent,
            "disk_used":disk.used,"disk_total":disk.total,"disk_free":disk.free,"at":time.time()}


@dataclass(frozen=True)
class External:
    """연동기는 결과만 전달한다. 별칭과 종류를 묶어 HTTP 점검과 같은 이름 공간을 분리한다."""

    name: str
    kind: str
    slow_ms: int = 0

    @property
    def key(self):
        return "ext-"+hashlib.sha256(encode([self.kind,self.name]).encode()).hexdigest()[:24]


class Monitor:
    """대상별 단일 수집 루프를 둔다. 느린 대상 하나가 다른 대상의 갱신을 막지 않는다."""

    def __init__(self, ledger, targets, interval, kube=None, connectors=None, policy=None):
        """측정 대상과 최신 상태를 인스턴스마다 분리하고 기존 경보 이력을 보존한다."""
        if not 2<=interval<=300:
            raise ValueError("관제 주기는 2~300초입니다.")
        self.ledger, self.targets, self.interval, self.kube = ledger, targets, interval, kube
        self.policy, self.connectors = policy or Policy(), connectors
        self.extra = [External(x["name"],x["kind"]) for x in connectors.snapshot()] if connectors else []
        if kube:
            self.extra.append(External("Kubernetes","kubernetes"))
        self.managed = {t.key:t for t in [*targets,*self.extra]}
        names = {t.name for t in self.managed.values()}
        if len({x.casefold() for x in names}) != len(targets)+len(self.extra):
            raise ValueError("연동기와 서비스 별칭이 중복되었습니다.")
        if any(x not in names for edge in self.policy.edges for x in edge):
            raise ValueError("토폴로지의 이름과 등록된 대상을 확인하세요.")
        self.report_day = None
        self.last_backup = None
        self.stop = threading.Event()
        self.threads = []
        self.host = None
        self.cluster = None
        self.started = time.time()
        self.errors = set()
        self.lock = threading.Lock()
        with self.ledger.connection() as db:
            db.executescript(SQL+ops.SQL)
            # 이전 집계가 있는 경우에도 새 미확인 카운터를 안전하게 추가한다.
            if self.ledger.backend=="PostgreSQL":
                db.execute("ALTER TABLE rollups ADD COLUMN IF NOT EXISTS unknown_count BIGINT NOT NULL DEFAULT 0")
            elif "unknown_count" not in {r[1] for r in db.execute("PRAGMA table_info(rollups)")}:
                db.execute("ALTER TABLE rollups ADD COLUMN unknown_count INTEGER NOT NULL DEFAULT 0")
            db.execute("BEGIN IMMEDIATE")
            for t in targets:
                # 2.0은 사용자 지정 지연 기준도 키에 넣었다. 정확히 일치한 과거 구성만
                # 연결하고 이미 새 키에 열린 경보가 있으면 원래 사건은 이력으로 남긴다.
                if t.key == t.legacy_key or isinstance(t, SelfTarget):
                    continue
                db.execute("UPDATE samples SET target=? WHERE target=?", (t.key,t.legacy_key))
                db.execute("""UPDATE incidents SET target=? WHERE target=? AND (closed IS NOT NULL OR
                           NOT EXISTS (SELECT 1 FROM incidents WHERE target=? AND closed IS NULL))""",
                           (t.key,t.legacy_key,t.key))
            ops.register(db,self.managed.values())

    def cycle(self, name, fn):
        """한 주기의 저장까지 성공해야 중단 표시를 해제한다. DB 장애 중에는 메모리에 남긴다."""
        try:
            fn()
        except Exception:
            # 접속 오류 본문에는 인증 정보가 포함될 수 있어 실패한 수집 단위만 기록한다.
            with self.lock:
                self.errors.add(name)
        else:
            with self.lock:
                self.errors.discard(name)

    def start(self):
        """앱 시작 시에만 실행한다. 브라우저 개수에 따라 점검 트래픽이 증가하지 않는다."""
        def periodic(name,period,fn):
            """수집 단위마다 스레드 하나만 만든다. 동일 대상은 앞선 요청이 끝나야 다시 실행된다."""
            def worker():
                """실제 경과 시간은 단조 시계로 재고, 중지 신호가 오면 다음 주기 전에 깨어난다."""
                while not self.stop.is_set():
                    tick = time.monotonic()
                    self.cycle(name,fn)
                    # 지연 시 밀린 요청을 몰아서 보내지 않고 한 주기를 건너뛴다.
                    elapsed = time.monotonic()-tick
                    self.stop.wait(period-elapsed if elapsed < period else period)
            thread = threading.Thread(target=worker,name="infrascope-"+name,daemon=True)
            self.threads.append(thread)
            thread.start()

        def system():
            """호스트 측정이 완성된 후에만 새 객체로 바꿔 절반만 갱신된 지표를 피한다."""
            self.host = host_metrics(self.ledger.path)
            ops.telemetry(self.ledger,"host",self.host)

        def workloads():
            """워크로드 조회가 끝난 시간을 붙여 오래된 결과를 구별한다."""
            self.cluster = {**self.kube.snapshot(),"at":time.time()}
            self.external(self.extra[-1],self.cluster)

        def extensions():
            """캐시가 이전 주기의 응답이면 record의 시각 비교가 중복 표본을 제거한다."""
            for row in self.connectors.snapshot():
                target = External(row["name"],row["kind"])
                if target.key in self.managed and row["at"] is not None:
                    self.cycle(target.key,lambda: self.external(target,row))

        def housekeeping():
            """UTC 자정 경과 후 첫 실행 때만 직전 기간의 보고서를 확정한다."""
            day = int(time.time()//ops.DAY)
            if self.report_day!=day:
                ops.publish_reports(self.ledger,self.policy.sla)
                self.report_day=day

        def backups():
            """복구 가능성 확인을 통과한 백업만 성공 시각에 반영한다."""
            from .backup import automatic
            if not self.last_backup or time.time()-self.last_backup>=self.policy.backup_hours*3600:
                self.last_backup=automatic(self.ledger,Path(self.policy.backup_dir),self.policy.backup_hours)

        if self.connectors:
            self.connectors.start()
            periodic("extensions",2,extensions)
        if self.policy.channels:
            periodic("notifications",1,lambda:deliver_one(self.ledger,self.policy))
        if self.policy.backup_dir:
            periodic("backup",60,backups)
        periodic("reports",60,housekeeping)
        periodic("host",self.interval,system)
        if self.kube:
            periodic("kubernetes",30,workloads)
        for target in self.targets:
            periodic(target.key,self.interval,lambda t=target:self.record(t,probe(t),time.time()))

    def external(self,target,row):
        """외부 관측의 시각과 상태만 공통 경보에 넣는다. 전체 자원 목록이나 로그를 복사하지 않는다."""
        point = dict(kind=target.kind,state=row["state"],summary=row.get("summary") or
                     ("Kubernetes · "+row["state"]),code=None,ms=None,error=None,slow=False)
        self.record(target,point,row["at"])
        metrics = row.get("metrics",{})
        if target.kind=="agent" and row["state"] in ("ok","warn") and "cpu" in metrics:
            ops.telemetry(self.ledger,target.key,dict(metrics,at=row["at"]))

    def close(self):
        """종료 신호를 보낸 뒤 총 대기 시간을 제한한다."""
        self.stop.set()
        if self.connectors:
            self.connectors.close()
        limit = time.monotonic()+4
        for thread in self.threads:
            thread.join(max(0,limit-time.monotonic()))

    @property
    def ttl(self):
        """응답이 비어 있거나 새 측정이 늦어져도 이전 값을 정상으로 연장하지 않는다."""
        return max(12,self.interval*3)

    def freshness(self,target):
        """각 연동기의 주기를 반영한다. 느린 장비의 두 정상 측정을 잘못 단절하지 않는다."""
        if isinstance(target,External):
            return self.connectors.ttl_for(target.name) if hasattr(self.connectors,"ttl_for") else 90
        return self.ttl

    def record(self,target,p,at):
        """새 관측, 열린 경보와 연속 성공 횟수를 한 트랜잭션에서 갱신한다."""
        if self.stop.is_set():
            return
        with self.ledger.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            key = target.key
            previous = db.execute("SELECT at FROM samples WHERE target=? ORDER BY id DESC LIMIT 1",(key,)).fetchone()
            if previous and previous[0]>=at:
                return
            planned = ops.window_active(db,key,at)
            # HTTP 401처럼 응답은 왔지만 기대한 성공이 아닌 경우를 SLA 가용으로 세지 않는다.
            # 화면의 주의/장애 분류는 유지하여 인증 문제를 서버 중단으로 확대하지 않는다.
            availability = "fail" if p.get("error")=="http_error" else p["state"]
            ops.count_sample(db,key,at,availability,planned)
            if planned:
                p = dict(p,state="maintenance",observed=p["state"])
            db.execute("INSERT INTO samples(target,at,state,payload) VALUES (?,?,?,?)",
                       (key,at,p["state"],encode(dict(p,slow_ms=target.slow_ms))))
            db.execute("""DELETE FROM samples WHERE target=? AND id <=
                (SELECT id FROM samples WHERE target=? ORDER BY id DESC LIMIT 1 OFFSET 360)""",(key,key))
            active = db.execute("SELECT id,streak FROM incidents WHERE target=? AND closed IS NULL",(key,)).fetchone()
            if not active and p["state"]=="fail":
                db.execute("INSERT INTO incidents(target,opened) VALUES (?,?)",(key,at))
                ops.open_ticket(db,self.policy,target,p,at)
                db.execute("""DELETE FROM incidents WHERE closed IS NOT NULL AND id IN
                    (SELECT id FROM incidents WHERE closed IS NOT NULL ORDER BY id DESC LIMIT -1 OFFSET 2000)""")
            elif active:
                # 재시작이나 관측 공백을 사이에 둔 성공은 서로 연속되지 않는다.
                # Kubernetes의 30초 주기를 일반 HTTP 기본값 5초와 섞지 않는다.
                ttl = self.freshness(target)
                contiguous = previous and previous[0]>=self.started and at-previous[0]<=ttl
                if contiguous and active["streak"]:
                    # 두 측정 사이에 짧은 계획 점검이 시작되고 끝난 경우에도 복구 횟수는 끊긴다.
                    contiguous = not db.execute("""SELECT 1 FROM maintenance WHERE target=? AND starts<?
                        AND ends>? AND (cancelled IS NULL OR (cancelled>starts AND cancelled>?)) LIMIT 1""",
                        (key,at,previous[0],previous[0])).fetchone()
                with self.lock:
                    interrupted = key in self.errors
                prior = active["streak"] if contiguous and not interrupted else 0
                streak = prior+1 if p["state"]=="ok" else 0
                db.execute("UPDATE incidents SET streak=?,closed=? WHERE id=?",
                           (streak,at if streak>=3 else None,active["id"]))
                if streak>=3:
                    ops.recovered(db,self.policy,active["id"],target,at)

    def ack(self, actor, incident):
        """접수는 담당자를 표시할 뿐 실제 복구 조건에는 관여하지 않는다."""
        if incident<1 or incident>2**63-1:
            raise HTTPException(404,"경보 번호를 확인하세요.")
        with self.ledger.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            require_actor(db,actor,("operator","admin"))
            row=db.execute("SELECT target FROM incidents WHERE id=?",(incident,)).fetchone()
            if not row or row[0] not in self.managed:
                raise HTTPException(404,"현재 관제 중인 경보가 아닙니다.")
            cursor = db.execute("""UPDATE incidents SET ack_by=?,ack_at=? WHERE id=?
                AND closed IS NULL AND ack_at IS NULL""",(actor.username,time.time(),incident))
            if cursor.rowcount!=1:
                raise HTTPException(409,"이미 접수되었거나 종료된 경보입니다.")
            db.execute("UPDATE tickets SET status='working',owner=?,version=version+1 WHERE incident=?",
                       (actor.username,incident))
            ops.add_event(db,incident,time.time(),actor.username,"ack","경보 접수")
            audit(db,actor.username,"incident.ack",str(incident))

    def snapshot(self, *, internal: bool, now=None) -> dict:
        """마지막 값·차트·경보 상태를 같은 읽기 트랜잭션에서 조회한다."""
        host = self.host
        with self.lock:
            errors = self.errors.copy()
        targets, events = [], []
        with self.ledger.connection() as db:
            db.execute("BEGIN")
            # SQLite는 최초 읽기 시점에 스냅샷을 정한다. 그 뒤 시계를 읽어, 동시에
            # 도착한 최신 측정을 미래의 데이터로 잘못 판정하는 경합을 피한다.
            db.execute("SELECT 1 FROM samples LIMIT 1").fetchone()
            now = time.time() if now is None else now
            for t in self.targets:
                rows = db.execute("SELECT at,payload FROM samples WHERE target=? ORDER BY id DESC LIMIT 60",
                                  (t.key,)).fetchall()
                history = [dict(at=r["at"],**json.loads(r["payload"])) for r in reversed(rows)]
                last = history[-1] if history else None
                stale = (not last or last["at"]<self.started or not 0<=now-last["at"]<=self.ttl or t.key in errors)
                current = dict(kind=t.kind,state="unknown",code=None,error="unavailable",slow=False,ms=None) if stale else last
                targets.append(dict(key=t.key,name=t.name,kind=t.kind,history=history,current=current,
                                    stale=stale,at=last["at"] if last else None,slow_ms=t.slow_ms))
                for item in db.execute("""SELECT i.* FROM incidents i JOIN tickets t ON t.incident=i.id
                    WHERE i.target=? AND t.status!='archived' ORDER BY i.id DESC LIMIT 10""",(t.key,)):
                    event = dict(item)
                    if not internal:
                        event.pop("ack_by")
                    if stale and event["closed"] is None:
                        event["streak"]=0
                    events.append(dict(name=t.name,**event))
        if host and (not 0<=now-host["at"]<=self.ttl or "host" in errors):
            host=None
        return {"at":now,"host":host,"interval":self.interval,"ttl":self.ttl,"targets":targets,
                "incidents":sorted(events,key=lambda x:(x["closed"] is not None,-x["id"])),
                "kubernetes":bool(self.kube)}

    def kubernetes(self):
        """전용 수집 스레드의 결과를 반환한다. 만료된 워크로드를 정상으로 표시하지 않는다."""
        data = self.cluster
        if not self.kube:
            return {"enabled":False}
        with self.lock:
            broken="kubernetes" in self.errors
        if broken or not data or not 0<=time.time()-data["at"]<=90:
            reason = "unavailable" if broken else "stale" if data else "loading"
            return dict(enabled=True,namespace=self.kube.namespace,state="unknown",pods=[],deployments=[],
                        services=[],error=reason,at=None,counts={},truncated=False)
        return {"enabled":True,**data}
