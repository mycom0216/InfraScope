"""같은 합성 관측과 가상 운영자 판정에서 두 자원 감지 정책을 비교한다.

python tools/evaluate_intelligence.py --check
실제 피드백을 읽거나 DB에 쓰지 않는다. 합성 예시의 수치를 현장 정확도로 해석하지 않는다.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.intelligence import analyze, compare


def evaluate() -> dict:
    """정상 부하, 승인된 배치, 갑작스러운 증가, 작은 이상을 동일하게 채점한다."""
    # label은 테스트 작성자가 정한 상황 정보다. 운영자가 고부하 작업을 정상으로
    # 판단하거나 작은 증가를 이상으로 판단할 수 있도록 오탐과 미탐 사례도 넣었다.
    trials = [
        ("cpu", 25, 27, False), ("cpu", 24, 83, True), ("cpu", 80, 92, False),
        ("cpu", 30, 70, False), ("cpu", 35, 42, True), ("cpu", 65, 98, True),
        ("ram", 60, 62, False), ("ram", 50, 79, True), ("ram", 88, 92, False),
        ("ram", 45, 55, False), ("ram", 55, 60, True), ("ram", 83, 98, True),
    ]
    labels = []
    for metric, baseline, current, actual in trials:
        # 항상 관측으로부터 경계값을 계산한다. 결과에 맞춰 임계값을 역으로 설정하지 않는다.
        points = [{"at": 30*i, metric: baseline + (i % 3) - 1} for i in range(30)]
        points.append({"at": 900, metric: current})
        analysis = analyze(points, [], [], now=900)
        row = next(item for item in analysis["anomalies"] if item["metric"] == metric)
        labels.append(dict(metric=metric, threshold=row["threshold"], value=current, actual=actual))
    return compare(labels)


if __name__ == "__main__":
    # Windows의 리디렉션된 출력이 지역 코드 페이지여도 JSON의 한글을 보존한다.
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="합성 시나리오의 혼동 행렬이 기준과 같은지 검사")
    options = parser.parse_args()
    result = evaluate()
    print(json.dumps({"source": "synthetic", **result}, indent=2, ensure_ascii=False))
    if options.check:
        # 정책이 달라졌을 때 문서의 수치를 함께 점검하도록 실패로 알린다.
        actual = [(m["tp"], m["fp"], m["tn"], m["fn"]) for m in result["models"]]
        if result["evaluated"] != 12 or result["skipped"] or actual != [(4, 2, 4, 2), (2, 2, 4, 4)]:
            raise SystemExit("합성 평가의 기준과 다릅니다. 정책 또는 입력 변경을 확인하세요.")
