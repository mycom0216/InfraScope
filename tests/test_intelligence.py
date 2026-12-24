"""외부 호스트 없이 고정 시각으로 인텔리전스 계산과 실제 JSON 검색을 재현한다."""
import json

import pytest

from app import ai_retrieval
from app.intelligence import analyze, compare
from tools.evaluate_intelligence import evaluate


def series(n=25):
    """30초마다 한 점씩 저장한다. 끝점의 값만 바꿔 과거 자료 누출을 검사한다."""
    return [dict(at=i*30, cpu=20, ram=40, disk=80+i/10) for i in range(n)]


def inspect(points, **kwargs):
    """실습의 마지막 시각을 명시해 PC의 시간대와 실제 실행 일시에 의존하지 않는다."""
    return analyze(points, [], [], now=points[-1]["at"], **kwargs)


def test_anomaly_window_is_past_only_and_robust():
    """이전 한 건의 극단값이 최신 급상승을 가리지 않아야 한다."""
    points = series()
    points[10]["cpu"] = 100
    points[-1].update(cpu=35, ram=47.9)
    cpu, ram = inspect(points)["anomalies"]
    assert (cpu["state"], cpu["baseline"], cpu["threshold"]) == ("warn", 20, 35)
    assert ram["state"] == "ok" and ram["threshold"] == 48
    assert inspect(series(12))["anomalies"][0]["state"] == "unknown"
    assert inspect(series(13))["anomalies"][0]["state"] == "ok"


def test_missing_gap_expiry_and_duplicates():
    """시각 중복·수집 중단 후 연속 입력만 새로운 기준에 포함된다."""
    points = series()
    points[-3]["ram"] = None
    rows = points + [points[-1].copy()]
    data = inspect(rows)
    assert data["samples"] == len(points)
    assert [a["state"] for a in data["anomalies"]] == ["ok", "unknown"]
    assert analyze(points, [], [], now=points[-1]["at"]+91)["samples"] == 0
    late = inspect(points + [dict(points[-1], at=2000)])
    assert late["anomalies"][0]["threshold"] is None
    assert late["forecast"]["at"] is None


def test_high_absolute_usage_even_after_plateau():
    """지속되는 고부하는 중앙값에 흡수되더라도 고사용 경고가 유지된다."""
    values = [dict(point, ram=97) for point in series()]
    ram = inspect(values)["anomalies"][1]
    assert (ram["state"], ram["threshold"]) == ("warn", 95)


def test_disk_eta_bytes_reservation_and_rounded_percent():
    """총량 중 실제 사용자에게 허용된 용량을 사용하며 과거 퍼센트 입력도 읽는다."""
    percent = inspect(series())["forecast"]
    # t=0에 80%, 30초마다 +0.1%p면 100% 예상 시각은 t=6000이다.
    assert percent["at"] == pytest.approx(6000)
    values = [dict(r, disk_total=11000, disk_used=8000+10*i, disk_free=2000-10*i)
              for i, r in enumerate(series())]
    assert inspect(values)["forecast"]["at"] == pytest.approx(6000)
    values[-1]["disk_total"] = 15000
    assert inspect(values)["forecast"]["at"] is None


def test_disk_estimation_guards():
    """일시 증가, 최근 공간 정리, 미래 관측, 짧은 구간에서 임의의 날짜를 만들지 않는다."""
    flat = [dict(point, disk=60) for point in series()]
    for rows in (flat, flat[:-1]+[dict(flat[-1], disk=95)], series(10),
                 series()[:-1]+[dict(series()[-1], disk=65)]):
        assert inspect(rows)["forecast"]["at"] is None
    assert inspect([dict(at=200, disk=100)])["forecast"]["days"] == 0
    assert analyze([dict(at=201, disk=100)], [], [], now=200)["forecast"]["days"] is None


def test_invalid_series_does_not_emit_nonfinite_json():
    """수집 오류를 NaN이나 Infinity로 내려보내 웹 응답 생성을 깨지 않는다."""
    points = series() + [dict(at=750, cpu=True, disk=float("inf"), ram=float("nan"))]
    result = inspect(points)
    assert all(a["state"] == "unknown" for a in result["anomalies"])
    assert result["forecast"]["days"] is None
    json.dumps(result, allow_nan=False)


