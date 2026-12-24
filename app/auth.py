"""계정별 권한, 세션, 최초 등록과 감사 이력. 비밀번호와 세션 원문은 DB에 쓰지 않는다."""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from pydantic import Field, field_validator

from .schema import Contract

# 비밀번호에는 매번 다른 소금을 생성하는 Argon2id를 사용한다.
# 무작위 세션 식별자는 DB에 조회용 SHA-256 요약만 저장하며, 비밀번호 해시와 용도가 다르다.
HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
LIFETIME = 8 * 60 * 60
ROLES = Literal["admin", "operator", "viewer"]
USER_PATTERN = r"^[a-z][a-z0-9_.-]{2,31}$"
SQL = """
CREATE TABLE IF NOT EXISTS accounts (
  username TEXT PRIMARY KEY NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','operator','viewer')),
  active INTEGER NOT NULL CHECK(active IN (0,1)),
  created INTEGER NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS sessions (
  digest TEXT PRIMARY KEY NOT NULL,
  username TEXT NOT NULL REFERENCES accounts(username),
  expires INTEGER NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS session_owner ON sessions(username);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, at INTEGER NOT NULL,
  actor TEXT NOT NULL, event TEXT NOT NULL, subject TEXT NOT NULL
) STRICT;
"""


class Credentials(Contract):
    """가입과 로그인 모두 같은 아이디 규칙을 적용한다. 비밀번호는 공백을 보존한다."""

    username: str = Field(pattern=USER_PATTERN)
    password: str = Field(min_length=12, max_length=128, repr=False)

    @field_validator("password")
    @classmethod
    def password_not_blank(cls, value: str) -> str:
        """공백만 있는 비밀번호는 계정 생성 전에 거부한다."""
        if not value.strip():
            raise ValueError("공백만으로 비밀번호를 만들 수 없습니다.")
        return value


class Bootstrap(Credentials):
    """최초 등록 시 서버 콘솔에서만 표시한 일회용 난수가 필요하다."""

    code: str = Field(min_length=1, max_length=100, repr=False)


class NewUser(Credentials):
    """관리자만 계정 역할을 지정할 수 있다."""

    role: ROLES


class Access(Contract):
    """역할과 활성 여부를 한 번에 적용해 중간 권한 상태를 만들지 않는다."""

    role: ROLES
    active: bool
    # 관리자가 목록을 열었을 당시의 상태다. 이후 변경을 덮어쓰지 않는 데 사용한다.
    expected_role: ROLES
    expected_active: bool


class PasswordChange(Contract):
    """기존 비밀번호를 다시 확인해 열린 화면만으로는 계정을 바꿀 수 없게 한다."""

    current: str = Field(min_length=12, max_length=128, repr=False)
    password: str = Field(min_length=12, max_length=128, repr=False)


@dataclass(frozen=True)
class Actor:
    """사용자가 요청 본문에 넣은 이름 대신 DB에서 확인한 세션 정보만 사용한다."""

    username: str
    role: str
    digest: str
    csrf: str

    @property
    def operator(self) -> bool:
        """운영 기록 및 기술 보고서 권한을 판별한다."""
        return self.role in ("admin", "operator")


def digest(value: str) -> str:
    """세션 쿠키와 CSRF 토큰은 서로 다른 입력으로 요약해 사용한다."""
    return hashlib.sha256(value.encode()).hexdigest()


def audit(db, actor: str, event: str, subject: str = "") -> None:
    """중요 변경과 같은 트랜잭션에 기록한다. 메모 본문, 비밀번호, IP는 남기지 않는다."""
    db.execute("INSERT INTO audit(at,actor,event,subject) VALUES (?,?,?,?)",
               (int(time.time()), actor, event, subject))
    db.execute("DELETE FROM audit WHERE id <= (SELECT max(id)-2000 FROM audit)")


