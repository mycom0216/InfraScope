"""실행 호스트 한 대의 관측값에서 급상승과 저장 공간 소진 추세를 계산한다.

원인 확정이나 자동 복구에 관여하지 않는 통계 모듈이다. 수집 공백, 시계 역전,
용량 변경을 지나 이어 붙인 시계열에서 자신 있게 결론을 내리지 않는 것이 핵심이다.
"""
from __future__ import annotations

import math
from statistics import median

# 아래 값은 이 프로젝트의 표시 정책이다. 장비별로 검증된 장애 임계치는 아니다.
HISTORY = 720
BASELINE = 60
MIN_PRIOR = 12
DISK_MIN_SECONDS = 300
DAY = 86_400
# 일반적인 퍼센트 표시에서는 0.1 단위 반올림이 계단 현상을 만들 수 있다.
# 예측에는 가능하면 반올림 전의 바이트 수를 사용한다.
METRICS = {"cpu": ("CPU", 15.0), "ram": ("메모리", 8.0)}


def number(value, upper: float = 100) -> float | None:
    """참·거짓, 결측치, 무한대, 범위 밖의 수를 정상 측정 0으로 바꾸지 않는다."""
    if type(value) not in (float, int) or not 0 <= value <= upper:
        return None
    return float(value) if math.isfinite(value) else None


def recent(series: list[dict], now: float) -> tuple[list[dict], float]:
    """최신 시각부터 거슬러 올라가며 같은 수집 구간에 속하는 점만 선택한다."""
    # 시간은 초 단위다. 동일 시각의 중복 저장은 마지막 항목 한 개로 센다.
    by_time = {}
    for point in series[-HISTORY:]:
        if not isinstance(point, dict):
            continue
        at = number(point.get("at"), 253402300799)
        if at is not None and at <= now:
            by_time[at] = point
    times = sorted(by_time)
    if len(times) < 2:
        # 100% 사용 중인 볼륨은 추세를 추정하지 않아도 즉시 표시할 수 있다.
        return ([by_time[times[0]]] if times and now - times[0] <= 12 else []), 0
    gaps = [end - start for start, end in zip(times, times[1:])]
    # 최근의 일반적인 간격은 중앙값으로 추정한다. 단 한 번의 긴 중단으로
    # 허용 공백이 늘어나지 않도록 평균 대신 중앙값을 사용한다.
    cadence = median(gaps[-BASELINE:])
    ttl = max(12, 3 * cadence)
    if now - times[-1] > ttl:
        return [], cadence
    start = 0
    for i in range(len(gaps) - 1, -1, -1):
        if gaps[i] > ttl:
            start = i + 1
            break
    return [by_time[t] for t in times[start:]], cadence


def anomaly(points: list[dict], key: str) -> dict:
    """현재 한 점을 제외한 과거 자료만 이용해 CPU 또는 메모리 급상승을 판정한다."""
    name, floor = METRICS[key]
    current = points[-1] if points else {}
    value = number(current.get(key))
    output = dict(metric=key, at=current.get("at"), value=value, state="unknown",
                  baseline=None, threshold=None, count=0,
                  summary=f"{name}의 최신 연속 측정이 부족합니다.")
    if value is None:
        return output

    previous = []
    # CPU만 누락된 시점은 CPU의 연속성만 끊고 독립적으로 관측한 메모리는 보존한다.
    for p in reversed(points[-BASELINE-1:-1]):
        old = number(p.get(key))
        if old is None:
            break
        previous.append(old)
    output["count"] = len(previous)
    if len(previous) < MIN_PRIOR:
        output["summary"] = f"{name} 과거 연속 표본 {len(previous)}/{MIN_PRIOR}개를 확보했습니다."
        return output

    center = median(previous)
    # 중앙절대편차(MAD)는 한두 번의 극단적인 값에 덜 민감하다.
    # 값이 일정해 MAD가 0일 때도 0.1%p 변화가 이상 신호가 되지 않도록 하한을 둔다.
    mad = median(abs(x - center) for x in previous)
    adaptive = center + max(floor, 3.5 * 1.4826 * mad)
    # 계속 높은 사용률이 새로운 정상으로 흡수되는 것을 막는다. 표시와 평가 모두
    # 같은 반올림 기준을 저장해야 추후 운영자 피드백으로 판정을 재현할 수 있다.
    threshold = round(min(95.0, adaptive), 2)
    flag = value >= threshold
    reason = "고사용률" if flag and value >= 95 else "급상승" if flag else "기준 미만"
    output.update(state="warn" if flag else "ok", baseline=round(center, 2), threshold=threshold,
                  summary=(f"{name} {value:.2f}% · {reason} · 이전 {len(previous)}회 중앙값 "
                           f"{center:.2f}% · 경고 기준 {threshold:.2f}%"))
    return output


def _disk_point(point: dict) -> tuple[float | None, float | None]:
    """같은 구간에서 같은 단위로 계산한다. 바이트 일부만 있으면 비율을 추정하지 않는다."""
    if all(point.get(k) is None for k in ("disk_total", "disk_used", "disk_free")):
        return number(point.get("disk")), None
    total = number(point.get("disk_total"), 2**80)
    used = number(point.get("disk_used"), total or 0)
    if not total or used is None:
        return None, None
    if point.get("disk_free") is not None:
        # 예약된 파일 시스템 공간 때문에 전체 바이트 수와 일반 사용자가 실제로
        # 쓸 수 있는 용량이 다르다. 가용량이 제공되면 후자를 소진 기준으로 삼는다.
        free = number(point["disk_free"], total)
        if free is None or used + free > total or used + free <= 0:
            return None, None
        return used / (used + free) * 100, total
    return used / total * 100, total


