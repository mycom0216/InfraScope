"""Kubernetes가 없는 PC에서도 실행한다. 실제 권한 검증은 별도 kind 작업에서 수행한다."""
from __future__ import annotations

import io
import json
from unittest.mock import patch

import pytest

from app import kube


def _item(kind: str, name="work", **fields) -> dict:
    """실제 응답에서 사용하는 이름과 네임스페이스만 공통 구조로 준비한다."""
    return {"kind": kind, "metadata": {"name": name, "namespace": "lab"}, **fields}


def _snapshot(*items):
    """kubectl의 출력만 대체한다. JSON 검증부터 대시보드 요약까지 실제 코드를 통과한다."""
    raw = json.dumps({"kind": "List", "items": list(items)}).encode()
    with patch.object(kube, "_kubectl", return_value=raw):
        return kube.KubeClient("kind-infra-ci", "lab").snapshot()


def _pod(name="sample", ready=True, gate=True):
    """같은 Running이라도 컨테이너와 Pod 준비 조건이 다를 수 있다."""
    return _item("Pod", name, spec={"containers": [{"name": "mock", "env": ["TEST-PRIVATE"]}]}, status={
        "phase": "Running", "podIP": "TEST-PRIVATE", "message": "TEST-PRIVATE",
        "conditions": [{"type": "Ready", "status": str(gate)}],
        "containerStatuses": [{"ready": ready, "restartCount": 3, "state": {"running": {}},
                               "lastState": {"terminated": {"reason": "OOMKilled"}}}],
    })


def test_fixed_scope_rejects_missing_or_ambiguous_inputs():
    """빈 컨텍스트를 현재 컨텍스트로 해석하거나 임의의 kubectl 인수로 허용하지 않는다."""
    for context, ns in (("", "lab"), ("--help", "lab"), ("a b", "lab"), ("prod", ""),
                        ("prod", "all/test"), ("prod", "A"), ("prod", "a"*64)):
        with pytest.raises(ValueError):
            kube.KubeClient(context, ns)


def test_previous_restart_and_private_details():
    """과거 재시작을 진행 중인 장애로 단정하지 않고 원문에 들어 있던 내용을 제거한다."""
    result = _snapshot(_pod(), _item("Service", spec={"ports": [{"port": 80}], "clusterIP": "TEST-PRIVATE"}))
    assert result["state"] == "ok"
    assert result["pods"][0] == dict(name="sample", ready=1, total=1, status="Running",
                                     restarts=3, state="ok", reasons=[])
    assert result["services"][0] == dict(name="work", type="ClusterIP", port_count=1)
    assert "TEST-PRIVATE" not in json.dumps(result)


def test_readiness_gate_and_pending():
    """Pod 준비 조건과 초기화 오류도 별도로 살핀다."""
    assert _snapshot(_pod(gate=False))["state"] == "warn"
    assert _snapshot(_pod(ready=False))["state"] == "warn"
    pending = _pod(ready=False)
    pending["status"].update(phase="Pending", initContainerStatuses=[{
        "restartCount": 1, "state": {"waiting": {"reason": "ImagePullBackOff", "message": "PRIVATE"}},
    }])
    pending["status"]["conditions"].append({"type":"PodScheduled","status":"False","reason":"Unschedulable"})
    report = _snapshot(pending)
    assert report["state"] == "fail" and report["pods"][0]["restarts"] == 4
    assert report["pods"][0]["reasons"] == ["ImagePullBackOff", "Unschedulable"]


def test_unrecognized_reason_is_not_exposed():
    """임의 문자열을 웹 화면과 AI 진단 입력에 전달하지 않는다."""
    item = _pod()
    item["status"]["containerStatuses"][0]["state"] = {"waiting":{"reason":"TEST-PRIVATE"}}
    assert _snapshot(item)["pods"][0]["reasons"] == ["Other"]


def test_empty_complete_or_inactive_workload_is_unknown():
    """서비스 정의, 완료한 잡, 0으로 축소한 배포만으로 현재 가용성을 평가할 수 없다."""
    assert _snapshot()["state"] == "unknown"
    completed = _pod()
    completed["status"]["phase"] = "Succeeded"
    res = _snapshot(completed, _item("Service", spec={}), _item("Deployment", spec={"replicas":0}))
    assert res["state"] == "unknown" and res["error"] is None


