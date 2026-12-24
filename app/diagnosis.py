"""관측 사실을 고정된 어휘로 바꿔 로컬 모델로 점검할 원인 후보를 정렬한다.

판정 엔진의 상태와 복구 횟수는 그대로 둔다. 이 모듈은 다음 확인 순서만 제안하며
애플리케이션 로그·이름·주소·메모·자격 증명을 모델 입력이나 결과로 전달하지 않는다.
"""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from .schema import Sample

MODEL_ID = "InfraScope LR 1"
MODEL_PATH = Path(__file__).resolve().parents[1] / "data" / "diagnosis" / "model.json"

# 관측 ID의 설명에는 수집된 사실만 허용한다. 원인 추측은 이 사전에서 만들지 않는다.
FACTS = {
    "health_ok": "기본 점검 200", "health_5xx": "기본 점검 5xx",
    "forecast_ok": "발주 추천 200", "forecast_401": "발주 추천 401",
    "forecast_403": "발주 추천 403", "forecast_422": "발주 추천 422",
    "forecast_503": "발주 추천 503", "forecast_5xx": "발주 추천 5xx",
    "control_ok": "비교 품목 추천 성공", "ai_ok": "예측 서비스 별도 응답 확인",
    "ai_refused": "예측 경로 연결 거부", "ai_timeout": "예측 경로 시간 초과",
    "ai_error": "예측 경로 호출 오류", "ai_invalid": "예측 입력 확인 필요",
    "stock_ok": "입출고 잔량 일치", "stock_mismatch": "입출고 잔량 불일치",
    "db_failed": "독립 DB 연결 점검 실패", "stale": "측정 유효시간 경과",
    "maintenance": "계획 점검 중", "http_ok": "HTTP 기대 코드 응답",
    "http_4xx": "HTTP 4xx", "http_401": "HTTP 401", "http_403": "HTTP 403",
    "http_404": "HTTP 404", "http_422": "HTTP 422", "http_429": "HTTP 429",
    "http_5xx": "HTTP 5xx", "http_502": "HTTP 502", "http_503": "HTTP 503",
    "http_504": "HTTP 504", "timeout": "연결 또는 응답 시간 초과",
    "refused": "연결 거부", "dns_failed": "이름 해석 실패", "tls_failed": "TLS 처리 실패",
    "tcp_ok": "TCP 연결 성공", "tcp_failed": "TCP 연결 실패", "slow": "지연 기준 초과",
    "pod_pending": "Pod Pending", "pod_unready": "Pod 준비 미완료",
    "pod_restarts": "누적 재시작 이력 있음", "pod_crashloop": "CrashLoopBackOff",
    "pod_imagepull": "이미지 이름 또는 가져오기 오류", "pod_oom": "현재 OOMKilled 보고",
    "pod_unschedulable": "배치 불가 보고", "pod_config": "컨테이너 구성 오류",
    "deployment_unavailable": "가용 복제본 부족", "deployment_updating": "갱신 복제본 부족",
    "kube_forbidden": "Kubernetes 조회 거절", "kube_timeout": "Kubernetes 조회 시간 초과",
    "kube_error": "Kubernetes 상태 조회 불가",
}

