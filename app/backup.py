"""온라인 백업과 별도 위치 복원. 운영 DB를 덮어쓰는 복원 모드는 제공하지 않는다."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime, timezone

from .store import APP_ID


def digest(path):
    """파일 전체가 메모리에 올라가지 않도록 스트리밍으로 체크섬을 계산한다."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def verify(path):
    """체크섬은 전송 손상 검사용이다. 신뢰하는 별도 보관소의 백업만 복원해야 한다."""
    if not path.is_file() or digest(path)!=path.with_suffix(path.suffix+".sha256").read_text("ascii").strip():
        raise ValueError("백업 파일이나 체크섬을 확인하세요.")


def validate_sqlite(path):
    """테이블 종류, 전체 무결성, 외래 키가 모두 유효한 사본만 전달한다."""
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)
    try:
        if (db.execute("PRAGMA application_id").fetchone()[0]!=APP_ID or
            db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)] or
            db.execute("PRAGMA foreign_key_check").fetchone()):
            raise ValueError("백업 무결성 오류")
        db.execute("SELECT count(*) FROM runs").fetchone()
    finally:
        db.close()


def pg_tool(command, url=None):
    """비밀번호를 프로세스 인수에 넣지 않고 PostgreSQL 전용 도구에 전달한다."""
    env = {k:v for k,v in os.environ.items() if not k.startswith(("PG","INFRASCOPE_"))}
    if url:
        if "PGPASSWORD" in os.environ:
            env["PGPASSWORD"]=os.environ["PGPASSWORD"]
        from psycopg.conninfo import conninfo_to_dict
        settings = conninfo_to_dict(url)
        for key,value in settings.items():
            if key not in {"host","port","dbname","user","password","sslmode","sslrootcert","sslkey","sslcert",
                           "connect_timeout","passfile","hostaddr","service","application_name","channel_binding"}:
                raise ValueError("백업 도구에서 허용하지 않는 연결 옵션입니다.")
            env["PG"+("DATABASE" if key=="dbname" else key.upper())] = str(value)
        if not settings.get("dbname"):
            raise ValueError("백업과 복원에는 명시적인 DB 이름이 필요합니다.")
    subprocess.run(command,check=True,env=env,timeout=600,stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def check_major(url,tool):
    """DB 서버와 같은 주 버전의 도구를 요구해 구버전 서버에서 읽지 못할 덤프를 피한다."""
    from .postgres import driver
    import re
    info = subprocess.check_output([tool,"--version"],timeout=10,text=True)
    major = re.search(r"PostgreSQL\)\s+(\d+)",info)
    with driver().connect(url,connect_timeout=5) as db:
        if not major or int(major[1])!=db.info.server_version//10000:
            raise ValueError("PostgreSQL 서버와 백업 도구의 주 버전을 일치시키세요.")


def create(ledger, folder):
    """DB 자체의 일관된 스냅샷을 얻고 검증이 끝난 뒤 같은 볼륨에서 최종 이름을 부여한다."""
    folder = Path(folder).resolve()
    folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    pg = ledger.backend=="PostgreSQL"
    suffix = ".dump" if pg else ".sqlite3"
    name = "infrascope-"+datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")+suffix
    path = folder/name
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        stage=Path(temp)/name
        if pg:
            from .postgres import dsn
            check_major(dsn(),"pg_dump")
            pg_tool(["pg_dump","-w","-Fc","--schema=infrascope","-f",str(stage)],dsn())
            # 압축 해제·전체 SQL 변환이 성공하는지 확인한다. 실제 복원 검사는 별도 DB에서 한다.
            pg_tool(["pg_restore","--no-owner","--no-privileges","--file="+os.devnull,str(stage)])
        else:
            with ledger.connection() as src:
                target = sqlite3.connect(stage)
                try:
                    src.backup(target,pages=256)
                finally:
                    target.close()
            validate_sqlite(stage)
        stage.chmod(0o600)
        stage.rename(path)
        path.with_suffix(suffix+".sha256").write_text(digest(path)+"\n",encoding="ascii")
    return path


def automatic(ledger, folder, hours):
    """같은 저장소의 직전 검증 파일이 있으면 재시작이 반복돼도 불필요한 복사를 피한다."""
    # 저장소마다 전용 백업 폴더를 사용한다. 이전 백업을 자동으로 삭제하지 않는다.
    suffix = ".dump" if ledger.backend=="PostgreSQL" else ".sqlite3"
    latest = max(folder.glob("infrascope-*"+suffix),default=None)
    if latest and 0<=time.time()-latest.stat().st_mtime<hours*3600:
        try:
            verify(latest)
            return latest.stat().st_mtime
        except (ValueError,OSError):
            pass
    return create(ledger,folder).stat().st_mtime


def restore_sqlite(source,destination):
    """복원 도중 오류가 발생해도 원본 DB를 바꾸지 않는다. 목적지는 새 파일만 허용한다."""
    import shutil
    verify(source)
    validate_sqlite(source)
    destination.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with source.open("rb") as src, destination.open("xb") as target:
        destination.chmod(0o600)
        shutil.copyfileobj(src,target)
    validate_sqlite(destination)
    if digest(source)!=digest(destination):
        raise ValueError("복원 내용이 일치하지 않습니다.")


def restore_postgres(source):
    """전용 복원 DSN이 가리키는 빈 DB에 한 트랜잭션으로 복원한다. 기존 스키마 삭제는 금지한다."""
    from .postgres import driver
    pg = driver()
    verify(source)
    url=os.environ.get("INFRASCOPE_RESTORE_DSN")
    if not url or url==os.environ.get("INFRASCOPE_DSN"):
        raise ValueError("복원 전용 빈 PostgreSQL DB를 지정하세요.")
    check_major(url,"pg_restore")
    with pg.connect(url,connect_timeout=5) as db:
        if db.execute("""SELECT 1 FROM pg_namespace WHERE nspname='infrascope'
                 UNION ALL SELECT 1 FROM information_schema.tables
                 WHERE table_schema NOT IN ('pg_catalog','information_schema') LIMIT 1""").fetchone():
            raise ValueError("비어 있는 DB로만 복원할 수 있습니다.")
    pg_tool(["pg_restore","-w","--no-owner","--no-privileges","--single-transaction",
             "--dbname="+pg.conninfo.conninfo_to_dict(url)["dbname"],str(source)],url)
    with pg.connect(url,connect_timeout=5) as db:
        db.execute("SELECT count(*) FROM infrascope.runs").fetchone()
