"""선택 검증. 기본 실행에는 필요 없다. 저장소 루트에서 다음 순서로 실행한다.

python -m pip install playwright
python -m playwright install chromium
python tools/browser_check.py

설치된 Chrome을 이용하려면 두 번째 명령 대신 마지막 명령에 --channel chrome을
붙인다. --screenshots tmp/browser를 함께 주면 사용자 메모가 없는 첫 화면만 남긴다.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
import queue
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import subprocess
import sys
import tempfile
import threading

from playwright.sync_api import Browser, Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
# 매번 다른 인증 정보를 쓰며 테스트 DB와 함께 폐기한다.
PASSWORD = secrets.token_urlsafe(24)
BINARY = None


@contextmanager
def fixture(db, warmup=0):
    """외부 서비스에 의존하지 않고 이 테스트가 연 루프백에만 3가지 관측을 만든다."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            """발주 경로만 지정한 정상 횟수 이후 503을 보내고 비교용 경로는 계속 200을 유지한다."""
            # 문서 캡처에서는 정상 응답과 장애 응답의 전환을 실제 요청으로 보여 준다.
            if self.path=="/bad":
                service.bad_count += 1
            self.send_response(503 if self.path=="/bad" and service.bad_count>warmup else 200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as service:
        service.bad_count = 0
        thread = threading.Thread(target=service.serve_forever,daemon=True)
        thread.start()
        port=service.server_port
        url=f"http://127.0.0.1:{port}"
        path=db.with_name("targets.json")
        path.write_text(json.dumps([
            dict(name="주문 API 실습",kind="http",url=url+"/ok"),
            dict(name="발주 API 실습",kind="http",url=url+"/bad"),
            dict(name="로컬 TCP 실습",kind="tcp",host="127.0.0.1",port=port),
        ]),encoding="utf-8")
        try:
            yield path
        finally:
            service.shutdown()
            thread.join(3)



@contextmanager
def launch(db: Path, *extra: str):
    """빈 포트는 실행기가 직접 점유한다. 기존 인스턴스와 사용자 DB에는 연결하지 않는다."""
    command = [BINARY] if BINARY else [sys.executable, "-X", "utf8", "launcher.py"]
    command.extend(["--no-browser", "--port", "0", "--db", str(db), *extra])
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, encoding="utf-8") as process:
        try:
            # Windows 파이프에서는 select 대신 데몬 스레드로 시작 메시지를 기다린다.
            # 첫 줄이 오지 않아도 테스트가 무한 대기하지 않도록 종료 시간을 둔다.
            ready = queue.Queue()
            def read():
                """준비 문구를 큐로 넘기고 메인 검증 루프에는 별도 대기 제한을 둔다."""
                for line in process.stdout:
                    ready.put(line.strip())
            threading.Thread(target=read,daemon=True).start()
            line=ready.get(timeout=40)
            code=None
            if line.startswith("InfraScope setup code"):
                code=line.split(": ",1)[1]
                line=ready.get(timeout=30)
            match = re.fullmatch(r"InfraScope ready at (http://127\.0\.0\.1:\d+)", line)
            if not match:
                raise RuntimeError("실행기의 로컬 준비 주소를 확인하지 못했습니다.")
            yield match.group(1), code
        finally:
            # 이 테스트에서 연 프로세스만 정리한 뒤 호출자가 임시 폴더를 닫는다.
            if process.poll() is None:
                # Windows에서는 가상환경 실행기와 단일 EXE 모두 자식 프로세스를 띄울 수 있다.
                # 이 테스트가 만든 PID의 트리까지 종료해야 임시 DB에 쥔 잠금도 풀린다.
                if sys.platform == "win32":
                    subprocess.run(["taskkill","/PID",str(process.pid),"/T","/F"],check=True)
                else:
                    process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def open_dashboard(browser, url, errors, code=None, username="monitor", password=PASSWORD):
    """화면에서 첫 관리자를 만들고 로그인한다. 다른 세션과 쿠키를 공유하지 않는다."""
    page = browser.new_page(viewport={"width":1440,"height":930})
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.goto(url)
    expect(page.locator("#submit")).to_be_enabled()
    if code:
        page.locator("#code").fill(code)
    page.locator("#username").fill(username)
    page.locator("#password").fill(password)
    page.locator("#submit").click()
    expect(page.locator("#metrics .metric")).to_have_count(4)
    return page


def check_live(page, screenshots):
    """실제 반복 수집과 경보 접수, 모바일 배치, 권한별 화면을 확인한다."""
    expect(page.locator("#targets button")).to_have_count(3)
    expect(page.locator("#alarms button")).to_be_visible(timeout=12000)
    page.locator("#targets button").nth(1).click()
    expect(page.locator("#measured")).to_contain_text("HTTP 503")
    if screenshots:
        page.wait_for_function("() => document.querySelectorAll('#latency rect').length >= 10",timeout=30000)
    for width,name in [(320,None),(390,"live-mobile"),(1440,"live")]:
        page.set_viewport_size({"width":width,"height":930})
        assert page.evaluate("document.body.scrollWidth <= window.innerWidth"),width
        if screenshots and name:
            (screenshots/(name+".png")).write_bytes(page.screenshot(full_page=True))
    page.locator("#alarms button").click()
    expect(page.locator("#alarms")).to_contain_text("monitor 접수")
    check_ops(page,screenshots)
    page.locator('nav a[href="#kube"]').click()
    expect(page.locator("#workloads")).to_contain_text("연결 꺼짐")
    page.locator("#admin-nav").click()
    expect(page.locator("#members")).to_contain_text("monitor")


def check_ops(page, screenshots):
    """실측 경보를 사용해 처리 이력, 지도, AI, 보고서와 예약·취소를 실제 UI에서 확인한다."""
    page.locator("#ops-nav").click()
    expect(page.locator("#history")).to_contain_text("경보 접수")
    if screenshots:
        (screenshots/"ops.png").write_bytes(page.screenshot(full_page=True))
    page.locator("#edit [name=severity]").select_option("Minor")
    page.locator("#edit [name=detail]").fill("발주 응답 코드 재확인")
    page.locator("#edit button").click()
    expect(page.locator("#history")).to_contain_text("발주 응답 코드 재확인")
    page.locator('a[href="#network"]').click()
    expect(page.locator(".edge")).to_have_count(2)
    expect(page.locator("#nodes .node")).to_have_count(3)
    # 데스크톱 지도에서 패널이 한 열 너비로 수축하면 화면 오른쪽이 비어 버린다.
    # 단순 개수 검사와 별도로 카드와 연결도가 부모 너비를 실제로 쓰는지 확인한다.
    expect(page.locator("#network")).to_be_visible()
    assert page.locator("#network").evaluate(
        "map => [...map.children].every(box => box.clientWidth >= map.clientWidth * 0.95)"
    )
    if screenshots:
        (screenshots/"network.png").write_bytes(page.screenshot(full_page=True))
    page.locator('a[href="#analysis"]').click()
    page.locator("#query").fill("HTTP 502")
    page.locator("#ask button").click()
    expect(page.locator("#manual")).to_contain_text("manual.json")
    if screenshots:
        (screenshots/"analysis.png").write_bytes(page.screenshot(full_page=True))
    page.locator('a[href="#reports"]').click()
    expect(page.locator("#report")).to_contain_text("발주 API 실습")
    page.locator("#period").select_option("period=weekly")
    expect(page.locator("#report")).to_contain_text("주간")
    # Unix 초 변환은 브라우저의 현지 시각과 일치시킨다. 장비 자체 시각은 바꾸지 않는다.
    page.locator('a[href="#windows"]').click()
    now = datetime.now()
    for name,minutes in [("starts",5),("ends",60)]:
        page.locator(f"#schedule [name={name}]").fill((now+timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M"))
    page.locator("#schedule [name=detail]").fill("테스트 계획 점검")
    page.locator("#schedule button").click()
    expect(page.locator("#plans")).to_contain_text("테스트 계획 점검")
    # 점검 취소 확인을 한 번만 승인한다. 테스트에서 직접 생성한 예약만 있다.
    page.once("dialog",lambda dialog:dialog.accept())
    page.locator("#plans button").click()
    expect(page.locator("#plans")).to_contain_text("점검이 없습니다")
    page.set_viewport_size({"width":320,"height":900})
    for tab in ("tickets","network","analysis","windows","reports"):
        page.locator(f'a[href="#{tab}"]').click()
        expect(page.locator("#"+tab)).to_be_visible()
        assert page.evaluate("document.body.scrollWidth<=innerWidth"),tab
    page.set_viewport_size({"width":1440,"height":930})
    page.locator('a.brand').click()
    expect(page.locator("#targets button")).to_have_count(3)


def check_layout(page: Page, destination: Path | None):
    """작은 폭에서 연결선 재계산과 페이지 전체의 가로 넘침을 확인한다."""
    for width, name in [(1440, "dashboard"), (390, "mobile"), (320, "narrow")]:
        page.set_viewport_size({"width": width, "height": 930})
        # 레이아웃 변경을 ResizeObserver가 반영한 뒤 캡처한다.
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert page.evaluate("document.body.scrollWidth <= window.innerWidth"), width
        expect(page.locator("#paths .edge")).to_have_count(5)
        if destination and name != "narrow":
            # 기존 결과물과 섞이지 않게 새 대상에만 쓴다.
            with (destination / (name + ".png")).open("xb") as out:
                out.write(page.screenshot(full_page=True))
    page.set_viewport_size({"width": 1280, "height": 900})


def check_notes(page: Page, second: Page, marker: str):
    """서로 다른 창에서 저장 순서가 엇갈릴 때 후속 입력이 사라지지 않는지 확인한다."""
    # 현재 시점을 한 칸 전으로 옮겨도 입력 시작 시점이 메모의 대상이어야 한다.
    page.locator("#range").press("End")
    final_step = page.locator("#range").input_value()
    page.locator("#note-body").fill(marker)
    page.locator("#back").click()
    second.locator("#action").select_option("handover")
    second.locator("#note-body").fill("다음 근무자에게 전달")
    second.locator("#save").click()
    expect(second.locator("#history")).to_contain_text("다음 근무자에게 전달")

    # 두 번째 창이 먼저 저장했으므로 첫 창의 버전은 뒤처져 있다.
    with page.expect_response(lambda res: res.url.endswith("/notes")) as reply:
        page.locator("#save").click()
    assert reply.value.status == 409
    expect(page.locator(".save-result.error")).to_be_visible()
    expect(page.locator("#note-body")).to_have_value(marker)
    page.locator("#save").click()
    expect(page.locator("#history li")).to_have_count(2)
    expect(page.locator("#history")).to_contain_text(marker)
    expect(page.locator("#history em")).to_have_count(0)
    page.locator("#history .jump").first.click()
    expect(page.locator("#range")).to_have_value(final_step)


def report(page: Page, audience: str, heading: str) -> str:
    """두 보고서 링크가 동일한 재생 위치를 가리키는지 실제 새 창에서 확인한다."""
    current = page.locator("#range").input_value()
    with page.expect_popup() as opened:
        page.locator("#" + audience).click()
    popup = opened.value
    try:
        expect(popup.locator("h1")).to_contain_text(heading)
        assert popup.url.endswith(f"/{audience}?frame={current}")
        expect(popup.locator("#print")).to_be_visible()
        expect(popup.locator("em")).to_have_count(0)
        return popup.locator("body").inner_text()
    finally:
        popup.close()


def run(browser: Browser, db: Path, screenshots: Path | None):
    """재생, 메모 충돌, 보고서 공개 범위와 재시작 뒤 기록 보존을 한 흐름에서 검증한다."""
    errors = []
    marker = "<em>내부 점검용 메모</em>"
    cfg=db.with_name("policy.json")
    cfg.write_text(json.dumps(dict(edges=[["주문 API 실습","발주 API 실습"],["주문 API 실습","로컬 TCP 실습"]])),encoding="utf-8")
    with fixture(db, 3 if screenshots else 0) as path, launch(db,"--targets",str(path),"--interval","2","--operations",str(cfg)) as (url,code):
        page = open_dashboard(browser,url,errors,code)
        check_live(page,screenshots)
        # 생성된 조회자에게는 화면과 직접 API 호출 모두에서 내부 보고서가 차단돼야 한다.
        other = secrets.token_urlsafe(20)
        page.locator('#register [name="username"]').fill('viewer')
        page.locator('#register [name="password"]').fill(other)
        page.locator('#register button').click()
        expect(page.locator('#members')).to_contain_text("viewer")
        viewer = open_dashboard(browser,url,errors,username="viewer",password=other)
        viewer.goto(url+"/replay")
        expect(viewer.locator("#dashboard")).to_be_visible()
        expect(viewer.locator("#technical")).to_be_hidden()
        expect(viewer.locator("#notes")).to_be_hidden()
        assert viewer.request.get(url+"/api/admin/users").status==403
        assert viewer.request.get(url+"/api/ops").status==403
        # 조회 전용 계정을 정지한 뒤 이미 열려 있던 별도 세션까지 폐기됐는지 검증한다.
        # 확인 대화상자는 이 테스트가 생성한 viewer를 변경할 때 한 번만 수락한다.
        page.once("dialog", lambda dialog: dialog.accept())
        viewer_row = page.locator("#members .account-row").filter(has_text="viewer")
        viewer_row.get_by_role("button", name="사용 정지").click()
        expect(viewer_row).to_contain_text("정지됨")
        assert viewer.request.get(url+"/api/live").status==401
        viewer.close()
        second = open_dashboard(browser,url,errors)
        page.goto(url+"/replay")
        second.goto(url+"/replay")
        expect(page.locator("#replay-ai .ai-row").first).to_be_visible()
        expect(second.locator("#dashboard")).to_be_visible()
        check_layout(page, screenshots)
        page.locator('[data-node="forecast"]').click()
        expect(page.locator("#selection")).to_contain_text("발주 추천")
        page.locator(".tick").first.click()
        page.locator("#play").click()
        expect(page.locator("#range")).not_to_have_value("0", timeout=8000)
        page.locator("#play").click()
        check_notes(page, second, marker)
        assert marker not in report(page, "customer", "고객용")
        assert marker in report(page, "technical", "기술")
        page.locator("#back").click()
        assert marker not in report(page, "technical", "기술")
        # 가상 기록 선택 후 해당 기록만 표시하며 기존 메모는 섞이지 않는다.
        page.locator("#run").select_option(index=1)
        expect(page.locator("#source")).to_have_text("가상 시나리오")
        expect(page.locator("#history")).not_to_contain_text(marker)
        page.close()
        second.close()
    with launch(db, "--read-only") as (url,_):
        restored = open_dashboard(browser, url, errors)
        restored.goto(url+"/replay")
        expect(restored.locator("#dashboard")).to_be_visible()
        expect(restored.locator("#note-form")).to_be_hidden()
        expect(restored.locator("#history")).to_contain_text(marker)
        restored.close()
    assert not errors, errors


def main():
    """일반 모드로 실행한다. Python -O는 검증용 assert를 생략하므로 허용하지 않는다."""
    if not __debug__:
        raise RuntimeError("최적화 옵션 없이 실행하세요.")
    parser = argparse.ArgumentParser(description="InfraScope 브라우저 검사")
    parser.add_argument("--channel", choices=["chrome", "msedge", "chromium"], help="기본값은 Playwright Chromium")
    parser.add_argument("--screenshots", type=Path, help="비어 있는 캡처 대상 폴더")
    parser.add_argument("--binary",type=Path,help="선택한 로컬 InfraScope 실행 파일도 같은 절차로 검사")
    args = parser.parse_args()
    global BINARY
    if args.binary:
        BINARY = str(args.binary.resolve(strict=True))
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel, headless=True)
        try:
            run(browser, Path(tmp) / "browser.sqlite3", args.screenshots)
        finally:
            browser.close()
    print("OK | ticket history, topology, manual, weekly, maintenance, login, monitor, ack, RBAC, AI, timeline, responsive map, conflict, reports, read-only restart")


if __name__ == "__main__":
    main()
