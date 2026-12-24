'use strict';
/* 운영센터는 관제용 현재값과 담당자가 남긴 기록을 병합하지 않는다.
 * 외부 수집 결과와 메모는 모두 textContent로만 출력한다. */
const $ = id => document.getElementById(id);
const labels={ok:'정상',fail:'실패',warn:'주의',unknown:'미확인',maintenance:'계획 점검',
  open:'미접수',working:'처리 중',done:'완료',archived:'보관',ack:'접수',recovered:'복구 확인',
  sent:'발송 성공',failed:'발송 실패',queued:'대기',cancelled:'취소',
  daily:'일간',weekly:'주간',monthly:'월간'};
let session, data, selected, reportData, revision=0, activeTab, taskSeq=0, resultSeq=0;

// 수집한 별칭과 담당자 메모를 HTML로 해석하지 않도록 한 곳에서 텍스트 노드를 만든다.
function el(tag,text='',cls=''){
  const node=document.createElement(tag);
  node.className=cls;node.textContent=text;return node;
}
function badge(state,label){
  return el('span',label||labels[state]||state,'badge '+state);
}
// 사람이 보는 시각은 브라우저 시간대, 보고서 기간의 날짜는 UTC 기준이다.
function stamp(seconds){
  return seconds?new Date(seconds*1000).toLocaleString('ko-KR',{hour12:false}):'—';
}
function day(seconds){
  return new Date(seconds*1000).toISOString().slice(0,10);
}
function line(title,sub=''){
  const box=el('div','','line');
  box.append(el('strong',title));
  if(sub)box.append(el('small',sub,'secondary'));
  return box;
}
function notice(text=''){
  $('notice').textContent=text;
  $('notice').hidden=!text;
}
// 모든 클릭·제출 경로의 네트워크 실패를 같은 위치에 표시한다.
function guarded(action){
  return async event=>{
    event?.preventDefault();
    try{notice();await action(event);}
    catch(error){notice(error.message||'작업을 완료하지 못했습니다.');}
  };
}
function button(title,action){
  const b=el('button',title); b.type='button'; b.onclick=guarded(action);return b;
}
// 본문이 있는 변경 요청에만 세션의 CSRF 토큰을 붙인다.
// 권한의 최종 검사는 서버의 공통 미들웨어와 쓰기 트랜잭션이 맡는다.
async function api(path,body){
  const options={cache:'no-store',signal:AbortSignal.timeout(12000)};
  if(body!==undefined){
    options.method='POST';
    options.headers={'Content-Type':'application/json','X-Infra-CSRF':session.csrf};
    options.body=JSON.stringify(body);
  }
  const response=await fetch(path,options);
  if(response.status===401){document.body.hidden=true;location.replace('/login');throw Error('로그인 필요');}
  const result=await response.json();
  if(!response.ok)throw Error(result.detail||'요청을 처리할 수 없습니다.');
  return result;
}
function metric(title,value,note){
  const cell=el('div','','metric');
  cell.append(el('span',title),el('div',value,'num'),el('small',note,'secondary'));
  return cell;
}
function stats(){
  // 서버가 제공한 최근 목록에서 집계한 값임을 보조 문구로 명시한다.
  const unfinished=data.tickets.filter(t=>!t.finished), total=data.nodes.length;
  const failing=data.nodes.filter(n=>n.state==='fail').length;
  const planned=data.nodes.filter(n=>n.state==='maintenance').length;
  $('stats').replaceChildren(
    metric('미완료 티켓',unfinished.length+'건','목록 '+data.tickets.length+'건 기준'),
    metric('관제 대상',total+'개','실패 '+failing+' · 미확인 '+data.nodes.filter(n=>n.state==='unknown').length),
    metric('계획 점검',planned+'건','예약 포함 '+data.windows.length+'건'),
    metric('알림 채널',data.channels.length+'개',data.channels.join(' · ')||'외부 발송 꺼짐'));
  $('stamp').textContent='조회 '+stamp(data.at);
  $('health').textContent=data.storage+'  ·  백그라운드 작업 오류 '+data.errors+'건  ·  최근 자동 백업 '+stamp(data.backup);
}
// 선택 순서가 바뀌면 늦게 도착한 이력은 폐기한다. 폼은 화면에 보인 기존 버전을 유지한다.
async function showTicket(ticket){
  const seq=++taskSeq;
  $('edit').hidden=true;
  selected=ticket;
  for(const b of $('queue').children)b.setAttribute('aria-pressed',String(b.dataset.id===String(ticket?.incident)));
  $('history').replaceChildren();
  if(!ticket){$('history').append(line('선택된 티켓이 없습니다.'));return;}
  const events=await api('/api/ops/tickets/'+ticket.incident);
  if(seq!==taskSeq)return;
  const head=line('#'+ticket.incident+' · '+ticket.name,
    ticket.recovered?'복구 '+stamp(ticket.recovered):ticket.managed?'복구 확인 전':'현재 구성에서 제외됨');
  $('history').append(head);
  for(const entry of events){
    $('history').append(line((labels[entry.action]||entry.action)+' · '+entry.detail,
      entry.actor+' · '+stamp(entry.at)));
  }
  const form=$('edit');
  if(ticket.finished||!session.writable)return;
  form.hidden=false;
  form.elements.severity.value=ticket.severity;
  const status=form.elements.status;
  status.querySelector('[value=done]').disabled=!ticket.recovered;
  status.querySelector('[value=archived]').disabled=ticket.managed||session.role!=='admin';
  status.value=!ticket.managed && session.role==='admin'?'archived':'working';
  form.elements.detail.value='';
}
// 필터가 바뀌면 현재 목록에 남은 선택을 유지한다. 빠졌다면 맨 앞 사건부터 확인한다.
async function tickets(){
  const queue=$('queue'), filter=$('filter').value;
  const rows=data.tickets.filter(t=>filter==='all'||(filter==='active'?!t.finished:t.finished));
  queue.replaceChildren();
  for(const t of rows){
    const b=button('',()=>showTicket(t));b.className='ticket';b.dataset.id=t.incident;
    const info=el('div');
    info.append(el('strong','#'+t.incident+' · '+t.name),el('small',t.summary+' · '+stamp(t.opened),'secondary'));
    b.append(badge(t.severity==='Critical'?'fail':t.severity==='Major'?'warn':'unknown',t.severity),info,
      badge(t.finished?'ok':t.recovered?'warn':'unknown',t.recovered&&!t.finished?'복구 · 확인 필요':labels[t.status]));
    queue.append(b);
  }
  if(!rows.length)queue.append(line('해당하는 티켓이 없습니다.'));
  $('channels').replaceChildren(...data.deliveries.map(d=>line(d.channel+' · '+labels[d.state]+' '+d.n+'건')));
  if(!data.deliveries.length)$('channels').append(line('예약된 전송이 없습니다.',
    data.channels.length?'장애 발생과 복구 시 각각 한 번씩 예약합니다.':'알림 채널은 실행기의 운영 설정 파일에서 지정합니다.'));
  await showTicket(rows.find(t=>t.incident===selected?.incident)||rows[0]);
}
// 운영자가 명시한 방향을 유지한다. 별칭을 토대로 새 의존 관계를 유추하지 않는다.
function network(){
  const nodes=new Map(data.nodes.map(n=>[n.name,n]));
  const endpoint=name=>{
    const card=el('div','','endpoint');
    card.append(el('strong',name),badge(nodes.get(name)?.state||'unknown'));return card;
  };
  $('edges').replaceChildren();$('nodes').replaceChildren();
  for(const [from,to] of data.edges){
    const pair=el('div','','edge'),arrow=el('div','','arrow');
    arrow.setAttribute('aria-label','호출 방향');
    pair.append(endpoint(from),arrow,endpoint(to));$('edges').append(pair);
  }
  if(!data.edges.length)$('edges').append(line('등록된 의존관계가 없습니다.','운영 설정 파일의 edges에 호출자와 의존 대상을 지정하세요.'));
  for(const n of nodes.values()){
    const card=el('div','','node panel'),head=el('div','','flex');
    head.append(el('h2',n.name),badge(n.state));card.append(head);
    card.append(line(n.kind.toUpperCase()+' · '+stamp(n.at),n.summary));
    for(const [k,v] of Object.entries(n.metrics)){
      const m=el('div','','flex');
      m.append(el('span',k,'secondary'),el('strong',typeof v==='number'?v.toLocaleString('ko-KR'):String(v)));
      card.append(m);
    }
    $('nodes').append(card);
  }
}
// 서버 시각은 초 단위 UTC다. 예약 입력은 브라우저의 현지 시간으로 해석한다.
function plans(){
  const form=$('schedule');
  form.hidden=!session.writable;
  form.elements.target.replaceChildren(...data.nodes.map(n=>new Option(n.name,n.key)));
  $('plans').replaceChildren();
  for(const w of data.windows){
    const row=line(w.name+' · '+w.reason,stamp(w.starts)+' ~ '+stamp(w.ends)+' · '+w.actor);
    if(session.writable)row.append(button('점검 취소',async()=>{
      if(!confirm('선택한 점검을 취소할까요?'))return;
      await api('/api/ops/maintenance/'+w.id+'/cancel',{});await refresh();
    }));
    $('plans').append(row);
  }
  if(!data.windows.length)$('plans').append(line('진행 중이거나 예정된 점검이 없습니다.'));
}
// 평가 분모가 없는 상태를 0%로 표현하면 실제 오탐이 한 건도 없다는 오해를 줄 수 있다.
function pct(v){return v==null?'—':(v*100).toFixed(1)+'%';}
// 사용자가 조회할 호스트를 바꿀 때 이전 요청이 늦게 도착해도 덮어쓰지 않는다.
// 검토 결과에는 관측 시각과 정상 여부만 보내고 판정 근거는 서버에서 다시 계산한다.
async function analysis(){
  const seq=++resultSeq, source=$('source').value;
  const args=new URLSearchParams({source,q:$('query').value.trim()});
  const out=await api('/api/ops/analysis?'+args);
  if(seq!==resultSeq)return;
  const list=$('series');
  list.replaceChildren(el('small','연속 표본 '+out.samples+'건','secondary'));
  for(const a of out.anomalies){
    const row=line(a.metric.toUpperCase()+' · '+labels[a.state],a.summary);
    if(session.writable && a.threshold!=null){
      for(const actual of [true,false]){
        row.append(button(actual?'이상으로 확인':'정상으로 확인',async()=>{
          await api('/api/ops/feedback',{source,metric:a.metric,at:a.at,actual});
          await analysis();notice('검토 결과를 저장했습니다.');
        }));
      }
    }
    list.append(row);
  }
  list.append(line('디스크 · '+labels[out.forecast.state],out.forecast.summary+(out.forecast.at!=null?' · 예상 시점 '+stamp(out.forecast.at):'')));
  const scores=out.comparison;
  $('scores').replaceChildren(el('h3','운영자 검토 '+scores.evaluated+'건'));
  for(const m of scores.models)$('scores').append(line(m.title,'정밀도 '+pct(m.precision)+' · 재현율 '+pct(m.recall)+' · 오탐률 '+pct(m.fpr)+' · 정확도 '+pct(m.accuracy)));
  $('logs').replaceChildren(...out.log_candidates.map(c=>line(c.title+' · '+c.count+'건',c.next)));
  if(!out.log_candidates.length)$('logs').append(line('분석 가능한 로그 신호가 없습니다.'));
  $('logs').prepend(el('small','전체 Syslog 송신원 · '+out.log_count+'건','secondary'));
  $('manual').replaceChildren(el('p',out.manual.answer));
  for(const c of out.manual.citations)$('manual').append(line(c.id+' · '+c.title,c.source));
  $('similar').replaceChildren(...out.similar.map(r=>line('#'+r.id+' · '+r.name+' · 유사도 '+r.score,r.summary)));
  if(!out.similar.length)$('similar').append(line('일치하는 장애 이력이 없습니다.'));
}
// 확정 보고서는 생성 당시의 기준과 값을 사용한다. 원본 JSON에는 내부 메모와 인증 정보가 없다.
async function report(){
  const seq=++resultSeq;
  const item=await api('/api/ops/report?'+$('period').value);
  if(seq!==resultSeq)return;
  reportData=item;
  const duration=n=>n==null?'—':n.toFixed(1)+'초';
  const board=$('report'), metrics=el('div','','metrics');
  metrics.append(metric('장애 발생',item.incidents+'건',labels[item.period]),
    metric('가용률 목표',item.goal+'%','표본 기준 SLA'),
    metric('MTTR',duration(item.mttr),item.recoveries+'건 복구'),
    metric('MTBF',duration(item.mtbf),item.gaps+'개 간격'));
  const rows=el('div');
  function row(values){
    const entry=el('div','','line sheet');
    entry.append(...values.map(v=>el('span',String(v))));rows.append(entry);
  }
  row(['대상','유효 표본','점검 / 미확인','가용률','목표']);
  for(const s of item.services)row([s.name,s.total,s.excluded+' / '+(s.unknown??'—'),s.availability==null?'—':s.availability.toFixed(3)+'%',
                                   s.met==null?'자료 없음':s.met?'달성':'미달']);
  if(!item.services.length)rows.append(line('기간 내 관측이 없습니다.'));
  board.replaceChildren(el('strong',day(item.start)+' ~ '+day(item.end-1)+' UTC'),metrics,rows);
}
// 탭 이동 도중 여러 응답이 돌아올 수 있다. 최신 요청만 전체 화면과 선택 목록을 바꾼다.
async function refresh(){
  const seq=++revision;
  const page=location.hash.slice(1);
  activeTab=['network','windows','analysis','reports'].includes(page)?page:'tickets';
  const next=await api('/api/ops');
  if(seq!==revision)return;
  data=next;stats();
  for(const panel of document.querySelectorAll('.workspace'))panel.hidden=panel.id!==activeTab;
  for(const link of document.querySelectorAll('#pages a')){
    if(link.hash==='#'+activeTab)link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }
  if(activeTab==='tickets')await tickets();
  if(activeTab==='network')network();
  if(activeTab==='windows')plans();
  if(activeTab==='analysis'){
    const source=$('source'), prior=source.value;
    source.replaceChildren(new Option('실행 호스트','host'),...data.nodes.filter(n=>n.kind==='agent').map(n=>new Option(n.name,n.key)));
    if(prior&&[...source.options].some(x=>x.value===prior))source.value=prior;
    await analysis();
  }
  if(activeTab==='reports'){
    const period=$('period'),before=period.value;
    period.replaceChildren(...['daily','weekly','monthly'].map(p=>new Option('현재 '+labels[p],'period='+p)),
      ...data.reports.map(r=>new Option(day(r.start)+' · '+labels[r.period]+' 확정','period='+r.period+'&start='+r.start)));
    if(before && [...period.options].some(x=>x.value===before))period.value=before;
    await report();
  }
}
// 세션을 먼저 확인한 뒤 폼을 연결한다. 편집 시 수신했던 버전을 함께 보내 동시 수정 충돌을 감지한다.
async function start(){
  session=await api('/api/session');
  if(!session.authenticated||session.role==='viewer'){location.replace('/');return;}
  $('profile').textContent=session.username+' · '+(session.role==='admin'?'관리자':'운영자');
  $('admin').hidden=session.role!=='admin';
  $('logout').onclick=guarded(async()=>{await api('/api/logout',{});location.replace('/login');});
  $('edit').onsubmit=guarded(async()=>{
    const values=Object.fromEntries(new FormData($('edit')));
    await api('/api/ops/tickets/'+selected.incident,{...values,version:selected.version});
    await refresh();
  });
  $('schedule').onsubmit=guarded(async()=>{
    const form=$('schedule'), values=Object.fromEntries(new FormData(form));
    for(const k of ['starts','ends'])values[k]=new Date(values[k]).getTime()/1000;
    await api('/api/ops/maintenance',values);form.reset();await refresh();
  });
  $('filter').onchange=guarded(tickets);
  $('period').onchange=guarded(report);
  $('source').onchange=$('ask').onsubmit=guarded(analysis);
  $('print').onclick=()=>window.print();
  $('download').onclick=()=>{
    if(!reportData)return;
    const link=el('a');
    link.href=URL.createObjectURL(new Blob([JSON.stringify(reportData,null,2)],{type:'application/json'}));
    link.download='InfraScope-'+reportData.period+'-'+day(reportData.start)+'.json';
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  };
  $('refresh').onclick=guarded(refresh);
  window.addEventListener('hashchange',guarded(refresh));
  // 입력 중 재조회로 사용자 초안이 지워지지 않게 지도만 정기 갱신한다.
  setInterval(guarded(async()=>{
    if(activeTab==='network'&&!document.hidden)await refresh();
    else {
      const current=await api('/api/session');
      if(!current.authenticated||current.csrf!==session.csrf)location.reload();
    }
  }),15000);
  await refresh();
}
guarded(start)();
