"""실행기와 추가 기록의 출처 구분을 실제 파일을 이용해 검증한다."""
import socket
import pytest

from launcher import HOST, main
from app.reports import render_report
from app.scenarios import ROOT, catalog


def test_check_does_not_open_existing_db(tmp_path):
    """사전 점검이 실제 사용자의 데이터를 갱신하지 않는다."""
    path = tmp_path / "prior.db"
    path.write_bytes(b"unrelated DB")
    assert main(["--check","--db",str(path)])==0
    assert path.read_bytes()==b"unrelated DB"


def test_busy_port(tmp_path):
    """다른 서버가 사용 중인 포트를 점검 단계에서 알려 준다."""
    with socket.socket() as sock:
        sock.bind((HOST,0))
        sock.listen()
        port = sock.getsockname()[1]
        assert main(["--check","--port",str(port),"--db",str(tmp_path/"a.sqlite3")])==1


def test_port_range():
    """운영체제에 전달하기 전에 허용 범위를 확인한다."""
    with pytest.raises(SystemExit) as err:
        main(["--port","-1"])
    assert err.value.code==2


def test_bad_capture(tmp_path, capsys):
    """오류 메시지에 파일의 잘못된 입력이 포함되지 않는다."""
    path = tmp_path/"capture.json"
    path.write_text('{"private":"secret-example"}',encoding="utf-8")
    assert main(["--check","--db",str(tmp_path/"new.db"),"--capture",str(path)])==1
    assert "secret-example" not in capsys.readouterr().err
    assert not (tmp_path/"new.db").exists()


def test_external_label_is_explicit():
    """파일 내용이 같아도 내장 실험과 사용자가 불러온 기록은 출처 표기가 달라야 한다."""
    a, b, *_ = catalog(ROOT/"data/wms-capture.json").values()
    assert a["imported"] and not b["imported"]
    assert "출처 미검증" in render_report(a,0,"customer",[])
    assert "출처 미검증" not in render_report(b,0,"customer",[])