def test_log_categories_and_no_raw_output():
    """응답은 고정된 사유와 줄 번호만 포함한다. 원문을 AI 근거나 검색어로 재사용하지 않는다."""
    logs = ["severity=3 HTTP 502", "PRIVATE-MARKER HTTP 502", "severity=3 HTTP 502", "other"]
    result = analyze([], logs, [])
    assert result["log_candidates"][0]["lines"] == [1, 3]
    assert result["log_candidates"][0]["count"] == 2
    assert "PRIVATE-MARKER" not in json.dumps(result)
    assert result["manual"]["citations"][0]["id"] == "GATE"


def test_all_log_hints_have_grounded_manual_sections():
    """수집기와 매뉴얼 카테고리의 연결이 빠지면 자동 검사를 실패시킨다."""
    for marker, (section, *_) in ai_retrieval.SIGNALS.items():
        data = analyze([], ["severity=2 " + marker], [])
        assert data["manual"]["citations"][0]["id"] == section
        assert "[" + section + "]" in data["manual"]["answer"]


@pytest.mark.parametrize("question,section", [
    ("인증서 만료", "TLS"), ("HTTP 503", "SERVER"), ("연결 거부", "PORT"),
    ("쿠버네티스 배포", "DEPLOY"), ("메모리가 부족합니다", "RAM"),
])
def test_manual_quotes_match_local_source(question, section):
    """질의가 제공되면 기존 신호보다 우선하며 결과에 출처와 실제 점검 문장이 붙는다."""
    answer = analyze([], ["severity=2 disk full"], [], question)["manual"]
    article = next(row for row in ai_retrieval._library(ai_retrieval.MANUAL) if row["id"] == section)
    assert answer["citations"][0]["source"].endswith("#" + section)
    assert article["check"] in answer["answer"] and article["verify"] in answer["answer"]


def test_abstain_no_match_missing_or_broken_corpus(tmp_path, monkeypatch):
    """맞는 근거나 파일이 없을 때 다른 시계열 계산은 계속한다."""
    manual = analyze([], ["tls failed"], [], "음식 레시피")["manual"]
    assert manual["status"] == "abstain" and not manual["citations"]
    missing = tmp_path/"missing.json"
    monkeypatch.setattr(ai_retrieval, "MANUAL", missing)
    for _ in range(2):
        result = inspect(series(), query="상태 HTTP 502")
        assert result["manual"]["status"] == "abstain"
        assert result["forecast"]["at"] == pytest.approx(6000)
        missing.write_text('{"articles":[{}]}', encoding="utf-8")


def test_similar_incident_scope_and_order():
    """최근 사건과 이전 이력 간 유사도를 계산할 때 자기 자신을 결과에 넣지 않는다."""
    rows = [dict(id=i, opened=i*60, closed=None, name="서비스", summary=summary, private="PRIVATE-MARKER")
            for i, summary in enumerate(["HTTP 403", "HTTP 502", "HTTP 502"], 1)]
    result = analyze([], [], rows)
    assert [r["id"] for r in result["similar"]] == [2]
    assert "PRIVATE-MARKER" not in json.dumps(result)
    assert [r["id"] for r in analyze([], [], rows, "HTTP 502")["similar"]] == [3, 2]
    assert not analyze([], [], rows, "모르는항목")["similar"]


def test_comparison_empty_labels_and_synthetic_data():
    """분모가 없으면 결측으로 표시하고, 합성 비교선의 오탐·미탐을 별도로 검증한다."""
    missing = compare([dict(metric="cpu", value=70, threshold=None, actual=True),
                       dict(metric="ram", value=70, threshold=80, actual="false")])
    assert missing["evaluated"] == 0 and missing["skipped"] == 2
    assert all(row["accuracy"] is None and row["fpr"] is None for row in missing["models"])
    measured = evaluate()
    assert measured["evaluated"] == 12
    mad, fixed = measured["models"]
    assert (mad["tp"], mad["fp"], mad["tn"], mad["fn"]) == (4, 2, 4, 2)
    assert (fixed["tp"], fixed["fp"], fixed["tn"], fixed["fn"]) == (2, 2, 4, 4)
    assert mad["precision"] == pytest.approx(2/3)
    assert fixed["fpr"] == pytest.approx(1/3)
