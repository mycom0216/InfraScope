"""통계 감지, 로그 분류, 사례 검색, 매뉴얼 검색을 운영 화면용으로 조합한다.

사용 예시는 docs/intelligence.md를 참조한다. 입력은 한 호스트의 시간순 관측,
수집기가 정리한 로그 분류, 접근 권한을 확인한 경보 목록, 선택한 검색어다.
이 모듈은 DB, 외부 서버 또는 운영 계정에 접근하지 않는다.
"""
from __future__ import annotations

import time

from .ai_retrieval import answer, classify, similar
from .ai_series import METRICS, anomaly, compare, forecast, recent

# compare를 같은 모듈에서 가져오게 하여 API 계층이 통계 구현에 결합되지 않도록 한다.
__all__ = ["analyze", "compare"]


def analyze(series: list[dict], logs: list[str], incidents: list[dict], query: str = "",
            *, now: float | None = None) -> dict:
    """서로 다른 출처의 근거를 분리해 반환한다. 검색 질의가 저장된 판정을 변경하지 않는다.

    now는 저장된 실습 관측을 특정 시각에 재현하기 위한 내부 인수다. 운영 요청에는
    서버의 현재 시각을 사용하고 조회자가 측정 만료를 임의로 해제할 수 없게 한다.
    """
    points, cadence = recent(series, time.time() if now is None else now)
    anomalies = [anomaly(points, key) for key in METRICS]
    disk = forecast(points)
    candidates = classify(logs)
    # 자동 추천 시에는 미리 정의한 분류와 지표 이름만 검색어로 사용한다.
    # 매뉴얼에는 안정적인 절 식별자, 과거 경보에는 실제 검색어를 전달한다.
    sections = [item["source"] for item in candidates]
    words = [item["key"].replace("_", " ") for item in candidates]
    for item in anomalies:
        if item["state"] == "warn":
            sections.append(item["metric"].upper())
            words.extend([item["metric"], METRICS[item["metric"]][0]])
    if disk["state"] == "warn":
        sections.append("DISK")
        words.extend(["디스크", "disk"])
    return dict(anomalies=anomalies, forecast=disk, log_candidates=candidates,
                similar=similar(incidents, query, words), manual=answer(query, sections),
                samples=len(points), cadence=cadence)