# 후보별 첫 번째 필드는 최소한 하나 이상 실제로 있어야 하는 직접 증거다.
# 이 제약은 모델이 정상 신호나 단순 동시 발생에 지나치게 의존하는 것을 막는다.
# 학습 모델이 순위를 매긴 뒤 후보의 표현은 사람이 검토 가능한 고정 문구만 사용한다.
HYPOTHESES = {
    "prediction": (
        "ai_refused ai_timeout ai_error", "예측 서비스 호출 경로",
        "기본 점검과 발주 추천을 분리해 재검사하고 예측 서비스의 실행 상태와 연결 설정을 대조하세요."),
    "connection": (
        "refused tcp_failed ai_refused", "서비스 수신 상태 또는 포트 설정",
        "등록 대상의 주소·포트와 서비스의 실제 수신 설정을 담당자와 확인하세요."),
    "latency": (
        "slow timeout ai_timeout http_504 kube_timeout", "응답 지연 또는 시간 제한",
        "같은 경로의 응답 시간 추이와 요청 제한 시간, 해당 구간의 처리량을 비교하세요."),
    "access": (
        "forecast_401 forecast_403 http_401 http_403 kube_forbidden", "점검 계정 인증 또는 권한",
        "점검 계정의 인증 유효기간과 읽기 권한 범위를 확인하고 같은 요청을 다시 검사하세요."),
    "input": (
        "forecast_422 http_422 ai_invalid", "요청 데이터의 처리 조건",
        "요청 형식과 입력값을 성공한 요청과 대조하세요. 발주 추천은 출고 이력과 예측 기간도 확인하세요."),
    "database": (
        "db_failed", "데이터베이스 연결 경로",
        "독립 DB 검사와 애플리케이션의 연결 설정 및 최근 변경 이력을 대조하세요."),
    "inventory": (
        "stock_mismatch", "재고 할당 또는 원장 반영",
        "초기 수량과 입고·할당·출하 기록을 순서대로 대조해 중복 차감과 누락을 확인하세요."),
    "dns": (
        "dns_failed", "이름 해석 경로",
        "점검 대상의 등록 이름과 사용 중인 DNS 설정을 확인하세요."),
    "tls": (
        "tls_failed", "TLS 연결 또는 인증서",
        "대상 이름과 인증서 유효기간·신뢰 경로를 검토하세요. 인증서 검사는 유지하세요."),
    "route": (
        "http_404", "점검 요청 경로",
        "배포된 경로와 점검 URL을 대조하세요. 접근 정책으로 같은 응답이 나올 수도 있습니다."),
    "quota": (
        "http_429", "요청 빈도 제한",
        "검사 간격과 같은 계정의 요청량, 서비스 제한 정책을 확인하세요."),
    "gateway": (
        "http_502 http_504", "게이트웨이와 상위 서비스 사이의 응답",
        "게이트웨이와 상위 서비스의 같은 시각 요청 기록을 비교하세요."),
    "startup": (
        "pod_crashloop pod_config", "컨테이너 기동 또는 재시작",
        "현재 대기 사유와 시작 설정, 직전 배포 변경 내역을 담당자와 확인하세요."),
    "image": (
        "pod_imagepull", "컨테이너 이미지 참조 또는 가져오기",
        "이미지 이름·태그와 레지스트리 접근 권한을 검토하세요."),
    "memory": (
        "pod_oom", "메모리 부족에 따른 종료",
        "종료 시점의 메모리 사용량과 컨테이너 한도, 노드 메모리 상황을 비교하세요."),
    "scheduling": (
        "pod_unschedulable", "Pod 배치 조건",
        "리소스 요청량과 노드 여유량, 배치 제약 조건을 확인하세요."),
    "replicas": (
        "deployment_unavailable", "가용 복제본 부족",
        "요청한 복제본 수와 준비·갱신·가용 수, 배포 진행 상태를 각각 확인하세요."),
}

# 한 측정값의 상호 배타적인 응답을 여러 개 받은 경우 먼저 관측 출처를 재검토한다.
_EXCLUSIVE = [
    {"health_ok", "health_5xx"}, {"health_ok", "db_failed"}, {"stock_ok", "stock_mismatch"},
    {k for k in FACTS if k.startswith("ai_")},
    {k for k in FACTS if k.startswith("forecast_")},
    {k for k in FACTS if k.startswith("http_")},
    {"tcp_ok", "tcp_failed", "refused", "dns_failed", "timeout"},
    {"kube_error", "kube_timeout", "kube_forbidden"},
]


def _http_fact(prefix: str, code: int | None) -> list[str]:
    """알려진 코드와 넓은 범주를 중복해 세지 않는다."""
    if type(code) is not int:
        return []
    if code == 200 or (prefix == "http" and 200 <= code < 300):
        return [prefix + "_ok"]
    exact = f"{prefix}_{code}"
    group = f"{prefix}_{code // 100}xx"
    return [exact] if exact in FACTS else [group] if group in FACTS else []


def facts_from_sample(s: Sample) -> list[str]:
    """원본 측정만 사용한다. 실제 실험의 단계명·정답과 미래 복구 기록은 넣지 않는다."""
    if s.stale or s.maintenance:
        return ["stale" if s.stale else "maintenance"]
    facts = _http_fact("health", s.health) + _http_fact("forecast", s.forecast)
    if s.ai != "unknown":
        facts.append("ai_" + s.ai)
    if s.db_failed:
        facts.append("db_failed")
    if s.stock is not None:
        facts.append("stock_ok" if s.stock.matches else "stock_mismatch")
    if s.control == 200:
        facts.append("control_ok")
    return facts


