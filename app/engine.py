"""한 시점의 증거로 판단한 뒤 이전 기록만 이용해 장애 묶음과 복구를 계산한다.

뒤에서 복구될 사실을 앞 시점에 보여 주면 면접 실습에서 원인을 미리 알려 주게 된다.
그래서 관측을 한 번씩 순방향으로 처리하며 이전 판정을 수정하지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from .schema import Sample

# 업무별로 같은 증상이 계속될 때 경보를 다시 만들지 않는다.
# 이 값은 이번 교육용 프로젝트의 복구 정책이지 산업 표준이 아니다.
REQUIRED = 3
FUNCTIONS = ("api", "forecast", "stock", "ai")


def badge(state: str, value: str) -> dict:
    """화면의 색상만으로 상태를 해석할 필요가 없게 근거 문구도 준다."""
    return {"state": state, "value": value}


def http_status(code: int | None) -> dict:
    """성공·입력/인증 문제·서버 오류·미관측을 구분한다."""
    if code is None:
        return badge("unknown", "미점검")
    state = "ok" if code == 200 else "fail" if code >= 500 else "warn"
    return badge(state, f"HTTP {code}")


def measurements(s: Sample) -> dict:
    """기본 점검이 정상이어도 발주나 입출고의 성공으로 복사하지 않는다."""
    if s.stale or s.maintenance:
        key, text = ("unknown", "기록 만료") if s.stale else ("maintenance", "계획 점검")
        return {k: badge(key, text) for k in (*FUNCTIONS, "db")}
    db = badge("unknown", "별도 근거 없음")
    if s.db_failed:
        db = badge("fail", "연결 실패 확인")
    elif s.health == 200:
        # WmsCore의 /health는 AddDbContextCheck를 포함한다.
        db = badge("ok", "기본 연결 확인")
    stock = badge("unknown", "미점검")
    if s.stock:
        stock = badge("ok" if s.stock.matches else "fail", f"잔량 {s.stock.balance}개")
    ai = {
        "ok": ("ok", "응답 확인"), "refused": ("fail", "연결 거부"),
        "timeout": ("fail", "응답 지연 초과"), "error": ("fail", "호출 오류"),
        "unknown": ("unknown", "미점검"), "invalid": ("warn", "입력 확인"),
    }
    return dict(api=http_status(s.health), db=db, ai=badge(*ai[s.ai]),
                forecast=http_status(s.forecast), stock=stock)


def explain(s: Sample, nodes: dict) -> list[dict]:
    """진단에 사용한 사실과 해당 사실만으로 알 수 없는 범위를 함께 남긴다."""
    rows = []

    def add(key, name, note):
        rows.append({"name": name, "note": note, **nodes[key]})

    if s.stale or s.maintenance:
        add("api", "수집 상태", "이전 표본은 이번 점검의 성공 근거에서 제외합니다.")
        return rows
    add("api", "기본 점검", "응답에는 DB 연결 검사가 포함됩니다. 업무 요청의 성공은 별도로 확인합니다.")
    add("db", "데이터베이스", "독립 점검에서도 연결에 실패했습니다." if s.db_failed else
        "기본 점검에서 연결을 확인했습니다." if s.health == 200 else "기본 점검만으로 실패 원인을 정할 수 없습니다.")
    add("forecast", "발주 추천", {
        401: "점검 인증이 거절됐습니다. 업무 기능은 아직 미확인입니다.",
        403: "요청 계정의 권한을 확인해야 합니다.",
        422: "요청 형식과 품목의 출고 이력을 확인합니다.",
        503: "요청 실패를 확인했습니다. 코드만으로 원인을 특정할 수 없습니다.",
        200: "시험 품목의 추천 요청이 성공했습니다.",
        None: "이번 시점에 발주 요청을 측정하지 않았습니다.",
    }.get(s.forecast, "응답 코드와 업무 로그를 대조합니다."))
    add("ai", "예측 서비스", "별도 점검 결과입니다. 연결 실패는 서비스 종료를 입증하지 않습니다."
        if s.ai != "unknown" else "발주 응답만으로 서비스 상태를 추정하지 않습니다.")
    if s.control is not None:
        rows.append({"name": "비교 품목", **http_status(s.control), "note": "다른 품목으로 같은 기능을 호출한 결과입니다."})
    st = s.stock
    add("stock", "입출고", f"초기 0개 · 입고 {st.inbound}개 · 출하 {st.shipped}개 · 예상 {st.inbound-st.shipped}개 · 실제 {st.balance}개"
        if st else "입출고 시험을 수행하지 않아 정상 여부를 판단하지 않습니다.")
    return rows


@dataclass(frozen=True)
class Verdict:
    """진단 문구는 고정된 근거 규칙으로 선택한다. 보고서에 외부 임의 텍스트를 쓰지 않는다."""

    state: str
    label: str
    headline: str
    detail: str
    next: str


def classify(s: Sample, n: dict) -> Verdict:
    """우선순위가 높은 이상을 제목으로 고르고 동시에 관측한 다른 이상은 표에 보존한다."""
    if s.maintenance:
        return Verdict("maintenance", "계획 점검", "계획 점검 중", "경보를 새로 생성하지 않습니다. 열려 있는 장애는 유지합니다.", "점검이 끝나면 같은 기능을 다시 검사하세요.")
    if s.stale:
        return Verdict("unknown", "기록 만료", "측정 공백 · 현재 상태 미확인", "최근 값의 유효시간이 지났습니다. 수집 공백을 정상 복귀로 집계하지 않습니다.", "수집 주기와 마지막 전송 시각을 대조하세요.")
    if n["stock"]["state"] == "fail":
        return Verdict("fail", "수량 불일치", "입출고 후 실제 잔량이 다릅니다", "시험 품목의 예상 잔량과 DB에서 재조회한 수량이 일치하지 않습니다.", "중복 처리 여부와 해당 품목의 수불 원장을 확인하세요.")
    if s.db_failed:
        return Verdict("fail", "DB 점검 실패", "DB 연결 검사 실패", "독립 검사에서 DB 연결 실패를 확인했습니다. 연결이 필요한 업무를 우선 점검합니다.", "DB 연결 설정과 최근 변경을 확인하고 업무별로 재시험하세요.")
    if n["api"]["state"] == "fail":
        return Verdict("fail", "기본 점검 실패", "기본 점검에 실패했습니다", "DB와 애플리케이션 중 어느 경로에서 실패했는지 추가 증거가 필요합니다.", "애플리케이션 로그와 DB 연결 결과를 대조하세요.")
    if n["forecast"]["state"] == "fail":
        if n["ai"]["state"] == "fail":
            return Verdict("fail", "예측 연결 이상", "발주 추천 실패 · 예측 경로 이상", "발주 요청과 예측 경로 점검이 함께 실패했습니다. 예측 서비스가 중단됐는지는 미확정입니다.", "예측 서비스의 실행 상태와 주소, 호출 기록을 대조하세요.")
        return Verdict("fail", "추천 실패", "발주 추천 실패 · 원인 미확인", "발주 요청이 실패했습니다. 다른 업무의 중단이나 예측 서버의 장애를 확정할 근거는 부족합니다.", "같은 요청의 오류 기록과 예측 경로를 별도로 점검하세요.")
    if n["ai"]["state"] == "fail":
        return Verdict("fail", "예측 점검 실패", "예측 서비스 점검 실패", "예측 경로의 이상만 확인했습니다. 이번 발주 요청 결과는 별도 근거입니다.", "점검 경로와 실제 호출 경로가 같은지 확인하세요.")
    if s.forecast in (401, 403):
        return Verdict("warn", "점검 인증", "점검 계정의 인증·권한 확인", "요청이 인증 단계에서 거절됐습니다. 이 결과를 예측 서버 장애로 집계하지 않습니다.", "점검 계정을 재인증하고 동일한 요청을 다시 실행하세요.")
    if s.forecast == 422:
        return Verdict("warn", "입력 확인", "품목의 추천 입력 확인", "비교 품목은 성공했습니다. 이력 길이와 요청 형식을 확인합니다." if s.control == 200 else "422 응답만으로 입력의 어느 부분이 잘못됐는지 확정하지 않습니다.", "품목의 출고 이력과 예측 기간을 대조하세요.")
    if any(v["state"] == "warn" for v in n.values()):
        return Verdict("warn", "요청 확인", "요청 조건 확인 필요", "서버 장애와 구분해서 요청 및 점검 조건을 확인합니다.", "예상 응답과 실제 점검 내용을 대조하세요.")
    if s.health != 200 or s.forecast != 200:
        return Verdict("unknown", "근거 부족", "업무 상태를 판단할 근거 부족", "기본 점검과 업무 점검 중 일부 기록이 없습니다.", "누락된 점검 결과를 새로 수집하세요.")
    return Verdict("ok", "정상 확인", "기본 점검과 추천 요청 성공", "성공한 점검만 정상으로 표시합니다. 미점검 항목은 아래에 따로 남깁니다.", "다음 점검에서도 같은 품목으로 변화를 확인하세요.")


def replay(samples: list[Sample]) -> list[dict]:
    """시점별 판정을 고정한다. 새 실패가 겹치면 별개의 원인을 한 사건으로 단정하지 않는다.

    서로 다른 기능의 동시 실패는 하나의 대응 구간으로 묶되, 각 기능의 실패 이력을
    기억하고 그 모두가 3회 연속으로 성공해야 구간을 종료한다.
    """
    frames, required = [], set()
    group = successes = 0
    for s in samples:
        n = measurements(s)
        v = classify(s, n)
        failed = {key for key in FUNCTIONS if n[key]["state"] == "fail"}
        if n["db"]["state"] == "fail":
            failed.add("db")
        if failed and not required:
            group += 1
        required.update(failed)
        active = group if required else 0
        closed = False
        if required:
            # 미수집·인증 실패·점검 시간에는 직전 성공 횟수를 이어 가지 않는다.
            fresh = all(n[k]["state"] == "ok" for k in required)
            successes = successes + 1 if fresh and v.state == "ok" else 0
            if successes >= REQUIRED:
                closed = True
                v = Verdict("ok", "복구 확인", "영향 업무 재검증 완료", "기존에 실패했던 항목이 3회 연속으로 성공해 이 구간을 종료했습니다.", "재발 여부를 관찰하고 점검 근거를 인계하세요.")
            elif v.state == "ok":
                if not fresh:
                    v = Verdict("unknown", "재점검 필요", "이전 장애의 복구 미확인", "이전에 실패했던 항목 중 이번에 확인하지 못한 항목이 있습니다.", "이전에 실패한 업무를 다시 점검하세요.")
                else:
                    v = Verdict("checking", "복구 검증", f"복구 검증 중 · {successes}/{REQUIRED}회", "한 번의 정상 응답으로 기존 장애를 닫지 않습니다.", "같은 업무에서 새 성공 기록을 확인하세요.")
        frames.append({
            "t": s.t, **vars(v), "nodes": n, "evidence": explain(s, n),
            "streak": successes, "group": active, "closed": closed,
            "affected": sorted(required), "failed": sorted(failed),
        })
        if closed:
            required.clear()
            successes = 0
    return frames


def metrics(frames: list[dict]) -> dict:
    """표본의 첫 실패부터 복구 확정까지의 시간만 계산한다. 실제 장애 발생 시각은 추정하지 않는다."""
    groups = {}
    for f in frames:
        if f["group"]:
            row = groups.setdefault(f["group"], {"id": f["group"], "first_ms": f["t"], "elapsed_ms": None})
            if f["closed"]:
                row["elapsed_ms"] = f["t"] - row["first_ms"]
    return {"samples": len(frames), "groups": list(groups.values()),
            "failures": sum(f["state"] == "fail" for f in frames),
            "unknown": sum(f["state"] == "unknown" for f in frames)}
