"""격리한 임시 SQLite 관제기와 로컬 HTTP 사용자를 같은 프로세스에서 실행한다.

요청 대상 URL과 DB 경로를 인수로 받지 않는다. 학습용 실행에서 회사 시스템이나
기존 기록에 접속하지 않도록 이 도구가 직접 바인딩한 루프백 주소만 사용한다.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import math
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time

import uvicorn

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.auth import Credentials, NewUser
from app.live import SelfTarget
from app.main import create_app

HOST = "127.0.0.1"
# 사용자별로 요청을 한 번에 하나씩 보낸다. 튕겨 나온 요청을 즉시 재시도하지 않는다.
PATHS = ("/api/live", "/api/catalog", "/api/session", "/api/kubernetes")


def viewers(accounts, count):
    """각 사용자의 권한과 세션을 분리하고 무작위 비밀번호를 메모리에만 유지한다."""
    owner = Credentials(username="trial", password=secrets.token_urlsafe(24))
    accounts.add(owner, code=accounts.setup_code)
    actor = accounts.current(accounts.login(owner, HOST))
    users = []
    for i in range(count):
        user = NewUser(username=f"reader{i}", role="viewer", password=secrets.token_urlsafe(24))
        accounts.add(user, actor=actor)
        users.append({"username": user.username, "password": user.password})
    return users


def authenticate(client, credentials):
    """인증은 측정 GET과 분리한다. 8시간 세션이 만료되기 전에 동일 계정으로 갱신한다."""
    client.request("POST", "/api/login", body=json.dumps(credentials),
                   headers={"Content-Type": "application/json"})
    with client.getresponse() as response:
        data = json.loads(response.read())
        if response.status != 200 or not data["authenticated"]:
            raise RuntimeError("실습 계정 로그인 실패")
        return {"Cookie": response.getheader("Set-Cookie").split(";",1)[0]}


def worker(port, index, credentials, barrier, window, interval, done):
    """긴 실행에서도 메모리가 계속 증가하지 않도록 0.1ms 단위의 지연 히스토그램을 쓴다."""
    histogram, errors = Counter(), Counter()
    client = http.client.HTTPConnection(HOST, port, timeout=5)
    try:
        headers = authenticate(client, credentials)
        renew = time.monotonic() + 7*3600
        # 모두 로그인하고 대기한 시점부터 같은 시간 창을 사용한다.
        barrier.wait(40)
        step = index
        while not done.is_set() and time.monotonic() < window["end"]:
            if time.monotonic() >= renew:
                headers = authenticate(client, credentials)
                renew = time.monotonic() + 7*3600
            start = time.monotonic()
            try:
                path = PATHS[step % len(PATHS)]
                client.request("GET", path, headers=headers)
                with client.getresponse() as response:
                    data = json.loads(response.read())
                    if response.status != 200:
                        errors[str(response.status)] += 1
                    elif (not isinstance(data, dict) or (path == "/api/session" and
                          (data.get("username") != credentials["username"] or data.get("role") != "viewer"))):
                        errors["payload"] += 1
            except (http.client.HTTPException, OSError, ValueError) as error:
                # 연결을 다시 만들되 실패한 요청도 분모와 지연 분포에 한 번 포함한다.
                errors[type(error).__name__] += 1
                client.close()
            histogram[math.ceil((time.monotonic()-start)*10_000)] += 1
            step += 1
            remaining = min(start+interval, window["end"]) - time.monotonic()
            if remaining > 0:
                done.wait(remaining)
    except BaseException:
        barrier.abort()
        done.set()
        raise
    finally:
        client.close()
    return histogram, errors


def run(path: Path, seconds: int, users: int, interval: float):
    """임의의 빈 포트를 선점하고 같은 소켓을 Uvicorn에 넘긴 뒤 정상 종료까지 기다린다."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((HOST, 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        target = SelfTarget(name="soak", kind="http", url=f"http://{HOST}:{port}/health")
        api = create_app(path, targets=[target], interval=2)
        credentials = viewers(api.state.accounts, users)
        config = uvicorn.Config(api, host=HOST, port=port, ws="none", http="h11", loop="asyncio",
                                proxy_headers=False, access_log=False, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
        thread.start()
        done = threading.Event()
        window = {}
        ledger = api.state.accounts.ledger

        def begin():
            """부팅 시 자체 점검과 로그인 요청을 측정 구간에서 제외한다."""
            with ledger.connection() as db:
                window["before"] = db.execute("SELECT COALESCE(max(id),0) FROM samples").fetchone()[0]
            window["start"] = time.monotonic()
            window["end"] = window["start"] + seconds

        try:
            deadline = time.monotonic()+30
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("로컬 서버 준비 실패")
                time.sleep(0.05)
            barrier = threading.Barrier(users, action=begin)
            with ThreadPoolExecutor(max_workers=users) as pool:
                jobs = [pool.submit(worker, port, i, account, barrier, window, interval, done)
                        for i, account in enumerate(credentials)]
                counts, failures = Counter(), Counter()
                try:
                    for job in jobs:
                        tally, errors = job.result()
                        counts.update(tally)
                        failures.update(errors)
                finally:
                    done.set()
            duration = time.monotonic() - window["start"]
            # 이 임시 DB의 기록자는 자체 점검 한 개다. 최근 360개로 정리되어도
            # 최신 행 번호는 증가하므로 측정 구간의 신규 저장 건수를 셀 수 있다.
            with ledger.connection() as db:
                after = db.execute("SELECT COALESCE(max(id),0) FROM samples").fetchone()[0]
                opened = db.execute("SELECT count(*) FROM incidents").fetchone()[0]
        finally:
            server.should_exit = True
            thread.join(20)
            if thread.is_alive():
                raise RuntimeError("서버 종료 제한 초과")

    total = sum(counts.values())
    if not total:
        raise RuntimeError("측정된 요청이 없습니다.")
    # 누적 개수가 95%를 처음 넘는 구간의 상한을 보고한다.
    cumulative = 0
    for bucket, count in sorted(counts.items()):
        cumulative += count
        if cumulative >= math.ceil(total * 0.95):
            break
    return dict(users=users, interval=interval, duration_s=round(duration, 3),
                requests=total, errors=sum(failures.values()), error_types=dict(failures),
                requests_per_s=round(total/duration, 3), p95_ms=bucket/10,
                observations=after-window["before"], incidents=opened)


def main():
    """기존 DB와 분리한 시험만 허용하고 동시 사용자·빈도·실행 시간에 상한을 둔다."""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--seconds", type=int, default=60)
    cli.add_argument("--users", type=int, default=4)
    cli.add_argument("--interval", type=float, default=0.5)
    args = cli.parse_args()
    if not (5 <= args.seconds <= 86400 and 1 <= args.users <= 8 and 0.25 <= args.interval <= 10):
        cli.error("5..86400초, 사용자 1..8명, 요청 간격 0.25..10초")
    with tempfile.TemporaryDirectory() as tmp:
        result = run(Path(tmp)/"trial.sqlite3", args.seconds, args.users, args.interval)
    print(json.dumps(result, sort_keys=True))
    return int(result["errors"] > 0 or result["observations"] < 1 or result["incidents"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
