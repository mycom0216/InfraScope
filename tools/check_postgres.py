"""격리된 CI PostgreSQL에서 계정·재생·티켓·통계 저장과 별도 DB 복원까지 검사한다."""
from pathlib import Path
import os
import secrets
import sys
import time
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import operations as ops
from app.auth import Accounts, Credentials
from app.backup import create, restore_postgres
from app.live import Monitor, Target
from app.postgres import PostgresLedger, driver, single_postgres
from app.scenarios import catalog


def check():
    """이 스크립트는 새로 만든 CI 전용 DB에서만 실행한다. 실제 사용자 계정을 읽지 않는다."""
    if os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("PGDATABASE")!="is_lab":
        raise RuntimeError("일회용 GitHub Actions DB가 필요합니다.")
    pg=driver()
    with tempfile.TemporaryDirectory() as temp, single_postgres():
        folder=Path(temp)
        runs=catalog()
        ledger=PostgresLedger(folder/"unused",runs)
        try:
            with single_postgres():
                raise AssertionError("중복 수집 허용")
        except ValueError as err:
            assert "DB lock" in str(err)
        accounts=Accounts(ledger)
        creds=Credentials(username="sample",password=secrets.token_urlsafe(18))
        accounts.add(creds,code=accounts.setup_code)
        actor=accounts.current(accounts.login(creds,"127.0.0.1"))
        rid=next(iter(runs))
        assert ledger.append(rid,0,0,"memo","CI",actor)["version"]==1
        target=Target(name="lab",kind="tcp",host="127.0.0.1",port=8040)
        monitor=Monitor(ledger,[target],5)
        for i,state in enumerate(["fail","ok","ok","ok"]):
            monitor.record(target,{"state":state,"error":"refused" if i==0 else None},monitor.started+i)
            if i==0:
                monitor.ack(actor,monitor.snapshot(internal=True)["incidents"][0]["id"])
        event=ops.overview(monitor,actor)["tickets"][0]
        assert event["status"]=="working" and event["recovered"]
        ops.edit_ticket(monitor,actor,event["incident"],ops.TicketEdit(version=event["version"],
                        detail="CI",severity="Minor",status="done"))
        ops.telemetry(ledger,"host",dict(cpu=10,ram=55,disk=40,at=time.time()))
        ops.publish_reports(ledger,99.9,monitor.started+90000)
        with ledger.connection() as db:
            summary=ops.report(db,"daily",monitor.started,99.9)
            assert summary["services"][0]["availability"]==75.0
        stored=PostgresLedger(folder/"unused",runs)
        assert stored.history(rid)["notes"][0]["author"]=="sample"
        print("OK | PostgreSQL | session, lock, replay, acknowledgment, recovery, ticket, SLA")
        archive=create(ledger,folder)
        restore_postgres(archive)
        with pg.connect(os.environ["INFRASCOPE_RESTORE_DSN"]) as db:
            assert db.execute("SELECT status FROM infrascope.tickets").fetchone()==("done",)
            assert db.execute("SELECT body FROM infrascope.notes").fetchone()==("CI",)
            assert db.execute("SELECT count(*) FROM infrascope.reports").fetchone()==(3,)
        print("OK | pg_dump -> pg_restore into empty database | reports, tickets, notes")


if __name__=="__main__":
    check()
