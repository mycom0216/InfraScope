"""재현 가능한 교육용 예시와 로컬 WmsCore에서 수집한 측정 결과의 출처를 구분한다."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .engine import replay
from .schema import Sample, Stock, read_capture

# PyInstaller에서도 __file__은 묶음 안의 app/ 경로를 가리킨다.
ROOT = Path(__file__).resolve().parents[1]
MATCH = Stock(inbound=10, shipped=3, balance=7)
MISMATCH = Stock(inbound=10, shipped=3, balance=8)


def demo_samples() -> list[tuple[str, str, str, list[Sample]]]:
    """각 목록은 서로 독립된 연습이다. 간격과 재고 수량은 가상의 교육용 값이다."""
    def obs(i, forecast=200, ai="ok", stock=None, *, health=200, **flags):
        return Sample(t=i*5000, health=health, forecast=forecast, ai=ai, stock=stock, **flags)

    return [
        ("forecast", "발주 추천 연결 장애", "발주 추천과 입출고의 영향 범위를 비교합니다.", [
            obs(0, stock=MATCH), obs(1, 503, "unknown"), obs(2, 503, "refused", MATCH),
            obs(3), obs(4, 503, "timeout", MATCH), obs(5), obs(6), obs(7, stock=MATCH),
        ]),
        ("input", "인증과 품목 입력", "인증 거절과 입력 오류를 서비스 중단과 구분합니다.", [
            obs(0), obs(1, 401), obs(2), obs(3, 422, control=200), obs(4),
        ]),
        ("gap", "수집 공백과 계획 점검", "기존 장애가 열린 동안 수집이 중단되거나 점검이 시작됩니다.", [
            obs(0), obs(1, 503, "refused"), obs(2), obs(3, stale=True),
            obs(4, maintenance=True), obs(5), obs(6), obs(7),
        ]),
        ("database", "데이터베이스 연결 실패", "기본 점검만 실패하다가 별도 DB 검사 결과가 들어옵니다.", [
            obs(0), obs(1, 500, health=503), obs(2, 500, health=503, db_failed=True),
            obs(3), obs(4), obs(5),
        ]),
        ("inventory", "입출고 수량 불일치", "응답이 성공해도 실제 재고가 맞지 않을 수 있습니다.", [
            obs(0, stock=MATCH), obs(1, stock=MISMATCH), obs(2), obs(3, stock=MATCH),
            obs(4, stock=MATCH), obs(5, stock=MATCH),
        ]),
    ]


def build_run(slug, title, summary, samples, *, source="demo", captured_at=None, commit=None):
    """판정과 근거가 달라지면 새 ID를 만든다. 이전 시나리오의 메모가 섞이는 것을 방지한다."""
    frames = replay(samples)
    focus = next((i for i, f in enumerate(frames) if f["state"] == "fail" and f["nodes"]["stock"]["state"] == "ok"),
                 next((i for i, f in enumerate(frames) if f["state"] != "ok"), 0))
    # 예시별로 비교에 가장 좋은 시점을 첫 화면에서 보여 준다.
    focus = {"gap": 3, "database": 2, "input": 3}.get(slug, focus)
    run = dict(title=title, summary=summary, captured_at=captured_at, commit=commit,
               source=source, frames=frames, count=len(frames), focus=focus)
    digest = hashlib.sha256(json.dumps(run, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return dict(id=f"{slug}-{digest[:12]}", digest=digest, **run)


def catalog(extra: Path | None = None) -> dict[str, dict]:
    """명시한 파일과 배포본의 예시만 사용한다. 작업 폴더에서 임의 파일을 탐색하지 않는다."""
    result = {}
    bundled = ROOT / "data" / "wms-capture.json"
    # 입력 경로가 내장 파일과 같더라도 '추가 기록'의 메모는 별도 공간에 둔다.
    for path, imported in ((extra, True), (bundled if bundled.is_file() else None, False)):
        if path is None:
            continue
        cap = read_capture(path)
        name = "WmsCore 업무 실습" if cap.mode == "wms-live" else "WmsCore · 모의 예측"
        if imported:
            name = "추가 기록 · " + name
        run = build_run("wms", name, "저장된 실습 결과를 시간순으로 재생합니다. 실시간 관제가 아닙니다.",
                        cap.frames, source=cap.mode, captured_at=cap.captured_at, commit=cap.commit)
        run["imported"] = imported
        result[run["id"]] = run
    for definition in demo_samples():
        run = build_run(*definition)
        result[run["id"]] = run
    return result


def listing(runs: dict[str, dict]) -> list[dict]:
    """목록 응답에는 재생에 필요한 개별 근거와 메모를 싣지 않는다."""
    return [{key: r[key] for key in ("id","title","summary","source","count","captured_at")} for r in runs.values()]
