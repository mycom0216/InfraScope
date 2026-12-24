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
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading

from playwright.sync_api import Browser, Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def launch(db: Path, *extra: str):
    """빈 포트는 실행기가 직접 점유한다. 기존 인스턴스와 사용자 DB에는 연결하지 않는다."""
    command = [sys.executable, "-X", "utf8", "launcher.py", "--no-browser",
               "--port", "0", "--db", str(db), *extra]
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, encoding="utf-8") as process:
        try:
            # Windows 파이프에서는 select 대신 데몬 스레드로 시작 메시지를 기다린다.
            # 첫 줄이 오지 않아도 테스트가 무한 대기하지 않도록 종료 시간을 둔다.
            ready = queue.Queue()
            threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True).start()
            match = re.fullmatch(r"InfraScope ready at (http://127\.0\.0\.1:\d+)", ready.get(timeout=30).strip())
            if not match:
                raise RuntimeError("실행기의 로컬 준비 주소를 확인하지 못했습니다.")
            yield match.group(1)
        finally:
            # 이 테스트에서 연 프로세스만 정리한 뒤 호출자가 임시 폴더를 닫는다.
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def open_dashboard(browser: Browser, url: str, errors: list[str]) -> Page:
    """독립된 브라우저 컨텍스트를 써서 다른 창과 입력 상태를 공유하지 않는다."""
    page = browser.new_page(viewport={"width": 1440, "height": 930})
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(url)
    expect(page.locator("#dashboard")).to_be_visible()
    return page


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
    with launch(db) as url:
        page = open_dashboard(browser, url, errors)
        second = open_dashboard(browser, url, errors)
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
    with launch(db, "--read-only") as url:
        restored = open_dashboard(browser, url, errors)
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
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel, headless=True)
        try:
            run(browser, Path(tmp) / "browser.sqlite3", args.screenshots)
        finally:
            browser.close()
    print("OK | timeline, responsive map, conflict, reports, read-only restart")


if __name__ == "__main__":
    main()
