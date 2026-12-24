"""합성 입력뿐 아니라 실제 WmsCore에서 가져온 공개 가능 표본에도 같은 규칙을 검사한다."""
from pathlib import Path
import json

import pytest

from app.schema import Sample, Stock, read_capture
from app.scenarios import ROOT, catalog, demo_samples
from app.engine import replay, metrics


def point(t=0, **override):
    """바꾸려는 항목만 명시할 수 있도록 기본 정상 표본을 제공한다."""
    fields = dict(t=t, health=200, forecast=200, ai="ok", stock=None)
    return Sample(**(fields | override))


def test_wms_capture_and_recovery():
    """이 테스트는 저장한 결과의 회귀 검사다. 실제 서버를 다시 중지시키지 않는다."""
    cap = read_capture(ROOT / "data/wms-capture.json")
    assert cap.mode == "wms-live"
    assert [s.forecast for s in cap.frames] == [200,401,422,503,200,200,200]
    assert all(x.health == 200 for x in cap.frames)
    assert cap.frames[2].control == 200
    assert cap.frames[3].ai == "refused"
    assert cap.frames[3].stock == Stock(inbound=10, shipped=3, balance=7)
    frames = replay(cap.frames)
    assert [x["state"] for x in frames] == ["ok","warn","warn","fail","checking","checking","ok"]
    assert frames[3]["nodes"]["stock"]["state"] == "ok"
    assert frames[-1]["closed"] and frames[-1]["streak"] == 3
    assert metrics(frames)["groups"][0]["elapsed_ms"] == cap.frames[6].t-cap.frames[3].t


@pytest.mark.parametrize("code", [400,401,403,404,409,422,429])
def test_client_errors_are_not_server_outages(code):
    """점검자의 권한·품목·요청 오류를 예측 서버의 장애로 과장하지 않는다."""
    f = replay([point(forecast=code)])[0]
    assert f["state"] == "warn" and not f["group"]
    assert f["nodes"]["ai"]["state"] == "ok"


def test_separate_cause_from_symptom():
    """503만 본 경우와 독립 접속 검사까지 실패한 경우를 구분한다."""
    f, g = replay([point(forecast=503, ai="unknown"), point(1, forecast=503, ai="refused")])
    assert f["failed"] == ["forecast"] and "미확인" in f["headline"]
    assert g["failed"] == ["ai","forecast"] and f["group"] == g["group"]
    assert g["nodes"]["stock"]["state"] == "unknown"


@pytest.mark.parametrize("field", ["stale","maintenance"])
def test_ignored_samples_cannot_create_or_close_incident(field):
    """기한 만료나 계획 점검 표본은 기존 구간의 연속 성공만 초기화한다."""
    skipped = point(2, **{field: True, "db_failed":True,"health":None})
    assert replay([skipped])[0]["group"] == 0
    frames = replay([point(forecast=503),point(1),skipped,point(3),point(4),point(5)])
    assert [f["streak"] for f in frames] == [0,1,0,1,2,3]
    assert all(f["group"] == 1 for f in frames)


def test_failure_of_second_function_requires_all_checks():
    """오류가 겹친 경우 먼저 회복한 기능만으로 구간을 닫지 않는다."""
    _, _, _, _, dirty, v = demo_samples()[4][3]
    seq = [point(forecast=503),point(1,stock=Stock(inbound=10,shipped=3,balance=9)),
           point(2),point(3),dirty,v]
    frames = replay(seq)
    assert frames[2]["state"] == "unknown"
    assert frames[-1]["streak"] == 2 and not frames[-1]["closed"]
    assert sorted(frames[2]["affected"]) == ["forecast","stock"]


def test_db_evidence_is_independent():
    """기본 점검 실패만으로 DB 실패를 단정하지 않는다."""
    first, second = replay([point(health=503),point(1,health=503,db_failed=True)])
    assert first["nodes"]["db"]["state"] == "unknown"
    assert second["nodes"]["db"]["state"] == "fail"


def test_repeat_failure_opens_new_group_only_after_recovery():
    """같은 구간의 반복 실패와 복구 후 재발을 구별한다."""
    frames = replay([point(i,forecast=c) for i,c in enumerate([503,503,200,200,200,200,503])])
    assert [f["group"] for f in frames] == [1,1,1,1,1,0,2]
    assert metrics(frames)["groups"][1]["elapsed_ms"] is None


@pytest.mark.parametrize("definition",demo_samples(),ids=lambda d:d[0])
def test_replay_has_no_future_leak(definition):
    """이후의 실험을 제거해도 앞부분의 판정과 경보 번호가 같아야 한다."""
    values = definition[-1]
    full = replay(values)
    for i in range(1,len(values)+1):
        assert replay(values[:i]) == full[:i]


@pytest.mark.parametrize("case",["extra","reverse","duplicate","integer","boolean","large","time","nested","repeat","empty"])
def test_strict_capture_contract(tmp_path,case):
    """출처 표시를 오염시킬 수 있는 파일, 크기 초과, 시각 오류를 거절한다."""
    src = json.loads((ROOT / "data/wms-capture.json").read_text("utf-8"))
    if case=="extra": src["private_note"]="ignored?"
    if case=="reverse": src["frames"].reverse()
    if case=="duplicate": src["frames"][1]["t"]=src["frames"][0]["t"]
    if case=="integer": src["frames"][0]["health"]="200"
    if case=="boolean": src["version"]=True
    if case=="time": src["captured_at"]="2026-02-31T00:00:00Z"
    if case=="nested": src["frames"][3]["stock"]["id"]=1
    if case=="empty": src["frames"]=[]
    raw = json.dumps(src)
    if case=="large": raw += " " * (512 * 1024)
    if case=="repeat": raw='{"mode":"wms-live",'+raw[1:]
    path=tmp_path/"test.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError):
        read_capture(path)


def test_zero_is_not_missing_stock():
    """잔량 0개도 검증할 수 있는 정상값이다."""
    f = replay([point(stock=Stock(inbound=1,shipped=1,balance=0))])[0]
    assert f["nodes"]["stock"]["state"]=="ok"


def test_extra_capture_is_separate():
    """추가 기록을 같은 이름의 배포 표본에 덮어쓰지 않는다."""
    a, b = catalog(), catalog(ROOT / "data/wms-capture.json")
    assert len(b) == len(a)+1 and set(a) < set(b)
