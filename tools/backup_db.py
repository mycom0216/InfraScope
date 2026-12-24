"""실행 중 백업과 새 DB로의 복원 검증용 CLI. 실행기와 동일한 서버 계정으로 사용한다."""
from pathlib import Path
import sys
import argparse
from contextlib import contextmanager
import sqlite3

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.backup import create, restore_sqlite, restore_postgres


class Existing:
    """기존 SQLite 파일을 읽기 전용으로 열어 백업이 새 DB를 생성하지 않게 한다."""

    backend = "SQLite"

    @contextmanager
    def connection(self):
        db=sqlite3.connect(self.path.resolve(strict=True).as_uri()+"?mode=ro",uri=True)
        try:
            yield db
        finally:
            db.close()


def main():
    """복원 대상은 별도 파일 또는 별도의 INFRASCOPE_RESTORE_DSN으로 제한한다."""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres",action="store_true")
    parser.add_argument("--db",type=Path)
    action=parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--backup",type=Path,metavar="FOLDER")
    action.add_argument("--restore",type=Path,metavar="ARCHIVE")
    args=parser.parse_args()
    if args.postgres==bool(args.db):
        parser.error("--db 또는 --postgres 중 한 가지를 지정하세요.")
    if args.backup:
        db=Existing()
        db.path=args.db
        if args.postgres:
            db.backend="PostgreSQL"
        print(create(db,args.backup))
    else:
        if args.postgres:
            restore_postgres(args.restore)
        else:
            restore_sqlite(args.restore,args.db)
        print("Restored and verified")


if __name__=="__main__":
    try:
        main()
    except Exception:
        raise SystemExit("백업·복원 실패. 경로와 권한, 도구 설치, 체크섬과 새 목적지를 확인하세요.") from None
