"""관측과 운영 기록의 경계. 서버가 계산한 사실과 담당자가 내린 결정을 따로 저장한다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import time
from typing import Literal

from fastapi import HTTPException, Request, Path as PathId, Query
from fastapi.responses import FileResponse
from pydantic import Field, field_validator

from .auth import audit, require_actor
from .dispatch import queue
from .schema import Contract
from .store import encode

# 2.0의 경보 보존 기간이 지나도 티켓의 시작·복구·처리 기록은 남는다.
# 티켓의 키는 자동 증가하는 경보 번호다. 재사용을 막으려고 신규 경보를 넣은 뒤 정리한다.
SQL = """
CREATE TABLE IF NOT EXISTS registry (
    target TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS tickets (
    incident INTEGER PRIMARY KEY, target TEXT NOT NULL, opened REAL NOT NULL, recovered REAL,
    severity TEXT NOT NULL, status TEXT NOT NULL, owner TEXT, version INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL, finished REAL
) STRICT;
CREATE INDEX IF NOT EXISTS ticket_dates ON tickets(target,opened);
CREATE TABLE IF NOT EXISTS ticket_events (
    id INTEGER PRIMARY KEY, incident INTEGER NOT NULL REFERENCES tickets(incident), at REAL NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS event_lookup ON ticket_events(incident,id);
CREATE TABLE IF NOT EXISTS maintenance (
    id INTEGER PRIMARY KEY, target TEXT NOT NULL, starts REAL NOT NULL, ends REAL NOT NULL,
    reason TEXT NOT NULL, actor TEXT NOT NULL, cancelled REAL
) STRICT;
CREATE INDEX IF NOT EXISTS window_dates ON maintenance(target,ends);
CREATE TABLE IF NOT EXISTS rollups (
    target TEXT NOT NULL, day INTEGER NOT NULL, total INTEGER NOT NULL DEFAULT 0,
    good INTEGER NOT NULL DEFAULT 0, excluded INTEGER NOT NULL DEFAULT 0,
    unknown_count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(target,day)
) STRICT;
CREATE TABLE IF NOT EXISTS reports (
    period TEXT NOT NULL, start INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(period,start)
) STRICT;
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY, incident INTEGER NOT NULL, event TEXT NOT NULL, channel TEXT NOT NULL,
    message TEXT NOT NULL, due REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'queued', UNIQUE(incident,event,channel)
) STRICT;
CREATE INDEX IF NOT EXISTS queue_due ON outbox(state,due);
CREATE TABLE IF NOT EXISTS telemetry (
    source TEXT NOT NULL, at REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(source,at)
) STRICT;
CREATE TABLE IF NOT EXISTS feedback (
    source TEXT NOT NULL, at REAL NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL,
    threshold REAL NOT NULL, actual INTEGER NOT NULL, actor TEXT NOT NULL, PRIMARY KEY(source,at,metric)
) STRICT;
"""
DAY = 86400
WRITERS = ("admin","operator")
Period = Literal["daily","weekly","monthly"]


class Memo(Contract):
    """담당자의 설명은 평문으로만 취급한다. 제어문자와 빈 문장은 거부한다."""

    detail: str = Field(min_length=1,max_length=400)

    @field_validator("detail")
    @classmethod
    def clean(cls, text):
        if not text.strip() or not text.isprintable():
            raise ValueError("한 줄로 사유를 입력하세요.")
        return text.strip()


class TicketEdit(Memo):
    """담당자와 사건 번호는 요청 본문에서 받지 않는다. 조회한 버전이 다르면 충돌이다."""

    version: int = Field(ge=0,lt=2**31)
    severity: Literal["Critical","Major","Minor"]
    status: Literal["working","done","archived"]


class Window(Memo):
    """서버와 브라우저의 지역 설정이 달라도 같은 초를 사용한다."""

    target: str = Field(min_length=1,max_length=80)
    starts: float
    ends: float


class Label(Contract):
    """정답만 사람이 입력한다. 판정에 사용한 값과 임계치는 저장된 결과에서 재구성한다."""

    source: str = Field(min_length=1,max_length=80)
    metric: Literal["cpu","ram"]
    at: float
    actual: bool


def register(db, targets):
    """구성에서 빠진 대상의 과거 별칭을 보관한다. 2.0의 미종결 사건도 관리 목록에 표시한다."""
    for item in targets:
        db.execute("""INSERT INTO registry VALUES (?,?,?) ON CONFLICT(target)
                    DO UPDATE SET name=excluded.name,kind=excluded.kind""",(item.key,item.name,item.kind))
    db.execute("""INSERT INTO tickets(incident,target,opened,recovered,severity,status,owner,summary,finished)
        SELECT id,target,opened,closed,'Major',CASE WHEN closed IS NOT NULL THEN 'done'
        WHEN ack_by IS NOT NULL THEN 'working' ELSE 'open' END,ack_by,'이전 버전에서 이관',closed
        FROM incidents WHERE 1=1 ON CONFLICT(incident) DO NOTHING""")


def window_active(db, key, at):
    """시작 포함, 종료 제외 경계로 동일 시각을 두 점검에 중복 집계하지 않는다."""
    return db.execute("""SELECT 1 FROM maintenance WHERE target=? AND (cancelled IS NULL OR cancelled>?)
                         AND starts<=? AND ends>? LIMIT 1""",(key,at,at,at)).fetchone() is not None


def count_sample(db, target, at, state, planned):
    """호출부가 기대 코드 불일치를 실패로 바꾼 뒤 남은 정상·주의를 가용으로 센다.

    수집 공백과 계획 점검은 분모에서 뺀다. 별도 계수는 도착한 미확인·점검 표본 수다.
    서버가 아예 꺼진 동안 들어오지 않은 표본까지 역산하지 않는다.
    """
    valid = not planned and state in ("ok","warn","fail")
    db.execute("""INSERT INTO rollups(target,day,total,good,excluded,unknown_count) VALUES(?,?,?,?,?,?)
        ON CONFLICT(target,day) DO UPDATE SET total=rollups.total+excluded.total,
        good=rollups.good+excluded.good,excluded=rollups.excluded+excluded.excluded,
        unknown_count=rollups.unknown_count+excluded.unknown_count""",
        (target,int(at//DAY)*DAY,int(valid),int(valid and state!="fail"),int(planned),int(not valid and not planned)))


def add_event(db, incident, at, actor, action, detail):
    """티켓 이력은 순서대로 추가한다. 기존 담당자의 판단과 수정 사유는 덮어쓰지 않는다."""
    db.execute("INSERT INTO ticket_events(incident,at,actor,action,detail) VALUES (?,?,?,?,?)",
               (incident,at,actor,action,detail))


def open_ticket(db, policy, target, observation, at):
    """경보 하나에 티켓 하나만 만든다. 재점검 때 같은 실패로 새 티켓을 만들지 않는다."""
    incident = db.execute("SELECT id FROM incidents WHERE target=? AND closed IS NULL",(target.key,)).fetchone()[0]
    severity = "Critical" if target.kind in ("http","tcp") else "Major"
    summary = observation.get("summary") or ("HTTP "+str(observation["code"]) if observation.get("code")
                                           else str(observation.get("error") or "연결 실패"))
    db.execute("""INSERT INTO tickets(incident,target,opened,severity,status,summary)
                  VALUES(?,?,?,?,'open',?)""",(incident,target.key,at,severity,summary))
    add_event(db,incident,at,"system","open",summary)
    queue(db,policy,incident,"장애",at,target.name,severity)


def recovered(db, policy, incident, target, at):
    """서비스가 복구돼도 조치 결과 기록과 티켓 완료는 운영자가 결정한다."""
    db.execute("UPDATE tickets SET recovered=?,version=version+1 WHERE incident=?",(at,incident))
    severity = db.execute("SELECT severity FROM tickets WHERE incident=?",(incident,)).fetchone()[0]
    add_event(db,incident,at,"system","recovered","연속 정상 3회 확인")
    queue(db,policy,incident,"복구",at,target.name,severity)


def edit_ticket(monitor, actor, incident, edit):
    """경보를 접수한 사용자와 현재 티켓 담당자는 별개다. 완료 후 기록 수정은 허용하지 않는다."""
    with monitor.ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        require_actor(db,actor,WRITERS)
        row = db.execute("SELECT * FROM tickets WHERE incident=?",(incident,)).fetchone()
        if not row:
            raise HTTPException(404,"티켓을 찾을 수 없습니다.")
        if row["version"]!=edit.version or row["finished"] is not None:
            raise HTTPException(409,"티켓이 변경되었거나 종료됐습니다. 다시 조회하세요.")
        now = time.time()
        if edit.status=="archived":
            if actor.role!="admin" or row["target"] in monitor.managed:
                raise HTTPException(403,"관리자만 관제에서 제외된 사건을 보관할 수 있습니다.")
            # 관제 중단과 실제 복구를 구별한다. 다음에 대상이 복귀하면 새 경보로 시작한다.
            db.execute("UPDATE incidents SET closed=? WHERE id=? AND closed IS NULL",(now,incident))
        elif edit.status=="done" and row["recovered"] is None:
            raise HTTPException(409,"실제 복구가 확인된 후 완료할 수 있습니다.")
        elif row["recovered"] is None:
            db.execute("""UPDATE incidents SET ack_by=?,ack_at=? WHERE id=? AND ack_at IS NULL""",
                       (actor.username,now,incident))
        finish = None if edit.status=="working" else now
        db.execute("""UPDATE tickets SET status=?,owner=?,version=version+1,severity=?,finished=?
                      WHERE incident=?""",(edit.status,actor.username,edit.severity,finish,incident))
        add_event(db,incident,now,actor.username,edit.status,edit.severity+" · "+edit.detail)
        audit(db,actor.username,"ticket."+edit.status,str(incident))
    return {"version":edit.version+1}


def plan(monitor, actor, entry):
    """점검이 시작되면 기록은 계속하지만 경보 생성·복구·SLA에서는 제외한다."""
    now = time.time()
    if entry.target not in monitor.managed or not now-60<=entry.starts<=now+366*DAY or not (
            max(now,entry.starts)<entry.ends<=entry.starts+31*DAY):
        raise HTTPException(422,"관제 대상과 점검 시간을 확인하세요. 최대 기간은 31일입니다.")
    start = max(entry.starts,now)
    with monitor.ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        require_actor(db,actor,WRITERS)
        if db.execute("""SELECT 1 FROM maintenance WHERE target=? AND cancelled IS NULL
                         AND starts<? AND ends>?""",(entry.target,entry.ends,start)).fetchone():
            raise HTTPException(409,"기존 점검과 시간이 겹칩니다.")
        db.execute("""INSERT INTO maintenance(target,starts,ends,reason,actor) VALUES(?,?,?,?,?)""",
                   (entry.target,start,entry.ends,entry.detail,actor.username))
        audit(db,actor.username,"maintenance.add",entry.target)
    return {"created":True}


def cancel(ledger, actor, number):
    """취소 전 자료를 소급 변경하지 않는다. 이미 종료·취소된 항목은 다시 수정할 수 없다."""
    with ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        require_actor(db,actor,WRITERS)
        now = time.time()
        if db.execute("UPDATE maintenance SET cancelled=? WHERE id=? AND cancelled IS NULL AND ends>?",
                      (now,number,now)).rowcount!=1:
            raise HTTPException(409,"진행 또는 예정된 점검만 취소할 수 있습니다.")
        audit(db,actor.username,"maintenance.cancel",str(number))
    return {"cancelled":True}


def bounds(period, at, previous=False):
    """UTC 자정과 월요일을 기준으로 한다. 월별 경계는 달력으로 구해 윤년을 반영한다."""
    current = datetime.fromtimestamp(at, timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    if period=="monthly":
        start = current.replace(day=1)
        end = (start+timedelta(days=32)).replace(day=1)
    elif period=="weekly":
        start = current-timedelta(days=current.weekday())
        end = start+timedelta(days=7)
    else:
        start, end = current,current+timedelta(days=1)
    if previous:
        return bounds(period,start.timestamp()-1)
    return int(start.timestamp()),int(end.timestamp())


def report(db, period, at, goal, previous=False):
    """표본 기반 SLA와 복구시간 통계를 분리한다. 미복구·보관 건은 복구 평균에서 제외한다."""
    start,end = bounds(period,at,previous)
    values = db.execute("""SELECT target,sum(total) AS n,sum(good) AS good,sum(excluded) AS skipped,sum(unknown_count) AS missing
        FROM rollups WHERE day>=? AND day<? GROUP BY target ORDER BY target""",(start,end))
    names = {r["target"]:r["name"] for r in db.execute("SELECT target,name FROM registry")}
    services = []
    for row in values:
        n,good = int(row["n"]),int(row["good"])
        rate = good*100/n if n else None
        services.append(dict(name=names.get(row["target"],"이전 대상"),total=n,good=good,
                             excluded=int(row["skipped"]),unknown=int(row["missing"]),availability=rate,
                             met=rate>=goal if rate is not None else None))
    # 동일 대상에서 완결된 두 장애 구간 사이의 정상 운전 간격만 계산한다.
    # 첫 장애 이전과 마지막 장애 이후는 관측 경계가 불명확하므로 포함하지 않는다.
    durations, gaps, last = [], [], {}
    count = 0
    for t in db.execute("""SELECT target,opened,recovered FROM tickets
              WHERE opened>=? AND opened<? ORDER BY target,opened""",(start,end)):
        count+=1
        key=t["target"]
        if last.get(key) is not None and t["opened"]>=last[key]:
            gaps.append(t["opened"]-last[key])
        last[key]=None
        if t["recovered"] is not None and t["opened"]<=t["recovered"]<end:
            durations.append(t["recovered"]-t["opened"])
            last[key]=t["recovered"]
    return dict(period=period,start=start,end=end,goal=goal,services=services,incidents=count,
                mttr=sum(durations)/len(durations) if durations else None,
                mtbf=sum(gaps)/len(gaps) if gaps else None,recoveries=len(durations),gaps=len(gaps))


def publish_reports(ledger, goal, now=None):
    """시작 시와 UTC 날짜 변경 시에 직전 완료 기간의 보고서를 자동 생성한다."""
    now = time.time() if now is None else now
    with ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for period in ("daily","weekly","monthly"):
            item = report(db,period,now,goal,previous=True)
            db.execute("""INSERT INTO reports(period,start,payload) VALUES (?,?,?)
                ON CONFLICT(period,start) DO NOTHING""",(period,item["start"],encode(item)))
        db.execute("DELETE FROM rollups WHERE day<?",(int(now//DAY-400)*DAY,))
        db.execute("DELETE FROM reports WHERE start<?",(int(now//DAY-400)*DAY,))
        db.execute("DELETE FROM outbox WHERE due<? AND state='sent'",(now-30*DAY,))


def telemetry(ledger, source, point):
    """각 호스트의 최신 720개 측정을 보존한다. 동일한 Agent 캐시를 여러 번 세지 않는다."""
    with ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""INSERT INTO telemetry VALUES (?,?,?) ON CONFLICT(source,at) DO NOTHING""",
                   (source,point["at"],encode(point)))
        db.execute("""DELETE FROM telemetry WHERE source=? AND at <=
                   (SELECT at FROM telemetry WHERE source=? ORDER BY at DESC LIMIT 1 OFFSET 720)""",
                   (source,source))


