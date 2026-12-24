'use strict';
// AI 분석은 확정 원인을 써 주지 않는다. 각 후보를 지지한 관측과 다음 점검만 표시한다.
// 사용자나 수집기에서 온 값은 HTML 문자열로 해석하지 않는다.
function renderDiagnosis(host, data) {
  function el(tag,text,cls) {
    const out=document.createElement(tag);
    out.textContent=text;
    if (cls) out.className=cls;
    return out;
  }
  host.replaceChildren();
  if (!data) return;
  const head=el('div','','ai-head');
  head.append(el('strong','AI 원인 후보'),el('span',data.status==='ranked' ? data.model : '판단 보류'));
  host.append(head,el('p',data.reason,'ai-reason'));
  for(const c of data.candidates) {
    const item=el('div','','ai-row');
    const title=el('div','','ai-title');
    title.append(el('strong',c.title),el('span','순위 점수 '+c.score));
    const tags=el('div','','signals');
    // 다른 후보의 근거가 섞이지 않도록 같은 응답 안에서 연결된 식별자만 선택한다.
    for (const e of data.evidence.filter(e=>c.evidence_ids.includes(e.id))) {
      tags.append(el('span',e.id+' · '+e.label));
    }
    item.append(title,tags,el('p',c.next));
    host.append(item);
  }
}
