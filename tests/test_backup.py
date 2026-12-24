"""실제 사용자 DB나 개인 설정에 접근하지 않고 백업과 복구 실패 조건을 확인한다."""
import pytest

from app.backup import automatic, create, restore_sqlite, verify
from app.scenarios import catalog
from app.store import Ledger


def test_verified_restore_preserves_notes_and_never_overwrites(tmp_path):
    """원본 이후에 추가한 메모가 복원에 섞이지 않아야 하며 기존 파일은 보호한다."""
    src, dest = tmp_path/"old.db", tmp_path/"copy.db"
    runs = catalog()
    rid = next(iter(runs))
    initial = Ledger(src,runs)
    initial.append(rid,0,0,"memo","이전 상태")
    folder = tmp_path/"isolated"
    result = create(initial,folder)
    initial.append(rid,0,1,"memo","이후 상태")
    restore_sqlite(result,dest)
    assert Ledger(dest,runs).history(rid)["version"]==1
    with pytest.raises(FileExistsError):
        restore_sqlite(result,src)
    assert initial.history(rid)["version"]==2
    assert automatic(initial,folder,24)==result.stat().st_mtime


def test_corrupt_backup_is_rejected_and_replaced(tmp_path):
    """파일 손상 시 복구 대상 생성 전에 실패하고 다음 자동 검사에서 별도 새 사본을 만든다."""
    db=Ledger(tmp_path/"live.db",{})
    folder=tmp_path/"safe"
    first=create(db,folder)
    first.write_bytes(b"corrupted")
    with pytest.raises(ValueError):
        restore_sqlite(first,tmp_path/"out.db")
    assert not (tmp_path/"out.db").exists()
    automatic(db,folder,24)
    copies=list(folder.glob("*.sqlite3"))
    assert len(copies)==2
    verify(next(p for p in copies if p!=first))