def facts_from_frame(frame: dict) -> list[str]:
    """1.x에 저장된 프레임도 읽는다. 원인 문구·메모를 해석해 측정값을 추측하지 않는다.

    원본 Sample이 있으면 facts_from_sample을 우선 사용한다. 이전 형식에는 항목별
    코드가 없어 엔진이 생성하는 정해진 표시 문자열과 일치할 때만 값으로 사용한다.
    """
    nodes = frame.get("nodes", {})
    if frame.get("state") == "maintenance":
        return ["maintenance"]
    if nodes.get("api", {}).get("value") == "기록 만료":
        return ["stale"]
    facts = []
    for name, prefix in (("api", "health"), ("forecast", "forecast")):
        code = str(nodes.get(name, {}).get("value", "")).removeprefix("HTTP ")
        if len(code) == 3 and code.isascii() and code.isdigit():
            facts.extend(_http_fact(prefix, int(code)))
    ai = {"응답 확인": "ai_ok", "연결 거부": "ai_refused", "응답 지연 초과": "ai_timeout",
          "호출 오류": "ai_error", "입력 확인": "ai_invalid"}.get(nodes.get("ai", {}).get("value"))
    if ai:
        facts.append(ai)
    if nodes.get("db", {}).get("state") == "fail":
        facts.append("db_failed")
    stock = nodes.get("stock", {}).get("state")
    if stock in ("fail", "ok"):
        facts.append("stock_ok" if stock == "ok" else "stock_mismatch")
    if any(row.get("name") == "비교 품목" and row.get("value") == "HTTP 200" and row.get("state") == "ok"
           for row in frame.get("evidence", [])):
        facts.append("control_ok")
    return facts


def facts_from_probe(p: dict) -> list[str]:
    """허용된 대상 한 건의 결과에서 응답 코드와 실패 분류만 가져온다."""
    if p.get("stale"):
        return ["stale"]
    if p.get("state") == "maintenance":
        return ["maintenance"]
    if p.get("state") not in ("ok", "warn", "fail"):
        return []
    kind, error = p.get("kind"), p.get("error")
    if kind not in ("tcp", "http"):
        return []
    facts = []
    if kind == "http":
        # 2xx도 점검 설정의 기대값과 다르면 성공 근거로 쓰지 않는다.
        code = p.get("code")
        if type(code) is int and 200 <= code < 400:
            if not error:
                facts.append("http_ok")
        else:
            facts = _http_fact("http", code)
    if kind == "tcp" and not error and p.get("state") in ("ok", "warn"):
        facts.append("tcp_ok")
    if error in ("timeout", "refused", "dns_failed", "tls_failed", "tcp_failed"):
        facts.append(error)
    if p.get("slow") is True:
        facts.append("slow")
    return facts


def facts_from_pod(pod: dict) -> list[str]:
    """현재 Pod 한 개의 사유만 비교한다. 정상 복구 후의 누적 재시작 횟수는 제외한다."""
    if pod.get("state") not in ("warn", "fail") or pod.get("status") in ("Succeeded", "Terminating"):
        return []
    facts = set()
    if pod.get("status") == "Pending":
        facts.add("pod_pending")
    if pod.get("ready", 0) < pod.get("total", 0):
        facts.add("pod_unready")
    if pod.get("restarts", 0) > 0:
        facts.add("pod_restarts")
    reasons = {
        "ImagePullBackOff": "pod_imagepull", "ErrImagePull": "pod_imagepull",
        "InvalidImageName": "pod_imagepull", "CrashLoopBackOff": "pod_crashloop",
        "CreateContainerConfigError": "pod_config", "Unschedulable": "pod_unschedulable",
        "OOMKilled": "pod_oom",
    }
    facts.update(reasons[x] for x in pod.get("reasons", []) if x in reasons)
    return sorted(facts)


def facts_from_deployment(d: dict) -> list[str]:
    """의도적인 0개 배포를 장애로 해석하지 않는다."""
    # 새 사양이 반영되기 전의 수치, 의도적인 중지·삭제는 장애의 근거가 아니다.
    # 정상 롤링 업데이트 중에도 복제본 수는 잠시 목표보다 작을 수 있다.
    # 가용 수와 상태는 그대로 표시하되 전환 중의 수치만으로 원인 후보를 내지 않는다.
    if d.get("rollout") in ("pending","deleting","paused","scaled","updating"):
        return []
    if d.get("state") not in ("warn","fail") or d.get("desired",0) <= 0:
        return []
    facts = []
    if "available" in d and d["available"] < d["desired"]:
        facts.append("deployment_unavailable")
    if "updated" in d and d["updated"] < d["desired"]:
        facts.append("deployment_updating")
    return facts