def require_actor(db, actor: Actor, roles: tuple[str, ...]) -> None:
    """쓰기 잠금 획득 직후 다시 검사한다. 대기 중 취소된 권한으로 쓰지 않도록 한다."""
    row = db.execute("""SELECT a.role FROM accounts a JOIN sessions s USING(username)
        WHERE s.digest=? AND s.username=? AND s.expires>? AND a.active=1""",
        (actor.digest,actor.username,int(time.time()))).fetchone()
    if not row or row[0] not in roles:
        raise HTTPException(403,"계정 권한 또는 세션이 변경됐습니다.")


class Accounts:
    """초기 관리자 생성, 로그인, 세션 폐기와 계정 관리를 한 저장소에서 처리한다."""

    def __init__(self, ledger):
        """프로세스마다 별도의 세션 검증 보조 키와 초기 코드 유효 시간을 준비한다."""
        self.ledger = ledger
        self.key = secrets.token_hex(32)
        self.setup_code = secrets.token_urlsafe(24) if self.empty() else None
        self.deadline = time.monotonic() + 900
        self.lock = threading.Lock()
        self.attempts = {}
        # 존재하지 않는 회원도 유사한 비용으로 확인한다. 동시에 너무 많은 메모리를 쓰지 않게 한다.
        self.slots = threading.BoundedSemaphore(2)
        self.dummy = HASHER.hash(secrets.token_urlsafe(32))

    def empty(self):
        """이전 버전 DB에는 사용자 표가 비어 있을 수 있다."""
        with self.ledger.connection() as db:
            return db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone() is None

    def throttle(self, address: str):
        """실패가 반복되면 1분간 호출 수를 제한한다. 프록시가 보낸 주소는 신뢰하지 않는다."""
        now = time.monotonic()
        with self.lock:
            if len(self.attempts) >= 1024:
                self.attempts = {k:q for k,q in self.attempts.items() if q and q[-1] > now-60}
                if len(self.attempts) >= 1024 and address not in self.attempts:
                    raise HTTPException(429,"잠시 후 다시 시도하세요.")
            history = self.attempts.setdefault(address,deque())
            while history and history[0] <= now-60:
                history.popleft()
            if len(history) >= 10:
                raise HTTPException(429,"인증 시도가 많습니다. 1분 뒤 다시 시도하세요.")
            history.append(now)

    def add(self, entry: Credentials, *, actor: Actor | None = None, code: str = ""):
        """최초 관리자와 이후 관리자 초대를 분리한다. 동시 등록은 직렬화한다."""
        if entry.username=="legacy":
            raise HTTPException(422,"이전 기록에 사용되는 이름입니다.")
        if actor is None:
            initial = self.setup_code
            if not initial or time.monotonic() > self.deadline or not secrets.compare_digest(
                    code.encode(), initial.encode()):
                raise HTTPException(403,"초기 등록 코드가 올바르지 않거나 만료되었습니다.")
        with self.slots:
            encoded = HASHER.hash(entry.password)
        with self.ledger.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if actor:
                require_actor(db,actor,("admin",))
            elif db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                raise HTTPException(409,"이미 초기 등록이 완료됐습니다.")
            role = entry.role if actor else "admin"
            try:
                db.execute("INSERT INTO accounts VALUES (?,?,?,1,?)",
                           (entry.username,encoded,role,int(time.time())))
            except sqlite3.IntegrityError:
                raise HTTPException(409,"이미 등록된 아이디입니다.") from None
            audit(db,actor.username if actor else entry.username,"user.create",entry.username+"/"+role)
        if actor is None:
            self.setup_code = None

    def verify(self, encoded: str, password: str) -> bool:
        """형식이 손상된 해시와 불일치를 모두 인증 실패로 처리한다."""
        with self.slots:
            try:
                return HASHER.verify(encoded,password)
            except (VerificationError, InvalidHashError):
                return False

    def login(self, entry: Credentials, address: str) -> str:
        """계정 비활성화와 비밀번호 변경이 인증 도중 발생해도 새 세션이 생기지 않게 한다."""
        self.throttle(address)
        with self.ledger.connection() as db:
            row = db.execute("SELECT password_hash FROM accounts WHERE username=? AND active=1",
                             (entry.username,)).fetchone()
        valid = self.verify(row[0] if row else self.dummy,entry.password)
        now, raw = int(time.time()), secrets.token_urlsafe(32)
        with self.ledger.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if valid and row and db.execute(
                "SELECT 1 FROM accounts WHERE username=? AND password_hash=? AND active=1",
                (entry.username,row[0])).fetchone():
                db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
                db.execute("INSERT INTO sessions VALUES(?,?,?)",(digest(raw),entry.username,now+LIFETIME))
                audit(db,entry.username,"login")
            else:
                audit(db,entry.username,"login.denied")
                raw = ""
        if not raw:
            raise HTTPException(401,"아이디 또는 비밀번호를 확인하세요.")
        with self.lock:
            self.attempts.pop(address,None)
        return raw

    def current(self, raw: str) -> Actor | None:
        """매 요청에서 현재 권한을 재조회한다. 서버 재시작 시 CSRF 값도 교체된다."""
        if not raw or len(raw) > 128:
            return None
        identifier = digest(raw)
        with self.ledger.connection() as db:
            row = db.execute("""SELECT username,role FROM sessions JOIN accounts USING(username)
                 WHERE digest=? AND active=1 AND expires>?""",(identifier,int(time.time()))).fetchone()
        return Actor(row[0],row[1],identifier,digest(self.key+raw)) if row else None

    def logout(self, actor):
        """접속 중인 브라우저의 세션만 제거한다."""
        with self.ledger.connection() as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (actor.digest,))
            audit(db,actor.username,"logout")

    def change(self, actor, entry):
        """본인의 현재 비밀번호를 검증하고 모든 로그인 세션을 즉시 회수한다."""
        with self.ledger.connection() as db:
            old = db.execute("SELECT password_hash FROM accounts WHERE username=?", (actor.username,)).fetchone()
        if not old or not self.verify(old[0], entry.current):
            raise HTTPException(403,"현재 비밀번호를 확인하세요.")
        if entry.password == entry.current or not entry.password.strip():
            raise HTTPException(422,"다른 비밀번호를 입력하세요.")
        with self.slots:
            encoded = HASHER.hash(entry.password)
        with self.ledger.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            require_actor(db, actor, ("admin","operator","viewer"))
            db.execute("UPDATE accounts SET password_hash=? WHERE username=?", (encoded,actor.username))
            db.execute("DELETE FROM sessions WHERE username=?", (actor.username,))
            audit(db,actor.username,"password.change")

    def update(self, actor: Actor, username: str, access: Access):
        """자신의 권한을 낮추거나 마지막 관리자를 정지시키지 못하도록 한다."""
        if actor.username == username:
            raise HTTPException(409,"자기 계정의 권한과 사용 여부는 다른 관리자가 바꿔야 합니다.")
        with self.ledger.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            require_actor(db,actor,("admin",))
            # 읽은 상태와 현재 상태를 같은 쓰기 트랜잭션에서 비교한다. 다른 관리자가
            # 방금 정지한 계정을 뒤늦은 역할 변경이 다시 켜는 일을 막는다.
            old = db.execute("SELECT role,active FROM accounts WHERE username=?", (username,)).fetchone()
            if not old:
                raise HTTPException(404,"계정을 찾을 수 없습니다.")
            if tuple(old) != (access.expected_role, access.expected_active):
                raise HTTPException(409,"다른 관리자가 설정을 바꿨습니다. 새로고침 후 다시 확인하세요.")
            db.execute("UPDATE accounts SET role=?,active=? WHERE username=?",
                       (access.role,int(access.active),username))
            db.execute("DELETE FROM sessions WHERE username=?",(username,))
            audit(db,actor.username,"user.update",f"{username}/{access.role}/{'on' if access.active else 'off'}")

    def listing(self, actor: Actor, *, logs=False):
        """관리자용 명시적 열만 반환한다. 비밀번호 해시와 세션 식별자는 제외한다."""
        with self.ledger.connection() as db:
            require_actor(db,actor,("admin",))
            sql = ("SELECT id,at,actor,event,subject FROM audit ORDER BY id DESC LIMIT 100" if logs
                   else "SELECT username,role,active,created FROM accounts ORDER BY username")
            return [dict(r) for r in db.execute(sql)]