def read_series(db, source, until):
    """판정 시각보다 뒤의 표본을 제외해 피드백을 입력하는 순간에도 같은 과거 조건을 사용한다."""
    return [json.loads(r[0]) for r in db.execute("""SELECT payload FROM telemetry WHERE source=?
                  AND at<=? ORDER BY at""",(source,until))]


def label(monitor, actor, entry):
    """브라우저가 만든 숫자를 신뢰하지 않는다. 서버가 시각과 출처를 대조하고 임계치를 재계산한다."""
    from .intelligence import analyze
    with monitor.ledger.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        require_actor(db,actor,WRITERS)
        series = read_series(db,entry.source,entry.at)
        if not series or series[-1]["at"]!=entry.at:
            raise HTTPException(409,"평가 대상 측정이 보존 범위를 벗어났습니다.")
        output = analyze(series,[],[],now=entry.at)
        item = next(x for x in output["anomalies"] if x["metric"]==entry.metric)
        if item["threshold"] is None:
            raise HTTPException(409,"연속 관측 자료가 충분하지 않습니다.")
        inserted = db.execute("""INSERT INTO feedback VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(source,at,metric) DO NOTHING""",
            (entry.source,entry.at,entry.metric,item["value"],item["threshold"],int(entry.actual),actor.username))
        if not inserted.rowcount:
            raise HTTPException(409,"이미 평가한 관측입니다.")
        audit(db,actor.username,"feedback."+entry.metric,entry.source)
    return {"recorded":True}