def facts_from_kube_error(snapshot: dict) -> list[str]:
    """클러스터 조회 오류는 개별 Pod의 오류와 합치지 않는다."""
    error = snapshot.get("error")
    if error in (None, "loading"):
        return []
    if error == "stale":
        return ["stale"]
    return [{"timeout":"kube_timeout","forbidden":"kube_forbidden"}.get(error, "kube_error")]


@lru_cache(maxsize=1)
def _load() -> dict:
    """포함한 숫자 모델만 읽는다. 임의 실행 파일이나 네트워크 모델은 불러오지 않는다."""
    model = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
    if model["id"] != MODEL_ID or set(model["weights"]) != set(HYPOTHESES):
        raise ValueError("모델 버전을 확인하세요.")
    for row in model["weights"].values():
        if set(row) != {*FACTS, "bias"} or not all(
                type(n) in (float, int) and math.isfinite(n) and abs(n) <= 100 for n in row.values()):
            raise ValueError("원인 후보 모델의 입력 또는 계수 오류")
    return model


def _blocked(observed: set[str]) -> str:
    """학습 모델과 직접 근거 비교선에 같은 관측 유효성 규칙을 적용한다."""
    if observed & {"stale", "maintenance"}:
        return "관측 공백이나 계획 점검 중에는 원인 후보를 제시하지 않습니다."
    # 직접 HTTP 응답을 받았으면서 같은 요청에서 이름 해석·연결에 실패할 수는 없다.
    mixed_path = (any(k.startswith("http_") for k in observed)
                  and observed.intersection({"dns_failed", "refused", "timeout", "tls_failed", "tcp_failed"}))
    if mixed_path or any(len(observed & group) > 1 for group in _EXCLUSIVE):
        return "같은 관측에 서로 다른 결과가 있습니다. 시각과 대상을 확인하세요."
    return ""


def _rank(facts: Iterable[str], model: dict | None) -> dict:
    """클래스마다 학습된 선형 점수를 계산하고 직접 근거가 있을 때만 상위 후보를 반환한다."""
    # 미등록 문자열과 중복 값은 진단 결과에 복사하지 않는다. ID는 사전 순서로 고정한다.
    observed = {x for x in facts if isinstance(x, str) and x in FACTS}
    evidence = [{"id":f"E{i:02d}", "fact":k, "label":label}
                for i,(k,label) in enumerate(FACTS.items(), 1) if k in observed]
    result = {"status":"abstain", "model":MODEL_ID, "evidence":evidence, "candidates":[],
              "reason":"직접 근거가 부족합니다. 같은 대상에서 추가 점검을 수행하세요."}
    if model is None:
        result["reason"] = "모델 파일을 확인할 수 없어 원인 분석을 보류합니다."
        return result
    if reason := _blocked(observed):
        result["reason"] = reason
        return result
    candidates = []
    for key, (required, title, action) in HYPOTHESES.items():
        # 모델의 상관관계만으로 발생하지 않은 사건을 근거로 쓰는 것을 차단한다.
        direct = observed.intersection(required.split())
        if not direct:
            continue
        row = model["weights"][key]
        margin = row["bias"] + math.fsum(row[k] for k in observed)
        if margin <= 0:
            continue
        # 최종 순위는 연속 점수로 계산한다. UI는 0~100 지수만 제시하고 확률로 해석하지 않는다.
        score = round(100 / (1 + math.exp(-margin)))
        ids = [e["id"] for e in evidence if e["fact"] in direct and row[e["fact"]] > 0]
        if ids:
            candidate = dict(key=key, title=title, score=score, evidence_ids=ids, next=action)
            candidates.append((margin, key, candidate))
    if candidates:
        result.update(status="ranked", candidates=[v for _, _, v in sorted(candidates, reverse=True)[:3]],
                      reason="관측 근거로 정렬한 점검 후보입니다. 점수는 원인 확률이 아닙니다.")
    elif not (observed - {"health_ok", "forecast_ok", "control_ok", "ai_ok", "stock_ok", "http_ok", "tcp_ok"}) and observed:
        result["reason"] = "이번 관측에 원인 분석이 필요한 이상 신호가 없습니다."
    return result


def predict(facts: Iterable[str]) -> dict:
    """모델 파일이 없어도 수집·복구 판정과 메모 기능에 영향을 주지 않는다."""
    try:
        model = _load()
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        model = None
    return _rank(facts, model)

def model_ready(*, reload=False):
    """운영자 요청 때만 캐시를 비우고 대표 표본으로 실제 추론까지 확인한다."""
    if reload:
        _load.cache_clear()
    return predict(["forecast_503","ai_refused"])["status"] == "ranked"
