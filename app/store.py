"""캡처별 읽기 전용 시점 기록과 추가 전용 인수인계 내역을 SQLite에 저장한다."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .auth import SQL as ACCOUNT_SQL, audit, require_actor, Actor

# DB 식별자는 다른 프로그램의 데이터 파일을 잘못 선택하는 실수를 막기 위한 표지다.
APP_ID = 0x49534631
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY NOT NULL,
  source TEXT NOT NULL CHECK(source IN ('demo','wms-live','wms-stub')),
  title TEXT NOT NULL,
  digest TEXT NOT NULL CHECK(length(digest)=64)
) STRICT;
CREATE TABLE IF NOT EXISTS frames (
  run_id TEXT NOT NULL REFERENCES runs(id),
  idx INTEGER NOT NULL CHECK(idx >= 0),
  offset_ms INTEGER NOT NULL CHECK(offset_ms >= 0),
  payload TEXT NOT NULL CHECK(json_valid(payload)),
  PRIMARY KEY(run_id,idx),
  UNIQUE(run_id,offset_ms)
) STRICT;
CREATE TABLE IF NOT EXISTS notes (
  run_id TEXT NOT NULL,
  version INTEGER NOT NULL CHECK(version > 0),
  frame_idx INTEGER NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('memo','ack','handover')),
  body TEXT NOT NULL CHECK(length(trim(body)) BETWEEN 1 AND 500),
  created_at TEXT NOT NULL,
  PRIMARY KEY(run_id,version),
  FOREIGN KEY(run_id,frame_idx) REFERENCES frames(run_id,idx)
) STRICT;
CREATE TRIGGER IF NOT EXISTS immutable_note BEFORE UPDATE ON notes
BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER IF NOT EXISTS preserve_note BEFORE DELETE ON notes
BEGIN SELECT RAISE(ABORT,'append only'); END;
"""


class Conflict(Exception):
    """화면을 읽은 뒤 다른 창이 먼저 저장했다. 버전을 확인하기 전에는 덮어쓰지 않는다."""


def encode(frame: dict) -> str:
    """키 순서가 달라도 원문 대조 결과가 같도록 정렬한다."""
    return json.dumps(frame, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class Ledger:
    """요청별로 DB 연결을 열고 닫아 스레드 간 커넥션 공유를 피한다."""

    backend = "SQLite"

    def __init__(self, path: Path, runs: dict):
        """DB 종류를 먼저 검사하고 기존 실습 시점과 작성 기록을 유지하면서 스키마를 확장한다."""
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            existing = db.execute("PRAGMA application_id").fetchone()[0]
            busy = db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            if existing != APP_ID and (existing or busy):
                raise ValueError("다른 데이터베이스입니다. 새 DB 경로를 선택하세요.")
            # DDL과 초기 데이터 등록도 한 단위로 처리한다. 오류 시 본문 변경을 전부 취소한다.
            db.executescript(f"BEGIN IMMEDIATE; PRAGMA application_id={APP_ID};" + SCHEMA + ACCOUNT_SQL)
            # 1.0 DB를 처음 열 때만 기존 메모에 명시적인 과거 작성자 표식을 추가한다.
            if "author" not in {row["name"] for row in db.execute("PRAGMA table_info(notes)")}:
                db.execute("ALTER TABLE notes ADD COLUMN author TEXT NOT NULL DEFAULT 'legacy'")
            for item in runs.values():
                self._register(db, item)
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("점검 기록 데이터베이스를 확인하세요.")

    @contextmanager
    def connection(self):
        """예외 경로에서도 rollback과 close를 실행하고 외래 키를 항상 켠다."""
        db = sqlite3.connect(self.path, timeout=4)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _register(db, item):
        """같은 기록은 다시 넣지 않는다. 손상된 시점에 메모를 붙이는 것을 방지한다."""
        rid = item["id"]
        snapshot = [(rid, i, frame["t"], encode(frame)) for i, frame in enumerate(item["frames"])]
        row = db.execute("SELECT digest FROM runs WHERE id=?", (rid,)).fetchone()
        if row is None:
            db.execute("INSERT INTO runs VALUES (?,?,?,?)", (rid, item["source"], item["title"], item["digest"]))
            db.executemany("INSERT INTO frames VALUES (?,?,?,?)", snapshot)
        else:
            # 외부에서 DB를 수정했거나 식별자가 겹치면 원본을 보존하고 중단한다.
            saved = db.execute("SELECT run_id,idx,offset_ms,payload FROM frames WHERE run_id=? ORDER BY idx", (rid,))
            if row[0] != item["digest"] or snapshot != [tuple(r) for r in saved]:
                raise ValueError("보존된 점검 결과가 원본과 다릅니다. 별도 DB 경로로 실행하세요.")

    @staticmethod
    def _history(db, rid):
        """사용자가 작성한 순서와 업무를 재생하는 시점은 다르므로 둘 다 유지한다."""
        notes = db.execute(
            "SELECT version,frame_idx AS frame,action,body,author,created_at AS at FROM notes WHERE run_id=? ORDER BY version",
            (rid,),
        )
        records = [dict(row) for row in notes]
        return {"version": records[-1]["version"] if records else 0, "notes": records}

    def history(self, rid):
        """최근 버전과 메모를 같은 조회 결과로 반환한다."""
        with self.connection() as db:
            return self._history(db, rid)

    def append(self, rid: str, frame: int, version: int, action: str, body: str, actor: Actor | None = None):
        """먼저 쓰기 잠금을 확보한 후에 버전을 비교해 동시 저장 시 한 번만 성공시킨다."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if actor:
                require_actor(db,actor,("admin","operator"))
            latest = db.execute("SELECT COALESCE(MAX(version),0) FROM notes WHERE run_id=?", (rid,)).fetchone()[0]
            if version != latest:
                raise Conflict
            at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            name = actor.username if actor else "legacy"
            db.execute("INSERT INTO notes VALUES (?,?,?,?,?,?,?)", (rid, version+1, frame, action, body, at,name))
            audit(db,name,"note."+action,f"{rid}/{frame+1}")
            return self._history(db, rid)