def assess(monitor, source, query):
    """최근 관측과 분류된 로그, 별칭과 자동 요약만 검색한다. 내부 조치 메모는 검색 대상이 아니다."""
    from .intelligence import analyze, compare
    if source!="host" and (source not in monitor.managed or monitor.managed[source].kind!="agent"):
        raise HTTPException(404,"분석 호스트를 확인하세요.")
    sources = monitor.connectors.snapshot() if monitor.connectors else []
    logs = [line for row in sources if row["kind"]=="syslog" for line in row["logs"]]
    with monitor.ledger.connection() as db:
        points = read_series(db,source,time.time())
        history = [dict(r) for r in db.execute("""SELECT t.incident AS id,COALESCE(r.name,'과거 대상') AS name,
            t.opened,t.recovered AS closed,t.summary FROM tickets t LEFT JOIN registry r ON r.target=t.target
            ORDER BY t.incident DESC LIMIT 500""")]
        labels = [dict(dict(r),actual=bool(r["actual"])) for r in db.execute(
            "SELECT metric,value,threshold,actual FROM feedback WHERE source=? ORDER BY at DESC LIMIT 5000",(source,))]
    result = analyze(points,logs,history,query)
    return dict(result,comparison=compare(labels),source=source,log_count=len(logs))


def overview(monitor, actor):
    """전체 운영 기록은 운영자에게만 공개한다. 원본 로그·주소·알림 비밀값은 반환하지 않는다."""
    now = time.time()
    connector_rows = monitor.connectors.snapshot() if monitor.connectors else []
    ext = {x["name"]:x for x in connector_rows}
    with monitor.ledger.connection() as db:
        db.execute("BEGIN")
        require_actor(db,actor,WRITERS)
        nodes = []
        for key,t in monitor.managed.items():
            last = db.execute("SELECT at,state FROM samples WHERE target=? ORDER BY id DESC LIMIT 1",
                              (key,)).fetchone()
            ttl = monitor.freshness(t)
            state = last["state"] if last and last["at"]>=monitor.started and 0<=now-last["at"]<=ttl else "unknown"
            live = ext.get(t.name,{})
            if live.get("state")=="unknown" or key in monitor.errors:
                state="unknown"
            if window_active(db,key,now):
                state="maintenance"
            nodes.append(dict(key=key,kind=t.kind,name=t.name,state=state,at=last["at"] if last else None,
                              metrics=live.get("metrics",{}),summary=live.get("summary","")))
        # 미결 사건이 완료 목록에 밀리지 않도록 먼저 정렬한다. 화면 필터는 이 200건 안에서 동작한다.
        tasks = [dict(dict(r),managed=r["target"] in monitor.managed) for r in db.execute("""
            SELECT t.*,COALESCE(r.name,'이전 대상') AS name FROM tickets t LEFT JOIN registry r
            ON t.target=r.target ORDER BY (finished IS NOT NULL),incident DESC LIMIT 200""")]
        windows = [dict(r) for r in db.execute("""SELECT m.*,r.name FROM maintenance m LEFT JOIN registry r
                   ON m.target=r.target WHERE m.cancelled IS NULL AND m.ends>? ORDER BY starts LIMIT 100""",(now,))]
        deliveries = [dict(r) for r in db.execute("""SELECT channel,state,count(*) AS n FROM outbox
                       GROUP BY channel,state ORDER BY channel,state""")]
        archives = [dict(r) for r in db.execute("SELECT period,start FROM reports ORDER BY start DESC LIMIT 100")]
    return dict(nodes=nodes,edges=monitor.policy.edges,tickets=tasks,windows=windows,deliveries=deliveries,
                channels=monitor.policy.channels,reports=archives,backup=monitor.last_backup,
                storage=monitor.ledger.backend,errors=len(monitor.errors),at=now)


