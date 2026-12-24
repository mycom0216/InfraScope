"""관리자가 선택한 한 네임스페이스를 kubectl로 조회하고 필요한 상태값만 남긴다.

웹 입력을 명령행으로 전달하지 않는다. Pod 원본에는 환경변수나 내부 주소도
들어갈 수 있으므로 원문, 표준 오류, 클러스터 주소는 저장·기록·반환하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import shutil
import subprocess
from threading import Thread
from time import monotonic

# 실제 이름이 더 긴 경우도 있지만, 여기서는 운영자가 검토할 수 있는 범위로 제한한다.
_CONTEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,252}")
_NAMESPACE = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")
_NAME = re.compile(r"[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?")
_OUTPUT_LIMIT = 8 * 1024 * 1024
_ITEM_LIMIT = 100
_DEADLINE = 7.0

# 자유 형식인 status.message, 이미지 경로, 오류 원문은 반환하지 않는다.
# 허용한 사유도 "관측한 현상"이다. 예컨대 재시작만으로 메모리 부족을 확정할 수 없다.
_FAILURES = {
    "CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError",
    "CreateContainerError", "InvalidImageName", "OOMKilled", "Error", "Evicted", "DeadlineExceeded",
}
_REASONS = _FAILURES | {"ContainerCreating", "PodInitializing", "Completed", "Unschedulable", "NodeLost"}
_ORDER = {"fail": 0, "warn": 1, "unknown": 2, "ok": 3}


class _ReadFailure(Exception):
    """브라우저로 내보내도 되는 고정 오류 코드만 가진다."""


def _read_bounded(pipe, output: bytearray, limit: int) -> None:
    """한 파이프에 데이터가 몰려도 다른 파이프의 읽기가 막히지 않도록 별도 실행한다."""
    with pipe:
        while len(output) <= limit:
            # 한 바이트를 더 읽어 정확히 한도에 도달한 경우와 초과한 경우를 구분한다.
            chunk = pipe.read(min(65_536, limit + 1 - len(output)))
            if not chunk:
                return
            output.extend(chunk)


def _kubectl(context: str, namespace: str) -> bytes:
    """정해진 get 요청을 한 번 실행한다. API 요청별 4초와 전체 7초는 별개다."""
    exe = shutil.which("kubectl.exe" if os.name == "nt" else "kubectl")
    if not exe:
        raise _ReadFailure("missing_kubectl")
    command = [
        exe, "--context", context, "--namespace", namespace, "--request-timeout=4s",
        "get", "pods,deployments.apps,services", "--output=json", "--chunk-size=100",
    ]
    # 명령을 셸에서 조합하지 않고 매개변수 배열로 전달한다. 인증 자료는 운영자의
    # 신뢰할 수 있는 kubeconfig만 사용하며 대화식 로그인 입력은 허용하지 않는다.
    proc = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        bufsize=0, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    deadline = monotonic() + _DEADLINE
    out, err = bytearray(), bytearray()
    readers = [
        Thread(target=_read_bounded, args=(proc.stdout, out, _OUTPUT_LIMIT), daemon=True),
        Thread(target=_read_bounded, args=(proc.stderr, err, 65_536), daemon=True),
    ]
    try:
        for thread in readers:
            thread.start()
        # 원본 JSON은 메모리 안에서만 처리하고 과다 응답은 부분 성공으로 쓰지 않는다.
        for thread in readers:
            thread.join(max(0, deadline - monotonic()))
        if len(out) > _OUTPUT_LIMIT or len(err) > 65_536:
            raise _ReadFailure("too_large")
        if any(thread.is_alive() for thread in readers):
            raise _ReadFailure("timeout")
        proc.wait(timeout=max(0, deadline - monotonic()))
    finally:
        # 직접 시작한 kubectl만 정리한다. 클러스터의 프로세스는 건드리지 않는다.
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=1)
    if proc.returncode:
        msg = err.lower()
        if b"forbidden" in msg or b"unauthorized" in msg:
            raise _ReadFailure("forbidden")
        if b"timeout" in msg or b"deadline exceeded" in msg:
            raise _ReadFailure("timeout")
        raise _ReadFailure("unavailable")
    return bytes(out)


def _count(value) -> int:
    """JSON true, 음수, 소수 등을 개수로 사용하지 않는다."""
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ValueError("invalid count")
    return value


def _objects(values) -> list[dict]:
    """응답에서 기대한 배열을 받지 못하면 전체를 미확인으로 처리한다."""
    if not isinstance(values, list) or not all(isinstance(x, dict) for x in values):
        raise ValueError("invalid array")
    return values


def _pod(item: dict) -> dict:
    """앱 컨테이너 준비 수와 초기화 오류를 구분한다. 과거 재시작 수는 현 장애와 별개다."""
    status = item.get("status", {})
    phase = status.get("phase", "Unknown")
    if phase not in ("Pending", "Running", "Succeeded", "Failed", "Unknown"):
        phase = "Unknown"
    containers = _objects(status.get("containerStatuses", []))
    init = _objects(status.get("initContainerStatuses", []))
    total = len(_objects(item["spec"]["containers"]))
    ready = sum(c.get("ready") is True for c in containers)
    if ready > total or not total:
        raise ValueError("invalid pod count")
    restarts = sum(_count(c.get("restartCount", 0)) for c in containers + init)
    reasons = set()
    if status.get("reason"):
        reasons.add(status["reason"])
    for container in containers + init:
        # lastState는 이미 복구한 과거 오류일 수 있어 현재 장애 판정에 사용하지 않는다.
        current = container.get("state", {})
        for key in ("waiting", "terminated"):
            reason = current.get(key, {}).get("reason")
            if reason and not (reason == "Completed" and key == "terminated"):
                reasons.add(reason)
    conditions = _objects(status.get("conditions", []))
    if any(c.get("type") == "PodScheduled" and c.get("reason") == "Unschedulable" and
           c.get("status") == "False" for c in conditions):
        reasons.add("Unschedulable")
    # readinessGate 미충족 시 모든 컨테이너가 ready여도 Pod 전체는 미준비다.
    gate_ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)
    if item["metadata"].get("deletionTimestamp"):
        phase, state = "Terminating", "warn"
    elif phase == "Failed" or reasons & _FAILURES:
        state = "fail"
    elif phase == "Succeeded":
        state = "ok"
    elif phase == "Unknown":
        state = "unknown"
    elif phase == "Running" and ready == total and gate_ready and not reasons:
        state = "ok"
    else:
        state = "warn"
    return {
        "status": phase, "state": state, "ready": ready, "total": total, "restarts": restarts,
        "reasons": sorted({reason if reason in _REASONS else "Other" for reason in reasons}),
    }


def _deployment(item: dict) -> dict:
    """목표 수와 준비·가용·갱신 수를 각각 비교한다. 0으로 축소한 배포를 장애로 세지 않는다."""
    status = item.get("status", {})
    desired = _count(item["spec"].get("replicas", 1))
    ready = _count(status.get("readyReplicas", 0))
    available = _count(status.get("availableReplicas", 0))
    updated = _count(status.get("updatedReplicas", 0))
    # 아직 컨트롤러가 새 사양을 보지 못했다면 이전 상태를 그대로 정상으로 쓰지 않는다.
    generation = _count(item["metadata"].get("generation", 0))
    observed = _count(status.get("observedGeneration", 0))
    # 이전 버전의 복제본이 요청을 처리해도 새 버전의 배포는 실패할 수 있다.
    # 컨트롤러가 아직 보지 못한 세대의 조건과 삭제 중인 객체는 진단에서 제외한다.
    conditions = _objects(status.get("conditions", []))
    failed = next((c for c in conditions if c.get("type")=="Progressing"
                   and c.get("status")=="False"), None)
    if item["metadata"].get("deletionTimestamp"):
        state, rollout = "warn", "deleting"
    elif observed < generation:
        state, rollout = "warn", "pending"
    elif item["spec"].get("paused") is True:
        state, rollout = "warn", "paused"
    elif desired == 0:
        state, rollout = ("unknown" if not (ready or available or updated) else "warn"), "scaled"
    elif failed or any(c.get("type")=="ReplicaFailure" and c.get("status")=="True" for c in conditions):
        deadline = failed and failed.get("reason") == "ProgressDeadlineExceeded"
        state, rollout = "fail", "deadline" if deadline else "failed"
    elif not available:
        state, rollout = "fail", "updating"
    elif ready < desired or available < desired or updated < desired or _count(status.get("replicas",desired)) > desired:
        state, rollout = "warn", "updating"
    else:
        state, rollout = "ok", "available"
    return dict(desired=desired, ready=ready, available=available, updated=updated, state=state,
                rollout=rollout, generation=generation, observed=observed)


def _service(item: dict) -> dict:
    """Service는 검색 정보만 제공한다. 포트 수로 실제 라우팅이나 연결 성공을 추정하지 않는다."""
    spec = item["spec"]
    kind = spec.get("type", "ClusterIP")
    if kind not in ("ClusterIP", "NodePort", "LoadBalancer", "ExternalName"):
        kind = "Other"
    return {"type": kind, "port_count": len(_objects(spec.get("ports", [])))}


def _empty(namespace: str, error: str | None = None) -> dict:
    """오류가 발생하면 지난번에 본 정상 목록을 새 관측처럼 반환하지 않는다."""
    return dict(namespace=namespace, state="unknown", error=error, pods=[], deployments=[],
                services=[], counts={"pods": 0, "deployments": 0, "services": 0}, truncated=False)


def _summarize(namespace: str, raw: bytes) -> dict:
    """서로 다른 세 종류의 목록을 하나의 고정 구조로 정리하고 이상 항목부터 보여 준다."""
    data = json.loads(raw)
    if data.get("kind") != "List" or data.get("metadata", {}).get("continue"):
        raise ValueError("expected complete list")
    reducers = {"Pod": ("pods", _pod), "Deployment": ("deployments", _deployment),
                "Service": ("services", _service)}
    result = _empty(namespace)
    states = []
    for item in _objects(data["items"]):
        key, reduce_item = reducers[item["kind"]]
        metadata = item["metadata"]
        name = metadata["name"]
        if metadata["namespace"] != namespace or not _NAME.fullmatch(name):
            raise ValueError("unexpected identity")
        row = dict(name=name, **reduce_item(item))
        result[key].append(row)
        # 완료된 일회성 Job과 축소한 배포만 있을 때는 실행 중인 서비스의 근거가 없다.
        if key == "pods" and row["status"] != "Succeeded":
            states.append(row["state"])
        if key == "deployments" and (row["desired"] > 0 or row["state"] == "warn"):
            states.append(row["state"])
    # 최상위 판정은 전체 행으로 계산하고, 브라우저로 전송할 때만 목록을 줄인다.
    result["state"] = min(states, key=_ORDER.get, default="unknown")
    for key in result["counts"]:
        rows = result[key]
        result["counts"][key] = len(rows)
        rows.sort(key=lambda row: (_ORDER.get(row.get("state"), 4), row["name"]))
        result["truncated"] |= len(rows) > _ITEM_LIMIT
        result[key] = rows[:_ITEM_LIMIT]
    return result


@dataclass(frozen=True)
class KubeClient:
    """시작 시 받은 명시적 컨텍스트와 네임스페이스만 조회한다. 현재 컨텍스트로 대체하지 않는다."""

    context: str
    namespace: str

    def __post_init__(self):
        """빈 문자열·옵션처럼 보이는 이름·경로 관련 제어 문자를 실행 전에 거절한다."""
        if not isinstance(self.context, str) or not _CONTEXT.fullmatch(self.context):
            raise ValueError("유효한 Kubernetes 컨텍스트 이름을 지정하세요.")
        if not isinstance(self.namespace, str) or not _NAMESPACE.fullmatch(self.namespace):
            raise ValueError("유효한 Kubernetes 네임스페이스를 지정하세요.")

    def snapshot(self) -> dict:
        """현재 한 번의 관측만 반환한다. 인증 정보와 stderr가 오류 화면이나 저장소로 가지 않는다."""
        try:
            return _summarize(self.namespace, _kubectl(self.context, self.namespace))
        except _ReadFailure as exc:
            return _empty(self.namespace, exc.args[0])
        except subprocess.TimeoutExpired:
            return _empty(self.namespace, "timeout")
        except OSError:
            return _empty(self.namespace, "unavailable")
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
            return _empty(self.namespace, "invalid_response")
