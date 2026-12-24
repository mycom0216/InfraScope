"""내장 대응 절차를 검색하고 근거 문장을 조합한다. 외부 API나 동적 명령을 사용하지 않는다.

시스템 로그는 고정된 분류를 입력받는다. 로그 원문, 사용자 질의나 임의의 작업
메모를 답변에 복사하지 않는다. 검색에 실패하면 빈 근거나 미확인을 그대로 표시한다.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import unicodedata

from .ai_series import number

MANUAL = Path(__file__).resolve().parents[1] / "data" / "knowledge" / "manual.json"
# 수집기가 반환하는 요약 분류와 조치 후보를 연결한다. 표준 출력, 로컬 파일,
# 서비스 로그를 직접 읽지 않는다. 여러 줄에 같은 사유가 있어도 카드는 한 건이다.
SIGNALS = {
    "http 401": ("AUTH", "인증 거절 응답", "계정 유효기간과 요청의 인증 절차를 확인하세요."),
    "http 403": ("AUTH", "접근 범위 제한", "요청 경로와 점검 계정의 허용 범위를 확인하세요."),
    "http 404": ("PATH", "요청 경로 불일치 가능성", "배포 경로와 상태 점검 주소를 대조하세요."),
    "http 429": ("LIMIT", "요청 빈도 제한", "중복 점검과 같은 시간대의 총 호출량을 확인하세요."),
    "http 500": ("SERVER", "서버 내부 오류 응답", "같은 시각의 업무별 오류와 변경 일정을 확인하세요."),
    "http 502": ("GATE", "게이트웨이 응답 오류", "상위 서비스와 게이트웨이의 응답 시각을 대조하세요."),
    "http 503": ("SERVER", "서비스 일시 불가 응답", "계획 점검과 상위 서비스의 독립 관측을 확인하세요."),
    "http 504": ("GATE", "상위 서비스 응답 지연", "같은 시각의 처리량과 응답 제한을 비교하세요."),
    "timeout": ("TIME", "시간 제한 초과", "경로별 응답 시간과 설정된 제한 시간을 비교하세요."),
    "connection refused": ("PORT", "연결 거부", "등록한 수신 포트와 서비스 기동 시각을 확인하세요."),
    "dns failed": ("DNS", "이름 해석 실패", "같은 호스트에서의 이름 해석 설정을 확인하세요."),
    "tls failed": ("TLS", "TLS 협상 실패", "인증서 대상 이름과 신뢰 경로를 검토하세요."),
    "disk full": ("DISK", "저장 공간 부족 신호", "오류 발생 볼륨의 잔여 공간과 증가량을 확인하세요."),
    "out of memory": ("RAM", "메모리 부족 신호", "종료 시점의 사용량과 할당 한도를 비교하세요."),
    "deadlock": ("DB", "교착 상태 신호", "공유 자원을 대기한 작업과 트랜잭션을 대조하세요."),
    "authentication failed": ("AUTH", "인증 실패", "계정 상태와 인증 유효기간을 확인하세요."),
}


def classify(logs: list[str]) -> list[dict]:
    """표준 분류에만 반응한다. 번호는 전달받은 배열의 1번부터 시작하는 위치다."""
    grouped = {}
    for line, text in enumerate(logs[:200], 1):
        if not isinstance(text, str) or len(text) > 160:
            continue
        # 예를 들어 "severity=3 disk full" 전체를 하나의 분류로 읽는다.
        # 자유 문장의 부정 표현이나 URL 안에 들어 있는 오류 단어를 원인으로 채택하지 않는다.
        marker = re.sub(r"^severity=[0-7]\s+", "", text.casefold().strip())
        if marker not in SIGNALS:
            continue
        source, title, action = SIGNALS[marker]
        if marker not in grouped:
            grouped[marker] = dict(key=marker.replace(" ", "_"), source=source,
                                   title=title, count=0, lines=[], next=action)
        row = grouped[marker]
        row["count"] += 1
        row["lines"].append(line)
    # 빈도는 원인 확률이나 심각도가 아니다. 같은 빈도면 첫 관측을 먼저 표시한다.
    return sorted(grouped.values(), key=lambda item: (-item["count"], item["lines"][0]))


# 매뉴얼 전체에서 반복되는 표현만으로 특정 조치를 권장하지 않도록 제외한다.
COMMON = frozenset("http api 서버 서비스 장애 상태 조치 발생 확인 오류 점검 대응 방법 알려줘 실패 정상 문제 어떻게 하나요".split())
_SUFFIX = re.compile(r"(.{2,}?)(?:에서는|에서|으로|이랑|에는|에도|할때|이|가|은|는|을|를|의|와|과|에|도|만|좀)$")
_PHRASES = {
    "시간 초과": "시간초과", "연결 거부": "연결거부", "인증 실패": "인증실패",
    "저장 공간": "저장공간", "수집 공백": "수집공백", "배치 불가": "배치불가",
    "갱신 중단": "갱신중단", "관제 공백": "관제공백", "네트워크 장비": "네트워크장비",
    "out of memory": "oom", "connection refused": "refused", "disk full": "disk",
}


def _words(text: str) -> list[str]:
    """한국어 조사와 영문 대소문자를 제한적으로 정규화한다. 외부 형태소 분석은 없다."""
    text = unicodedata.normalize("NFKC", text[:768]).casefold()
    for phrase, key in _PHRASES.items():
        text = text.replace(phrase, key)
    words = []
    for token in re.findall(r"[a-z][a-z0-9]*|[0-9]+|[가-힣]+", text):
        # '메모리', '디스크' 자체는 보존하고 '메모리를', '디스크가' 등을 정리한다.
        options = [token]
        match = _SUFFIX.fullmatch(token)
        if match:
            options.append(match.group(1))
        if token.startswith("http") and token[4:].isdigit():
            options.append(token[4:])
        words.extend(word for word in options if 2 <= len(word) <= 40 and word not in COMMON)
    return words


def _rank(query: set[str], corpus: list[list[str]]) -> list[tuple[float, int]]:
    """BM25로 후보의 단어 희소성·반복 횟수·길이를 반영하고 일치하지 않는 후보를 버린다."""
    if not query or not corpus:
        return []
    document_count = len(corpus)
    # 같은 문서 안의 중복 단어는 문서 빈도에서 한 번만 세어 희소성을 잃지 않게 한다.
    hits = Counter(word for words in corpus for word in set(words) & query)
    average_length = max(1, sum(map(len, corpus)) / document_count)
    scored = []
    for index, words in enumerate(corpus):
        counts = Counter(words)
        score = 0.0
        norm = 1.2 * (0.25 + 0.75 * len(words) / average_length)
        for key in sorted(counts.keys() & query):
            frequency = hits[key]
            idf = math.log1p((document_count - frequency + 0.5) / (frequency + 0.5))
            score += idf * counts[key] * 2.2 / (counts[key] + norm)
        if score > 0:
            scored.append((score, index))
    return sorted(scored, key=lambda pair: (-pair[0], pair[1]))


@lru_cache(maxsize=1)
def _library(path: Path) -> list[dict]:
    """배포에 포함된 매뉴얼만 한 번 읽는다. 사용자 요청으로 파일 위치를 바꿀 수 없다."""
    with path.open("rb") as stream:
        raw = stream.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise ValueError("manual size")
    doc = json.loads(raw.decode("utf-8"))
    articles = doc.get("articles") if isinstance(doc, dict) else None
    if not isinstance(articles, list) or not 1 <= len(articles) <= 100:
        raise ValueError("manual structure")
    ids = set()
    for article in articles:
        if not isinstance(article, dict) or any(
                not isinstance(article.get(k), str) or not 1 <= len(article[k].strip()) <= 500
                for k in ("id", "title", "terms", "check", "verify")):
            raise ValueError("manual section")
        if not re.fullmatch("[A-Z]{2,16}", article["id"]) or article["id"] in ids:
            raise ValueError("manual source")
        ids.add(article["id"])
    return articles


def answer(query: str, context: list[str]) -> dict:
    """수동 질의가 있으면 측정값보다 우선한다. 자동 추천은 관측된 분류에서만 출발한다."""
    try:
        entries = _library(MANUAL)
    except (OSError, ValueError, TypeError, RecursionError):
        return dict(status="abstain", answer="운영 매뉴얼을 읽을 수 없어 답변을 보류합니다.", citations=[])
    if query.strip():
        # 제목과 동의어에 직접적인 근거가 있을 때만 답한다. 일반 문장 속 흔한
        # 동사가 일치했다는 이유로 특정 장애를 제시하지 않는다.
        keywords = set(_words(query))
        corpus = [_words(entry["terms"] + " " + entry["title"]) for entry in entries]
        matches = _rank(keywords, corpus)
        picks = [entries[i] for score, i in matches[:2] if score >= matches[0][0] * 0.45]
    else:
        by_id = {entry["id"]: entry for entry in entries}
        picks = [by_id[key] for key in dict.fromkeys(context) if key in by_id][:2]
    if not picks:
        return dict(status="abstain", citations=[],
                    answer="직접 연결되는 항목이 없습니다. 증상, 응답 코드 또는 지표 이름을 입력하세요.")

    # 검색된 구절을 질문별로 조합하는 추출식 생성이다. 모델이 임의의 명령이나
    # 확인되지 않은 원인을 보태지 않도록 출처가 있는 두 필드만 문장에 사용할 수 있다.
    citations, parts = [], []
    for article in picks:
        source = article["id"]
        citations.append(dict(id=source, title=article["title"], source="data/knowledge/manual.json#" + source))
        parts.append(f"[{source}] {article['check']} {article['verify']}")
    intro = "검색한 매뉴얼의 점검 순서입니다." if query.strip() else "관측 신호와 관련된 점검 순서입니다."
    return dict(status="grounded", citations=citations, answer=intro + "\n" + "\n".join(parts))


def similar(incidents: list[dict], query: str, context: list[str]) -> list[dict]:
    """현재 팀의 시스템 생성 경보 요약만 사용한다. 내부 메모와 사용자 계정 필드는 읽지 않는다."""
    # id, name, summary는 운영 API가 제공한 숫자 ID, 공개 별칭과 시스템 요약이다.
    # 전체 DB 행을 반환하지 않아 추가된 티켓 필드나 내부 전달 사항이 함께 노출되지 않는다.
    items = []
    for row in incidents[:500]:
        if not isinstance(row, dict) or type(row.get("id")) is not int:
            continue
        if not isinstance(row.get("name"), str) or not isinstance(row.get("summary"), str):
            continue
        at = number(row.get("opened"), 253402300799)
        closed = number(row.get("closed"), 253402300799)
        if at is None or (row.get("closed") is not None and (closed is None or closed < at)):
            continue
        items.append(dict(id=row["id"], name=row["name"][:80], summary=row["summary"][:240],
                          opened=at, closed=closed))
    items.sort(key=lambda row: (row["opened"], row["id"]), reverse=True)
    if not items:
        return []
    if query.strip():
        words = set(_words(query))
    elif context:
        words = set(_words(" ".join(context)))
    else:
        # 입력이 없을 때만 가장 최근 사건을 기준으로 삼고 그 사건 자체는 후보에서 뺀다.
        reference = items.pop(0)
        words = set(_words(reference["name"] + " " + reference["summary"]))
    corpus = [_words(row["name"] + " " + row["summary"]) for row in items]
    matches = _rank(words, corpus)
    # 순위 점수는 검색 후보 안에서만 상대 비교한다. 같은 원인일 확률로 해석하지 않는다.
    return [dict(items[i], score=round(100 * score / matches[0][0], 1))
            for score, i in matches[:3]]