def test_deployment_progress_unobserved_and_failure():
    """새로운 목표로 전환 중인 상태와 가용 인스턴스가 0인 상황을 구별한다."""
    item = _item("Deployment", spec={"replicas":2}, status={
        "readyReplicas":2,"availableReplicas":2,"updatedReplicas":2,"observedGeneration":1,
    })
    assert _snapshot(item)["state"] == "ok"
    item["metadata"]["generation"] = 2
    assert _snapshot(item)["state"] == "warn"
    item["status"].update(observedGeneration=2, updatedReplicas=1)
    assert _snapshot(item)["state"] == "warn"
    item["status"]["availableReplicas"] = 0
    assert _snapshot(item)["state"] == "fail"


def test_error_is_prioritized_when_display_is_bounded():
    """101번째 Pod의 실패도 전체 판정과 첫 화면에 반영한다."""
    items = [_pod(f"p-{i}") for i in range(101)]
    items[-1]["status"]["containerStatuses"][0]["state"] = {"waiting":{"reason":"CrashLoopBackOff"}}
    result = _snapshot(*items)
    assert result["truncated"] and result["counts"]["pods"] == 101
    assert len(result["pods"]) == 100 and result["state"] == "fail"
    assert result["pods"][0]["name"] == "p-100"


def test_invalid_response_discards_partial_data():
    """다른 네임스페이스 또는 잘못된 개수가 섞인 경우 전체를 거부한다."""
    outside = _pod()
    outside["metadata"]["namespace"] = "other"
    for item in (outside, _item("Deployment",spec={"replicas":True}), _item("Secret")):
        result = _snapshot(_pod("valid"),item)
        assert result["error"] == "invalid_response" and result["state"] == "unknown"
        assert not any(result["counts"].values())


def test_missing_executable_returns_actionable_code():
    """CLI가 설치되지 않은 환경에서 앱의 다른 기능은 계속 사용할 수 있다."""
    with patch.object(kube.shutil, "which", return_value=None):
        assert kube.KubeClient("local","lab").snapshot()["error"] == "missing_kubectl"


class _Process:
    """운영 주소·운영 kubeconfig에 접근하지 않도록 외부 명령만 메모리 파이프로 교체한다."""

    def __init__(self, data=b"", error=b"", returncode=0):
        self.stdout = io.BytesIO(data)
        self.stderr = io.BytesIO(error)
        self.returncode = returncode

    def wait(self, timeout):
        return self.returncode

    def poll(self):
        return self.returncode


def test_command_and_error_redaction():
    """실행할 리소스와 범위가 고정돼 있고 오류 메시지가 외부로 유출되지 않는지 확인한다."""
    process = _Process(error=b"Forbidden (test PRIVATE)", returncode=1)
    with patch.object(kube.shutil, "which", return_value="/test/kubectl"), \
         patch.object(kube.subprocess, "Popen", return_value=process) as execute:
        result = kube.KubeClient("kind-test","lab").snapshot()
    assert result["error"] == "forbidden" and "PRIVATE" not in str(result)
    assert execute.call_args.args[0] == ["/test/kubectl", "--context", "kind-test", "--namespace", "lab",
        "--request-timeout=4s", "get", "pods,deployments.apps,services", "--output=json", "--chunk-size=100"]
    assert execute.call_args.kwargs["shell"] is False


def test_bad_or_oversize_output_and_timeout(monkeypatch):
    """실패한 수집에서 잘린 목록을 정상 상태로 보여 주지 않는다."""
    monkeypatch.setattr(kube, "_OUTPUT_LIMIT", 20)
    monkeypatch.setattr(kube.shutil, "which", lambda _: "/test/kubectl")
    for process, error in ((_Process(b"x"*21),"too_large"), (_Process(b"{"),"invalid_response"),
                           (_Process(error=b"deadline exceeded",returncode=1),"timeout"),
                           (_Process(error=b"unknown connection",returncode=1),"unavailable")):
        with patch.object(kube.subprocess, "Popen", return_value=process):
            assert kube.KubeClient("kind-test","lab").snapshot()["error"] == error
