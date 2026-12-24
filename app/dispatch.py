"""외부 알림 설정과 발송 대기열. 기본 설정에서는 네트워크 발송을 하지 않는다."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
from email.message import EmailMessage
import smtplib
import ssl
import time
from urllib.parse import urlsplit
from typing import Literal

from pydantic import Field, model_validator

from .schema import Contract, unique_fields

# 실제 비밀값은 서버 프로세스의 환경변수에만 주입한다. 구성 파일에는 변수 이름만 쓴다.
ENV = r"^[A-Z][A-Z0-9_]{0,95}$"


class Mail(Contract):
    """STARTTLS를 지원하는 인증된 SMTP 서버에서 단일 수신 주소로 발송한다."""

    host: str = Field(pattern=r"^[a-zA-Z0-9.-]{1,253}$")
    port: int = Field(default=587,ge=1,le=65535)
    sender: str = Field(pattern=r"^[^\s,;<>@]+@[^\s,;<>@]+$")
    recipient: str = Field(pattern=r"^[^\s,;<>@]+@[^\s,;<>@]+$")
    user_env: str = Field(pattern=ENV)
    password_env: str = Field(pattern=ENV)


class Policy(Contract):
    """알림과 토폴로지는 명시적으로 설정한 연결에만 적용한다."""

    sla: float = Field(default=99.9,gt=0,le=100)
    edges: list[list[str]] = Field(default_factory=list,max_length=128)
    slack_env: str | None = Field(default=None,pattern=ENV)
    discord_env: str | None = Field(default=None,pattern=ENV)
    email: Mail | None = None
    backup_dir: str | None = Field(default=None,min_length=1,max_length=512)
    backup_hours: int = Field(default=24,ge=1,le=168)

    @model_validator(mode="after")
    def check_links(self):
        """방향은 호출자에서 의존 대상으로 고정한다. 순환 의존은 시각화할 수 있다."""
        if any(len(pair)!=2 or pair[0]==pair[1] or any(not 0<len(x)<=80 for x in pair)
               for pair in self.edges):
            raise ValueError("연결은 서로 다른 두 이름으로 지정하세요.")
        return self

    @property
    def channels(self):
        """발송 주소는 응답에서 제외하고 활성 채널의 이름만 제공한다."""
        return [name for name,setting in (("slack", self.slack_env), ("discord",self.discord_env),
                                          ("email", self.email)) if setting]


def load_policy(path: Path | None):
    """파일 읽기 실패와 형식 오류 모두 입력 내용이나 비밀값을 로그에 남기지 않는다."""
    if not path:
        return Policy()
    try:
        with path.open("rb") as source:
            raw = source.read(65537)
        if len(raw)>65536:
            raise ValueError
        return Policy.model_validate(json.loads(raw.decode("utf-8-sig"),object_pairs_hook=unique_fields))
    except (ValueError, OSError, RecursionError, OverflowError):
        raise ValueError("운영 설정 파일과 알림 환경변수 이름을 확인하세요.") from None


def send(policy: Policy, channel: Literal["email","slack","discord"], text: str):
    """점검 별칭과 사건 번호만 전달한다. 메모·URL·로그·수집 원문은 넣지 않는다."""
    context = ssl.create_default_context()
    if channel=="email":
        config = policy.email
        message = EmailMessage()
        message["From"], message["To"] = config.sender, config.recipient
        message["Subject"] = "InfraScope incident update"
        message.set_content(text)
        with smtplib.SMTP(config.host,config.port,timeout=5) as client:
            client.starttls(context=context)
            client.login(os.environ[config.user_env],os.environ[config.password_env])
            client.send_message(message)
        return
    if channel not in ("discord","slack"):
        raise ValueError("허용되지 않은 알림 채널")
    # 전용 HTTPS 주소만 사용한다. 리디렉션은 따라가지 않고 오류 본문은 보관하지 않는다.
    discord = channel=="discord"
    value = os.environ[policy.discord_env if discord else policy.slack_env]
    url = urlsplit(value)
    domain, path = ("discord.com","/api/webhooks/") if discord else ("hooks.slack.com","/services/")
    if url.scheme!="https" or url.netloc!=domain or not url.path.startswith(path) or url.fragment or url.query:
        raise ValueError("알림 설정을 확인하세요.")
    body = {"content":text,"allowed_mentions":{"parse":[]}} if discord else {"text":text,"mrkdwn":False}
    client = http.client.HTTPSConnection(domain,timeout=5,context=context)
    try:
        client.request("POST",url.path,body=json.dumps(body),headers={"Content-Type":"application/json"})
        with client.getresponse() as response:
            if not 200<=response.status<300:
                raise OSError("알림 전달 실패")
    finally:
        client.close()


def queue(db, policy, incident, event, at, name, severity):
    """사건 생성/복구와 발송 예약을 함께 커밋한다. 동일 경보 반복 시 예약이 중복되지 않는다."""
    for channel in policy.channels:
        message = f"InfraScope #{incident} · {severity} · {name} · {event}"
        db.execute("""INSERT INTO outbox(incident,event,channel,message,due)
            VALUES (?,?,?,?,?) ON CONFLICT(incident,event,channel) DO NOTHING""",
            (incident,event,channel,message,at))


def deliver_one(ledger, policy, now=None):
    """단일 발송 워커만 호출한다. 네트워크 대기 동안 DB 잠금을 잡지 않는다."""
    now = time.time() if now is None else now
    with ledger.connection() as db:
        # 장애 통지가 재시도 대기 중이면 같은 채널의 복구 통지가 앞지르지 않게 한다.
        row = db.execute("""SELECT * FROM outbox o WHERE state='queued' AND due<=?
            AND NOT EXISTS (SELECT 1 FROM outbox x WHERE x.incident=o.incident AND x.channel=o.channel
                            AND x.id<o.id AND x.state='queued') ORDER BY id LIMIT 1""",(now,)).fetchone()
    if not row:
        return False
    attempts = row["attempts"] + 1
    try:
        if row["channel"] not in policy.channels:
            state = "cancelled"
        else:
            send(policy, row["channel"], row["message"])
            state = "sent"
    except Exception:
        # 최종 실패를 운영 화면에 노출하되 비밀값이 섞일 수 있는 라이브러리 예외는 기록하지 않는다.
        state = "failed" if attempts>=5 else "queued"
    with ledger.connection() as db:
        db.execute("UPDATE outbox SET state=?,attempts=?,due=? WHERE id=?",
                   (state,attempts,now+min(900,15*2**(attempts-1)),row["id"]))
    return True
