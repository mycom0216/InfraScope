"""기술 보고서와 외부 공유용 요약을 같은 시점에서 만든다. 두 문서는 공개 범위가 다르다."""
from __future__ import annotations

from html import escape
from .engine import metrics

STATE = {"ok":"정상", "warn":"확인 필요", "fail":"실패", "unknown":"미확인", "checking":"복구 검증", "maintenance":"계획 점검"}
LABEL = {"api":"기본 점검", "forecast":"발주 추천", "stock":"입출고", "db":"DB 연결", "ai":"예측 서비스"}
ACTIONS = {"memo":"메모", "ack":"접수 확인", "handover":"인수인계"}
SOURCE = {"wms-live":"로컬 실습 기록 · 실제 예측 서비스", "wms-stub":"로컬 실습 기록 · 모의 예측", "demo":"가상 시나리오"}
CSS = """
*{box-sizing:border-box}body{margin:0 auto;max-width:830px;padding:42px 5%;color:#183234;background:#fff;
font:15px/1.7 'Malgun Gothic',system-ui,sans-serif;word-break:keep-all;overflow-wrap:anywhere}
header{border-bottom:3px solid #215d54;padding-bottom:14px;letter-spacing:1px;font-weight:700}
small,footer{color:#47605e}h1{font-size:26px;letter-spacing:-1px;line-height:1.4;margin:20px 0 8px}
h2{font-size:17px;margin:22px 0 6px;break-after:avoid}section{background:#edf5f2;padding:14px 18px;margin-top:16px}
p{margin:6px 0}table{width:100%;border-collapse:collapse;text-align:left;font-size:14px}
th,td{padding:8px 4px;border-bottom:1px solid #cfdddb;vertical-align:top}
th{font-weight:600}tr{break-inside:avoid}.note{white-space:pre-wrap;margin:8px 0 14px}footer{margin-top:22px;font-size:13px}
button{float:right;cursor:pointer;border:1px solid #286456;background:white;padding:7px 12px;color:#124339;border-radius:7px}
@page{size:A4;margin:15mm}
@media print{body{padding:0;font-size:10pt;max-width:none}button{display:none}table{font-size:9pt}section{border:1px solid #c0d1cd;break-inside:avoid}}
"""


def public_summary(frame: dict) -> str:
    """고객용은 정해 둔 표현만 사용한다. 기록 ID, 요청 정보, 작업자 메모는 참조하지 않는다."""
    return {
        "ok":"표시된 업무의 점검 결과를 확인했습니다. 미확인 항목은 정상으로 간주하지 않습니다.",
        "fail":"일부 점검이 실패했습니다. 영향 범위는 아래 업무별 결과를 기준으로 확인해 주세요.",
        "unknown":"현재 상태를 판정할 자료가 충분하지 않습니다. 새로운 점검 결과가 필요합니다.",
        "maintenance":"계획된 점검이 진행 중입니다. 점검 종료 후 검증이 필요합니다.",
        "checking":"정상 응답을 확인했고 복구 여부를 재검증하고 있습니다.",
        "warn":"요청 조건을 확인해야 합니다. 전체 업무의 중단 여부는 확인되지 않았습니다.",
    }[frame["state"]]


def table(head, rows):
    """사용자 입력을 포함할 수 있는 표의 모든 셀을 일반 텍스트로 처리한다."""
    header = "".join(f"<th>{escape(s)}</th>" for s in head)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"


def render_report(run: dict, index: int, audience: str, notes: list[dict]) -> str:
    """회고 중 미래의 복구 결과나 다른 시점의 메모가 섞이지 않도록 조회 범위를 제한한다."""
    tech = audience == "technical"
    frames = run["frames"][:index+1]
    f = frames[-1]
    status = STATE[f["state"]]
    heading = "기술 점검 보고서" if tech else "고객용 업무 현황"
    description = f["headline"] if tech else public_summary(f)
    items = [(LABEL[k], STATE[f["nodes"][k]["state"]]) for k in ("forecast","stock")]
    result = table(["업무", "선택한 시점의 점검 결과"], items)
    details = ""
    if tech:
        stats = metrics(frames)
        rows = [(e["name"], e["value"], e["note"]) for e in f["evidence"]]
        history = [(f'+{x["t"]/1000:.3f}초', x["label"], STATE[x["state"]], x["group"] or "—") for x in frames]
        entries = "".join(
            f'<small>#{n["version"]} · {ACTIONS[n["action"]]} · {escape(n.get("author","legacy"))} · 시점 {n["frame"]+1} · {escape(n["at"])}</small>'
            f'<div class="note">{escape(n["body"])}</div>' for n in notes if n["frame"] <= index
        )
        entries = entries or "<p>이 시점까지 작성된 메모가 없습니다.</p>"
        durations = [f'구간 {g["id"]} · ' + ("진행 중" if g["elapsed_ms"] is None else f'{g["elapsed_ms"]/1000:.3f}초')
                     for g in stats["groups"]]
        details = f"""
        <h2>판정 근거</h2><p>{escape(f["detail"])}</p>{table(["대상","측정","해석"], rows)}
        <h2>다음 조치</h2><p>{escape(f["next"])}</p>
        <h2>시점별 점검 기록</h2>{table(["경과","사건","상태","구간"], history)}
        <p>관측 {len(frames)}회 · 실패 {stats["failures"]}회 · 미확인 {stats["unknown"]}회</p>
        <p>첫 실패 관측부터 복구 확인까지　{" / ".join(durations) or "해당 없음"}</p>
        <h2>내부 메모</h2>{entries}
        <small>기록 식별자 {escape(run["id"])} · SHA-256 {escape(run["digest"])}</small>"""
    timing = escape(run["captured_at"] or "가상 시간")
    # 외부에서 가져온 파일의 mode는 작성자의 선언이다. 실제 실행 증명으로 오인하지 않도록 표시한다.
    origin = "사용자 파일 · 출처 미검증" if run.get("imported") else SOURCE[run["source"]]
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>InfraScope · {heading}</title><style>{CSS}</style>
    <script src="/static/print.js" defer></script></head><body>
    <header><button type="button" id="print">인쇄 · PDF 저장</button>InfraScope</header>
    <h1>{heading} · {status}</h1><small>{origin} · {timing} · 시점 {index+1} · 경과 {f["t"]/1000:.3f}초</small>
    <section>{escape(description)}</section><h2>업무별 점검</h2>{result}{details}
    <footer>교육용 기록을 재생한 결과입니다. 현재 운영 상태나 실제 서비스 가용률을 나타내지 않습니다.</footer>
    </body></html>"""