def _even_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """모든 쌍의 기울기를 구하는 비용을 48점, 최대 1,128쌍으로 제한한다."""
    if len(points) <= 48:
        return points
    # 양 끝점을 모두 포함한다. 행 번호는 간격 선택에만 쓰고 계산은 실제 초 단위다.
    return [points[round(i * (len(points) - 1) / 47)] for i in range(48)]


def forecast(points: list[dict]) -> dict:
    """Theil–Sen 기울기를 활용해 같은 증가 추세가 지속될 때의 소진 시각을 추정한다."""
    out = dict(state="unknown", days=None, at=None, count=0, rate_per_day=None,
               summary="디스크의 최신 연속 측정이 부족합니다.")
    # 가장 최근 볼륨 크기와 측정 방식(바이트 또는 %)을 기준으로 자른다.
    # 과거에 공간 정리로 사용률이 0.5%p 이상 줄었다면 그 이전 증가 추세도 배제한다.
    rows = []
    current_size = None
    for point in reversed(points):
        percent, size = _disk_point(point)
        # 예약 공간을 반영한 측정과 전체 크기만 알려진 측정을 연결하지 않는다.
        size = (size, point.get("disk_free") is not None)
        if percent is None or (rows and (size != current_size or percent - rows[-1][1] >= 0.5)):
            break
        current_size = size
        rows.append((point["at"], percent))
    out["count"] = len(rows)
    if not rows:
        return out
    rows.reverse()
    last_at, last = rows[-1]
    if last >= 100:
        out.update(state="warn", days=0.0, at=last_at, summary="측정된 디스크 사용률이 이미 100%입니다.")
        return out
    duration = last_at - rows[0][0]
    if len(rows) < 12 or duration < DISK_MIN_SECONDS:
        out["summary"] = f"디스크 예측에 연속 12점 이상, 5분 이상이 필요합니다. 현재 {len(rows)}점, {int(duration)}초입니다."
        return out

    sample = _even_points(rows)
    slopes = [(b - a) / (t1 - t0) for i, (t0, a) in enumerate(sample) for t1, b in sample[i+1:]]
    # 한 번의 일시적인 점프나 주기적 등락을 지속적 증가로 간주하지 않는다.
    # 한쪽의 급증 직후 평탄해진 구간도 별도로 확인한다.
    slope = median(slopes)
    mid = len(sample) // 2
    recent_gain = median(p for _, p in sample[-3:]) - median(p for _, p in sample[mid-1:mid+2])
    if (slope <= 0 or not math.isfinite(slope * DAY) or recent_gain <= 0 or
            sum(rate > 0 for rate in slopes) < len(slopes) * 0.7):
        out["summary"] = "지속적인 디스크 증가 추세가 뚜렷하지 않아 소진 시각을 보류합니다."
        return out
    expected = (100 - last) / slope
    # 짧은 관측으로 수년 뒤의 날짜를 만들지 않는다. 매우 먼 예측은 시각을 비워 둔다.
    if expected > min(365 * DAY, 96 * duration) or last_at + expected > 253402300799:
        out["summary"] = "소진 예상 시점이 관측 기간에 비해 너무 멀어 장기 자료가 더 필요합니다."
        return out
    daily = slope * DAY
    # 하루를 기준으로 단위를 환산한 예상치다. 직접 관측한 일일 증가량과 구별한다.
    out.update(state="warn" if expected <= 7 * DAY else "ok",
               days=round(expected / DAY, 6), at=last_at + expected, rate_per_day=round(daily, 5),
               summary=(f"증가 추세가 유지되면 약 {max(1, round(expected / 60)):,}분 뒤 소진 예상 "
                        f"· 현재 {last:.2f}% · 일 환산 +{daily:.3f}%p"))
    return out


def _scores(key: str, title: str, items: list[tuple[float, float, bool]]) -> dict:
    """같은 표본과 운영자 정답으로 하나의 판정기를 채점한다. 분모가 0이면 미측정이다."""
    tp = fp = tn = fn = 0
    for value, threshold, actual in items:
        predicted = value >= (threshold if key == "mad" else 90.0)
        if predicted and actual:
            tp += 1
        elif predicted:
            fp += 1
        elif actual:
            fn += 1
        else:
            tn += 1

    def ratio(a: int, b: int) -> float | None:
        """비율은 0~1이다. 화면에서 퍼센트로 바꿀 때 None과 0을 구분할 수 있다."""
        return round(a / b, 6) if b else None

    return dict(key=key, title=title, tp=tp, fp=fp, tn=tn, fn=fn,
                precision=ratio(tp, tp + fp), recall=ratio(tp, tp + fn),
                fpr=ratio(fp, fp + tn), accuracy=ratio(tp + tn, len(items)))


def compare(feedback: list[dict]) -> dict:
    """운영자가 정상 또는 이상으로 검토한 건만 두 정책에 똑같이 적용한다.

    실제 분석 시점의 경계값을 저장한 덕분에 이후의 측정이 과거 판정을 바꾸지 않는다.
    검토하지 않은 경고를 정상으로 대입하지 않고 누락 또는 형식 오류는 따로 센다.
    """
    valid = []
    for row in feedback:
        if not isinstance(row, dict) or row.get("metric") not in tuple(METRICS):
            continue
        value, threshold = number(row.get("value")), number(row.get("threshold"))
        if value is None or not threshold or type(row.get("actual")) is not bool:
            continue
        valid.append((value, threshold, row["actual"]))
    return dict(evaluated=len(valid), skipped=len(feedback) - len(valid), models=[
        _scores("mad", "이동 중앙값 + MAD", valid),
        _scores("fixed", "고정 90% 기준", valid),
    ])
