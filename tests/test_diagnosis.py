"""모델 가중치, 입력 의미, 근거 공개 범위와 보류 동작을 함께 검증한다."""
import json

import pytest

from app import diagnosis as ai
from app.engine import replay
from app.scenarios import ROOT, demo_samples
from app.schema import read_capture
from tools import train_diagnosis as training


def keys(facts):
    """화면 문구와 무관하게 원인 후보의 순서와 존재 여부를 검사한다."""
    return [row["key"] for row in ai.predict(facts)["candidates"]]


def test_reproduction_and_disjoint_splits():
    """배포 모델과 같은 계수를 다시 학습하고 독립된 관측 조합에서 채점한다."""
    train, held = training.load_cases()
    assert not {c.group for c in train} & {c.group for c in held}
    assert not {c.facts for c in train} & {c.facts for c in held}
    model = training.fit(train)
    assert model == json.loads(ai.MODEL_PATH.read_text("utf-8"))
    report = training.evaluate(held, model)
    assert json.loads(json.dumps(report)) == json.loads(training.REPORT.read_text("utf-8"))
    assert report["correct_abstentions"] == report["expected_abstentions"]
    assert len(held) == report["rows"] and report["gate_only_exact"] <= len(held)


def test_no_duplicate_split_leak(tmp_path):
    """평가 그룹의 사례를 학습에 넣거나 한 사례의 신호 순서만 바꾼 중복을 차단한다."""
    path = tmp_path / "cases.csv"
    first = "split,scenario,facts,labels\ntrain,lab,forecast_503 ai_refused,prediction\n"
    for other in ("holdout,lab,http_401,access", "holdout,other,ai_refused forecast_503,prediction"):
        path.write_text(first + other, encoding="utf-8")
        with pytest.raises(ValueError):
            training.load_cases(path)


def test_rank_changes_with_context():
    """같은 직접 신호라도 업무 결과가 추가되면 학습된 순위가 달라진다."""
    single = keys(["ai_refused"])
    both = keys(["ai_refused","forecast_503","health_ok","stock_ok"])
    assert single == ["connection","prediction"]
    assert both == ["prediction","connection"]
    # 직접 증거만으로 원인 후보를 내보내지 않는다. 모델 계수가 부족하면 보류한다.
    neutral = {key:dict.fromkeys([*ai.FACTS,"bias"],0.0) for key in ai.HYPOTHESES}
    assert ai._rank(["ai_refused"], {"weights": neutral})["status"] == "abstain"


def test_wms_raw_and_legacy_frames_match():
    """실측·연습 표본의 원본 분류가 이전 재생 화면의 제한된 정보와 일치하는지 확인한다."""
    live = read_capture(ROOT / "data/wms-capture.json").frames
    for samples in [live] + [d[-1] for d in demo_samples()]:
        for sample, frame in zip(samples,replay(samples),strict=True):
            left, right = ai.facts_from_sample(sample), ai.facts_from_frame(frame)
            assert set(left) == set(right)
            assert ai.predict(left) == ai.predict(right)
    assert [keys(ai.facts_from_sample(x)) for x in live] == [
        [], ["access"], ["input"], ["prediction","connection"], [], [], [],
    ]


def test_user_text_or_phase_cannot_create_evidence():
    """시나리오 이름·사후 메모·확인되지 않은 입력 값은 증거가 아니다."""
    sample = read_capture(ROOT / "data/wms-capture.json").frames[0]
    forged = sample.model_copy(update={"phase":"down"})
    assert ai.facts_from_sample(forged) == ai.facts_from_sample(sample)
    result = ai.predict(["ai_refused","UNKNOWN_USER_ADDRESS","ai_refused",{}])
    assert result == ai.predict(["ai_refused"])
    assert "UNKNOWN_USER_ADDRESS" not in str(result)
    assert ai.facts_from_frame({"label":"연결 거부", "evidence":[{"name":"개인 메모","note":"ai_refused"}]}) == []


def test_positive_scores_cannot_override_evidence():
    """모든 점수를 높여도 관측하지 않은 증상의 후보나 근거 ID가 추가되면 안 된다."""
    high = {key:dict.fromkeys([*ai.FACTS,"bias"],4.0) for key in ai.HYPOTHESES}
    result = ai._rank(["http_401"], {"weights":high})
    assert [c["key"] for c in result["candidates"]] == ["access"]
    for facts in (["health_ok"], ["pod_pending","pod_restarts"], ["forecast_503"]):
        assert ai._rank(facts, {"weights":high})["status"] == "abstain"


