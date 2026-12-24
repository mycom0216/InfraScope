"""CI 전용 읽기 검증. 실제 운영자의 현재 컨텍스트나 운영 워크로드를 사용하지 않는다."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

# 저장소 루트에서 실행한 고정된 수집기만 가져온다. 앱 웹 서버나 추가 패키지가 필요 없다.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.kube import KubeClient

CONTEXT = "infrascope-ci-reader"
NAMESPACE = "infrascope-demo"


def require(condition: bool, detail: str):
    """-O 옵션과 무관하게 실패하며 원본 응답을 검사 로그에 남기지 않는다."""
    if not condition:
        raise RuntimeError(detail)


def check() -> None:
    """배포 직후의 짧은 상태 전이를 허용하되 기대한 관측값이 끝내 없으면 실패한다."""
    require(os.environ.get("GITHUB_ACTIONS") == "true", "GitHub Actions의 일회용 kind 실습에서만 실행하세요.")
    reader = Path(os.environ["RUNNER_TEMP"]) / "is-reader.json"
    require(Path(os.environ["KUBECONFIG"]) == reader and reader.is_file(), "실습용 조회 계정 설정이 필요합니다.")
    client = KubeClient(CONTEXT, NAMESPACE)
    deadline = time.monotonic() + 60
    while True:
        result = client.snapshot()
        if result["error"]:
            raise RuntimeError(f"수집 실패 코드 {result['error']}")
        deployments = {row["name"]: row for row in result["deployments"]}
        if (deployments.get("sample", {}).get("state") == "ok" and
                deployments.get("unscheduled", {}).get("state") == "fail" and
                any("Unschedulable" in pod["reasons"] for pod in result["pods"])):
            break
        require(time.monotonic() < deadline, "정상 및 예약 불가 워크로드를 함께 확인하지 못했습니다.")
        time.sleep(2)

    require(result["state"] == "fail", "배포 실패가 요약에 반영되지 않았습니다.")
    require(result["counts"] == {"pods": 2, "deployments": 2, "services": 1}, "실습 객체 수 불일치")
    require(any(pod["name"].startswith("sample-") and pod["ready"] == pod["total"] == 1
                and pod["state"] == "ok" for pod in result["pods"]), "실행 중인 Pod 확인 실패")
    require(result["services"] == [{"name": "sample", "type": "ClusterIP", "port_count": 1}],
            "Service 요약이 다릅니다.")
    print("OK | kind | 1 ready pod, 1 unschedulable pod, 2 deployments, 1 service")

    # 같은 계정으로 범위 바깥에서 조회해 오류 코드와 반환된 행 수를 검증한다.
    outside = KubeClient(CONTEXT, "default").snapshot()
    require(outside["state"] == "unknown" and outside["error"] == "forbidden", "다른 네임스페이스 접근 차단 실패")
    require(not any(outside["counts"].values()), "권한 범위 밖의 결과가 남아 있습니다.")
    print("OK | other namespace blocked | no partial data")


if __name__ == "__main__":
    check()
