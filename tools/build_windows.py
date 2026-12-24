"""Windows 실행 파일을 만든다. 저장소 안의 실제 메모나 임시 캡처는 포함하지 않는다."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    """전역 Python 설정과 실행 위치에 의존하지 않도록 인터프리터와 모든 경로를 명시한다."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--work", type=Path, default=ROOT / "build")
    args = parser.parse_args()
    if os.name != "nt" or sys.maxsize < 2**32:
        parser.error("64비트 Windows Python에서 실행하세요.")
    out, scratch = args.dist.resolve(), args.work.resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "PyInstaller", "--onefile", "--console", "--noupx",
           "--noconfirm", "--name", "InfraScope", "--log-level", "WARN",
           "--distpath", str(out), "--specpath", str(scratch), "--workpath", str(scratch / "tree")]
    # Windows 지역 설정과 무관하게 MIB 모듈과 한글 로그를 UTF-8로 읽고 쓴다.
    cmd.extend(("--python-option","X utf8"))
    # Uvicorn은 이 모듈들을 이름으로 불러온다. 빌드 시 자동 분석에서 빠질 수 있다.
    for module in ("uvicorn.loops.asyncio","uvicorn.protocols.http.h11_impl","uvicorn.lifespan.on"):
        cmd.extend(("--hidden-import",module))
    for module in ("numpy","scipy","sklearn","pandas","matplotlib","playwright","pytest"):
        cmd.extend(("--exclude-module",module))
    # SNMP는 실행 시 OID 모듈을 찾고 PostgreSQL은 운영체제별 바이너리를 사용한다.
    for module in ("pysnmp","psycopg","psycopg_binary"):
        cmd.extend(("--collect-all",module))
    # 웹 파일과 공개한 실습 관측만 포함한다. 별도 실행하는 WmsCore 서버는 포함하지 않는다.
    for filename in ("web/index.html","web/app.js","web/print.js","web/style.css","data/wms-capture.json",
                     "web/live.html","web/live.css","web/live.js","web/login.html","web/login.js",
                     "web/ai.js","web/ai.css","web/ops.html","web/ops.js","web/ops.css",
                     "data/knowledge/manual.json","data/diagnosis/model.json"):
        item = ROOT / filename
        cmd.extend(("--add-data", f"{item}:{item.parent.relative_to(ROOT).as_posix()}"))
    subprocess.run(cmd+[str(ROOT / "launcher.py")],cwd=ROOT,check=True)
    print(out / "InfraScope.exe")


if __name__ == "__main__":
    main()