def test_evidence_links_in_every_case():
    """전체 사례에서 양수 점수, 내림차순, 근거 참조와 직접 신호를 함께 검사한다."""
    for split in training.load_cases():
        for case in split:
            out = ai.predict(case.facts)
            lookup = {v["id"]:v["fact"] for v in out["evidence"]}
            scores = [r["score"] for r in out["candidates"]]
            assert scores == sorted(scores,reverse=True) and len(scores) <= 3
            for c in out["candidates"]:
                assert c["next"] and 0 < c["score"] <= 100 and c["evidence_ids"]
                assert {lookup[i] for i in c["evidence_ids"]} <= set(ai.HYPOTHESES[c["key"]][0].split())


def test_ambiguity_and_contradiction():
    """503 단독, 정상 근거만 있는 경우, 점검 공백, 한 대상의 상충 응답은 모두 보류한다."""
    for facts in ([], ["http_503"], ["forecast_503"], ["forecast_ok","stock_ok"],
                  ["ai_ok","ai_refused"], ["tcp_ok","refused"], ["health_ok","db_failed"],
                  ["maintenance","tls_failed"], ["stock_mismatch","stale"], ["http_401","timeout"]):
        result = ai.predict(facts)
        assert result["status"] == "abstain" and not result["candidates"] and result["reason"]


def test_network_facts():
    """주소와 요청 내용을 직접 받아들이지 않는지, 상태 코드별 점검 순서가 맞는지 확인한다."""
    for code, expected in [(401,"access"),(403,"access"),(404,"route"),(422,"input"),(429,"quota"),(502,"gateway")]:
        record = dict(kind="http", state="warn", error="http_error", code=code, url="sensitive")
        facts = ai.facts_from_probe(record)
        assert facts == [f"http_{code}"] and keys(facts)==[expected]
        assert keys(ai.facts_from_probe(dict(record, stale=True))) == []
    for error, expected in [("timeout","latency"),("refused","connection"),("dns_failed","dns"),("tls_failed","tls")]:
        assert keys(ai.facts_from_probe(dict(kind="http",state="fail",error=error))) == [expected]
    assert keys(ai.facts_from_probe(dict(kind="tcp",state="warn",slow=True))) == ["latency"]
    assert ai.facts_from_probe(dict(kind="http",code=204,state="warn",error="http_error")) == []


def test_kubernetes_preserves_scope():
    """미준비만으로 원인을 단정하지 않고 이전 재시작 이력도 현재 장애로 확대하지 않는다."""
    pod = dict(status="Pending",state="warn",ready=0,total=1,restarts=2)
    assert not keys(ai.facts_from_pod(pod))
    for reason, label in [("CrashLoopBackOff","startup"),("ErrImagePull","image"),("ImagePullBackOff","image"),
                          ("OOMKilled","memory"),("Unschedulable","scheduling"),("CreateContainerConfigError","startup")]:
        mixed = dict(pod, reasons=[reason, "Other"])
        assert keys(ai.facts_from_pod(mixed)) == [label]
        assert ai.facts_from_pod(dict(mixed,state="ok")) == []
        assert ai.facts_from_pod(dict(mixed,status="Terminating")) == []
    assert keys(ai.facts_from_deployment(dict(state="fail",desired=2,ready=1,available=1))) == ["replicas"]
    assert not keys(ai.facts_from_deployment(dict(state="warn",desired=0,ready=0,available=0)))
    assert keys(ai.facts_from_kube_error({"error":"forbidden"})) == ["access"]
    assert keys(ai.facts_from_kube_error({"error":"timeout"})) == ["latency"]
    assert not keys(ai.facts_from_kube_error({"error":"missing_kubectl"}))


def test_unreadable_model_abstains(monkeypatch,tmp_path):
    """모델을 읽을 수 없는 경우 규칙을 모델 결과처럼 출력하지 않는다."""
    with monkeypatch.context() as patch:
        ai._load.cache_clear()
        path=tmp_path/"test.json"
        patch.setattr(ai,"MODEL_PATH",path)
        for raw in (None,"{}","[]","not json"):
            if raw is not None:
                path.write_text(raw,encoding="utf-8")
            result = ai.predict(["ai_refused"])
            assert result["status"] == "abstain" and "모델 파일" in result["reason"]
    ai._load.cache_clear()
    assert keys(["ai_refused"])