def install(app, monitor, web):
    """관리자와 운영자만 운영센터에 접근한다. 쓰기는 공통 CSRF·읽기 전용 검사도 거친다."""
    ledger = monitor.ledger

    @app.get("/ops")
    def page():
        """정적 파일에 계정·메모를 담지 않고 세션 확인 후 API로 가져온다."""
        return FileResponse(web/"ops.html")

    @app.get("/api/ops")
    def status(request: Request):
        """구성에 등록된 장비와 연동기, 진행 중인 티켓과 점검 일정을 반환한다."""
        return overview(monitor,request.state.actor)

    @app.get("/api/ops/tickets/{incident}")
    def events(incident: int = PathId(gt=0,le=2**63-1)):
        """사건별 이력은 추가 순서로 반환한다."""
        with ledger.connection() as db:
            return [dict(r) for r in db.execute("SELECT * FROM ticket_events WHERE incident=? ORDER BY id",
                                                (incident,))]

    @app.post("/api/ops/tickets/{incident}")
    def transition(request: Request, edit: TicketEdit, incident:int=PathId(gt=0,le=2**63-1)):
        """상태·등급·조치 내용을 같은 버전으로 저장한다."""
        return edit_ticket(monitor,request.state.actor,incident,edit)

    @app.post("/api/ops/maintenance",status_code=201)
    def schedule(request: Request, entry: Window):
        """중복 점검 창은 허용하지 않는다."""
        return plan(monitor,request.state.actor,entry)

    @app.post("/api/ops/maintenance/{number}/cancel")
    def unschedule(request: Request, number:int=PathId(gt=0,le=2**63-1)):
        """점검 기록은 삭제하지 않고 취소 시각을 남긴다."""
        return cancel(ledger,request.state.actor,number)

    @app.get("/api/ops/report")
    def export(period:Period="daily", start:int|None=Query(None,ge=0,le=2**40)):
        """자동 확정한 보고서와 아직 진행 중인 현재 기간을 구분한다."""
        with ledger.connection() as db:
            if start is None:
                return report(db,period,time.time(),monitor.policy.sla)
            row = db.execute("SELECT payload FROM reports WHERE period=? AND start=?",(period,start)).fetchone()
            if not row:
                raise HTTPException(404,"해당 기간의 보고서가 없습니다.")
            return json.loads(row[0])

    @app.get("/api/ops/analysis")
    def analysis(source:str=Query("host",max_length=80),q:str=Query("",max_length=160)):
        """질의는 외부 전송하지 않으며 수집 범위나 실행 설정을 바꾸지 않는다."""
        return assess(monitor,source,q)

    @app.post("/api/ops/feedback",status_code=201)
    def feedback(request:Request, entry:Label):
        """운영자 확인 결과를 저장한다. 학습 모델을 자동으로 교체하지 않는다."""
        return label(monitor,request.state.actor,entry)
