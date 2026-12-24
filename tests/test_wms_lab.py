"""실측을 성공으로 잘못 기록하지 않도록 실습 도구의 경계 조건을 확인한다.

여기는 가짜 HTTP 응답만 쓰는 단위 테스트다. 실제 WmsCore 구동 결과와 구분한다.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from tools import wms_lab as lab


def test_does_not_forward_host_configuration(monkeypatch, tmp_path):
    """실제 사용자 환경에 지정된 DB, 웹 주소, 프록시, 자격 정보가 실습으로 들어오지 않는다."""
    keys = ("ConnectionStrings__Default", "ASPNETCORE_URLS", "HTTP_PROXY", "Jwt__Key", "PYTHONPATH")
    for key in keys:
        monkeypatch.setenv(key, "do-not-forward")
    isolated = lab.clean_env(tmp_path)
    assert isolated["NO_PROXY"] == "127.0.0.1"
    assert "do-not-forward" not in isolated.values()


def test_timeout_is_not_a_refusal():
    """원인이 다른 두 통신 오류를 하나의 '연결 거부'로 축약하지 않는다."""
    with patch.object(lab, "request", side_effect=ConnectionRefusedError):
        assert lab.check_ai(1) == "refused"
    with patch.object(lab, "request", side_effect=TimeoutError), pytest.raises(TimeoutError):
        lab.check_ai(1)


def test_wrong_forecast_not_accepted():
    """다른 상품의 응답을 돌려준 경우 HTTP 200만 보고 통과시키지 않는다."""
    payload = {"sku": "OTHER", "forecast": [0] * 14, "reorder": {"suggestedOrderQty": 1}}
    with patch.object(lab, "request", return_value=(200, payload)), pytest.raises(lab.LabError):
        lab.forecast(1, "LONG", None, 200)


def test_incorrect_ledger_even_when_final_quantity_matches():
    """최종 수량은 맞아도 원장에 중복 입고가 있으면 검증 실패로 처리한다."""
    responses = [
        (200, []), (200, {"status": "RECEIVED"}), (200, [{"quantity": 10}]),
        (201, {"status": "Created", "id": 1}), (200, [{"quantity": 7}]),
        (200, {"status": "Shipped", "lines": [{"sku": "FLOW", "locationCode": "TEST", "quantity": 3}]}),
        (200, [{"quantity": 7}]),
        (200, [{"type": "Inbound", "quantity": 10}, {"type": "Allocate", "quantity": 3},
               {"type": "Inbound", "quantity": 10}]),
    ]
    with patch.object(lab, "request", side_effect=responses), pytest.raises(lab.LabError, match="원장"):
        lab.stock_roundtrip(1, "test")


def test_existing_capture_is_preserved(tmp_path):
    """분석 중인 파일을 실수로 덮어쓰려 하면 실습 서버를 시작하기 전에 멈춘다."""
    existing = tmp_path / "existing.json"
    existing.write_bytes(b"{}")
    args = ["lab", "--source", str(tmp_path), "--output", str(existing)]
    with patch.object(lab.sys, "argv", args), patch.object(lab, "run") as run, pytest.raises(SystemExit):
        lab.main()
    run.assert_not_called()
    assert existing.read_bytes() == b"{}"


def test_interrupted_measurement_is_never_published(tmp_path):
    """실습 중 하나라도 실패하면 완전한 7단계 기록처럼 보이는 파일을 만들지 않는다."""
    output = Path(tmp_path, "incomplete.json")
    args = ["lab", "--source", str(tmp_path), "--output", str(output)]
    with patch.object(lab.sys, "argv", args), patch.object(lab, "run", side_effect=lab.LabError):
        with pytest.raises(lab.LabError):
            lab.main()
    assert not output.exists()
