'use strict';
/* 관제 자료의 시각은 서버가 보낸 UTC epoch 초다. 시계 표시만 접속 PC의 현지 시간으로 바꾼다.
 * 모든 수집값은 textContent로 넣으며 대상 주소와 인증 토큰을 브라우저 저장소에 쓰지 않는다. */
const $ = id => document.getElementById(id);
const stateNames = {ok:'정상',warn:'주의',fail:'실패',unknown:'미확인',maintenance:'계획 점검'};
const roleNames = {viewer:'조회자',operator:'운영자',admin:'관리자'};
const errors = {timeout:'시간 초과',refused:'연결 거부',dns_failed:'DNS 실패',tls_failed:'TLS 실패',
  tcp_failed:'연결 실패',unavailable:'자료 없음',http_error:'기대값 불일치'};
const kubeErrors = {loading:'첫 관측 대기 중',missing_kubectl:'kubectl을 찾을 수 없음',forbidden:'조회 권한 없음',
  timeout:'응답 시간 초과',unavailable:'클러스터 조회 실패',stale:'기록 만료',invalid_response:'잘못된 응답',too_large:'응답 한도 초과'};
const sections = {overview:['LIVE MONITOR','실시간 관제'],kube:['WORKLOADS','Kubernetes'],accounts:['ACCESS','계정 및 권한']};
let session, tab, selected, resource, lastLive, lastKube, timer, serial=0;

// 노드 이름은 코드에서 정하며 사용자·리소스 이름을 HTML로 해석하지 않는다.
function el(tag,cls='',text='') {
  const node=document.createElement(tag);
  node.className=cls;
  node.textContent=text;
  return node;
}
// 화면의 표시 시간과 DB의 초 단위를 분리한다. 관측 전에는 시각을 만들지 않는다.
function stamp(at,full=false) {
  if (!at) return '—';
  const date=new Date(at*1000);
  return (full ? (date.getMonth()+1)+'/'+date.getDate()+' ' : '')+
    date.toLocaleTimeString('ko-KR',{hour12:false});
}
// 색상 외에 상태를 텍스트로도 알려 준다.
function pill(state,override) {
  return el('span','badge '+state,override || stateNames[state] || '미확인');
}
// 빈 문자열로 알림을 해제할 때 레이아웃 공간도 반납한다.
function notify(value='') {
  $('notice').textContent=value;
  $('notice').hidden=!value;
}
// 재로그인이 필요한 세션은 즉시 데이터를 감추고 로그인 경로로 이동한다.
async function api(path,body) {
  const options={cache:'no-store',signal:AbortSignal.timeout(10000)};
  if(body!==undefined) {
    options.method='POST';
    options.headers={'Content-Type':'application/json','X-Infra-CSRF':session.csrf};
    options.body=JSON.stringify(body);
  }
  const res=await fetch(path,options);
  if(res.status===401){document.body.hidden=true;location.replace('/login');throw new Error('로그인 필요');}
  const value=await res.json();
  if(!res.ok) throw new Error(value.detail || '요청을 완료하지 못했습니다.');
  return value;
}
// 실패한 연결을 0ms의 빠른 성공으로 보이지 않도록 막대를 분리하고 값은 응답이 있을 때만 비교한다.
function trend(history,mini=false) {
  const ns='http://www.w3.org/2000/svg', svg=document.createElementNS(ns,'svg');
  const w=mini?132:360,h=mini?30:92;
  svg.setAttribute('viewBox','0 0 '+w+' '+h);
  svg.setAttribute('role','img');
  svg.setAttribute('aria-label','최근 '+history.length+'회 점검의 지연과 결과');
  svg.classList.add('short');
  const limit=mini?20:60, rows=history.slice(-limit);
  const max=Math.max(1,...rows.filter(p=>p.state!=='fail').map(p=>p.ms));
  const unit=w/Math.max(rows.length,mini?12:24);
  rows.forEach((p,i)=>{
    const rect=document.createElementNS(ns,'rect');
    const height=p.state==='fail'? h : Math.max(3,Math.min(h,p.ms/max*(h-5)));
    const x=i*unit;
    for (const [name,value] of Object.entries({x:x+0.5,y:h-height,width:unit-1.2,height,rx:1.5,
      fill:({ok:'#268875',warn:'#ba7e10',fail:'#c44b38'})[p.state] || '#adbdbe'})) rect.setAttribute(name,value);
    const title=document.createElementNS(ns,'title');
    title.textContent=stamp(p.at)+' · '+stateNames[p.state]+' · '+p.ms+' ms';
    rect.append(title); svg.append(rect);
  });
  return svg;
}
// 수집기가 실행되는 컴퓨터의 자원 수치와 보조 설명을 한 카드에 묶는다.
function metric(title,value,info,percentage) {
  const box=el('section','metric'), line=el('div','flex');
  line.append(el('span','label',title),el('span','secondary',info));
  box.append(line,el('div','num',value));
  if(percentage!==undefined){
    const bar=el('div','meter'), fill=el('i');
    fill.style.width=(Number(percentage)||0)+'%';bar.append(fill);box.append(bar);
  }
  return box;
}
// 미접수 경보와 모든 열린 경보를 따로 센다. 자원 관측이 만료되면 0% 대신 대시로 표시한다.
function drawMetrics(data) {
  const active=data.incidents.filter(i=>i.closed===null).length;
  const summary=metric('열린 경보',active+'건',data.targets.length+'개 대상');
  summary.append(el('span','secondary','미접수 '+data.incidents.filter(i=>!i.closed&&!i.ack_at).length+'건'));
  $('metrics').replaceChildren(summary);
  for(const [key,label] of [['cpu','CPU'],['ram','메모리'],['disk','디스크']]){
    const v=data.host?.[key];
    $('metrics').append(metric(label,v==null?'—':v.toFixed(1)+'%',key==='disk'?'DB 저장 볼륨':'실행 호스트',v??0));
  }
}
// HTTP 응답이 있으면 실제 코드를 보존하고, 응답이 없는 경우에만 연결 실패 사유를 사용한다.
function measurement(p) {
  return p.code ? 'HTTP '+p.code : p.error?errors[p.error]:'TCP 연결';
}
// 사용자가 선택한 대상의 안정적인 키를 기준으로 차트와 진단을 함께 전환한다.
function drawTargets(data) {
  const list=$('targets'), head=el('div','probe probe-head');
  for(const name of ['서비스','상태','관측','최근 추이','소요 시간']) head.append(el('span','',name));
  const focused=document.activeElement?.dataset.target;
  list.replaceChildren(head);
  if(!data.targets.length) {
    list.replaceChildren(el('div','empty','시작할 때 --targets 옵션으로 확인할 서비스를 지정하세요.'));
    $('current-name').textContent='대상 미지정';$('cause').replaceChildren();
    return;
  }
  const current=data.targets.find(t=>t.key===selected) || data.targets.find(t=>t.current.state==='fail') || data.targets[0];
  selected=current.key;
  for(const t of data.targets){
    const row=el('button','probe'), title=el('div'), p=t.current;
    row.type='button';row.dataset.target=t.key;
    row.setAttribute('aria-pressed',String(t.key===selected));
    title.append(el('strong','',t.name),el('small','',t.kind.toUpperCase()+' · '+stamp(t.at)));
    row.append(title,pill(p.state,p.slow && p.state!=='maintenance'?stateNames[p.state]+' · 지연':null),el('span','',measurement(p)),trend(t.history,true),
      el('span','ms',p.ms==null?'—':p.ms+' ms'));
    row.onclick=()=>{selected=t.key; drawTargets(lastLive);};
    list.append(row);
    if(focused===t.key) row.focus({preventScroll:true});
  }
  const p=current.current;
  $('current-name').textContent=current.name;
  $('current-protocol').textContent=current.kind.toUpperCase();
  $('measured').replaceChildren(el('span','num',p.ms==null?'—':p.ms+' ms'),pill(p.state),el('span','secondary',measurement(p)));
  $('latency').replaceChildren(trend(current.history));
  $('timing').replaceChildren(el('span','',current.history.length+'회 · 빨강은 실패'),el('span','','지연 기준 '+current.slow_ms+' ms'));
  renderDiagnosis($('cause'),current.diagnosis);
}
// 접수는 서버 확인이 끝난 뒤 반영한다. 접수와 성공 3회에 따른 복구는 따로 표시한다.
function drawAlarms(data) {
  const events=data.incidents;
  $('total').textContent='대상별 최근 10건';
  const box=$('alarms');
  box.replaceChildren();
  if(!events.length)box.append(el('div','empty','등록된 서비스에 기록된 경보가 없습니다.'));
  for(const a of events) {
    const row=el('div','event'),body=el('div'),top=el('div','row');
    const label=a.closed?'복구':a.streak?'재검증 '+a.streak+'/3':a.ack_at?'접수':'미접수';
    top.append(pill(a.closed?'ok':a.streak?'warn':'fail',label),el('strong','',a.name));
    const when=stamp(a.opened,true)+(a.closed?' → '+stamp(a.closed,true):' 발생');
    body.append(top,el('small','secondary',when+(a.ack_by?' · '+a.ack_by+' 접수':'')));
    row.append(body);
    if(session.writable && !a.closed && !a.ack_at){
      const ack=el('button','','접수 확인');
      ack.onclick=async()=>{
        ack.disabled=true;
        try {await api('/api/incidents/'+a.id+'/ack',{});await refresh();}
        catch(e){notify(e.message);ack.disabled=false;}
      };
      row.append(ack);
    }
    box.append(row);
  }
}
// Pod와 Deployment 선택은 종류와 이름으로 구분하고 해당 행의 근거만 보여 준다.
function drawCluster(data) {
  const box=$('workloads'),top=$('cluster-info'),side=$('kube-ai');
  box.replaceChildren();top.replaceChildren();side.replaceChildren();
  if(!data.enabled) {
    box.append(el('h2','','Kubernetes 연결 꺼짐'),el('p','hint','읽기 전용 계정이 등록된 kubectl 컨텍스트와 네임스페이스를 시작 옵션으로 함께 지정하세요.'),
      el('code','','--kube-context reader --kube-namespace infrascope-demo'));
    return;
  }
  const line=el('div','row');
  line.append(pill(data.state),el('strong','',data.namespace),el('span','secondary',stamp(data.at,true)+' · 30초 주기'));
  top.append(line);
  if(data.error) {
    box.append(el('p','empty',kubeErrors[data.error] || '클러스터 자료 없음'));
    renderDiagnosis(side,data.diagnosis);
    return;
  }
  if(data.truncated)top.append(el('p','secondary','종류별로 우선순위가 높은 100개까지만 표시합니다.'));
  const rows=[];
  for(const [type,label] of [['pods','Pod'],['deployments','Deployment'],['services','Service']]){
    box.append(el('h2','',label+' · '+data.counts[type]));
    for(const item of data[type]){
      const row=el(item.diagnosis?'button':'div','resource');
      const text=el('div');
      let sub;
      if(type==='pods') sub=item.status+' · 준비 '+item.ready+'/'+item.total+' · 재시작 '+item.restarts+'회 '+item.reasons.join(' / ');
      else if(type==='deployments'){
        // 새 배포의 성공 여부와 지금 트래픽을 받을 수 있는 복제본 수를 구분한다.
        const phase={deadline:'배포 기한 초과',failed:'배포 실패',pending:'새 세대 관측 대기',
          deleting:'삭제 중',paused:'일시 정지',updating:'갱신 중',available:'배포 완료',scaled:'축소'};
        sub=phase[item.rollout]+' · 준비 '+item.ready+'/'+item.desired+' · 가용 '+item.available+' · 갱신 '+item.updated;
      }
      else sub=item.type+' · 포트 '+item.port_count+'개';
      text.append(el('strong','',item.name),el('small','',sub)); row.append(text);
      if(item.state)row.append(pill(item.state));
      if(item.diagnosis) {
        const key=type+'/'+item.name;
        row.dataset.resource=key;
        row.onclick=()=>{resource=key;drawCluster(lastKube);};
        rows.push({row,key,item});
      }
      box.append(row);
    }
  }
  const picked=rows.find(x=>x.key===resource)||rows.find(x=>x.item.state==='fail')||rows[0];
  if(picked){
    resource=picked.key;
    for(const r of rows)r.row.setAttribute('aria-pressed',String(r===picked));
    renderDiagnosis(side,picked.item.diagnosis);
    side.prepend(el('p','secondary',picked.item.name));
  } else side.append(el('p','secondary','분석할 워크로드가 없습니다.'));
}
// 관리자 화면에서도 실제 권한은 서버가 다시 검사한다. 계정 변경 중에는 자동 갱신하지 않는다.
function drawAdmin(users,log) {
  $('members').replaceChildren();
  $('register').hidden=session.read_only;
  for(const u of users){
    const row=el('div','account-row'), info=el('div'), fields=el('div','row');
    info.append(el('strong','',u.username),el('span','secondary',roleNames[u.role]+(u.active?' · 사용 중':' · 정지됨')));
    row.append(info);
    if(u.username!==session.username && session.writable) {
      const role=$('register').elements.role.cloneNode(true);role.value=u.role;
      role.setAttribute('aria-label',u.username+' 역할');
      const apply=el('button','','역할 적용'), toggle=el('button','',u.active?'사용 정지':'다시 활성화');
      const update=async(active,value)=>{
        if(!confirm(u.username+' 계정 설정을 변경하고 기존 세션을 종료할까요?'))return;
        // 목록에 보였던 값과 변경할 값을 모두 보낸다. 다른 창의 변경이 앞섰다면 서버가 409로 거절한다.
        try{
          await api('/api/admin/users/'+encodeURIComponent(u.username),{
            role:value,active,expected_role:u.role,expected_active:Boolean(u.active)
          });
          await refresh();
        }
        catch(e){notify(e.message);}
      };
      apply.onclick=()=>update(Boolean(u.active),role.value);
      toggle.onclick=()=>update(!u.active,u.role);
      fields.append(role,apply,toggle);row.append(fields);
    }
    $('members').append(row);
  }
  $('audit').replaceChildren();
  for(const event of log){
    const row=el('div','log');
    for(const v of [stamp(event.at,true),event.actor,event.event,event.subject])row.append(el('span','',v));
    $('audit').append(row);
  }
}
async function refresh(){
  // 페이지 전환 이전에 시작한 느린 응답으로 현재 화면을 덮어쓰지 않는다.
  clearTimeout(timer);
  const id=++serial;
  try{
    const data=await (tab==='accounts'?Promise.all([api('/api/admin/users'),api('/api/admin/audit')]):
      api(tab==='kube'?'/api/kubernetes':'/api/live'));
    if(id!==serial)return;
    notify();
    if(tab==='accounts')drawAdmin(...data);
    else if(tab==='kube'){lastKube=data;drawCluster(data);}
    else {
      $('ai-offline').hidden=data.model_ready;
      lastLive=data;
      drawMetrics(data); drawTargets(data); drawAlarms(data);
      $('sampling').textContent=data.interval+'초 주기 · '+data.targets.length+'개 대상';
    }
    $('stamp').textContent='갱신 '+stamp(Date.now()/1000);
  }catch(e){
    if(id!==serial)return;
    notify('새 자료를 가져오지 못했습니다. '+e.message);
    // 마지막 정상 화면이 계속 보이면 실제로 관측 중인 것으로 오해할 수 있다.
    $(tab).hidden=true;
    $('stamp').textContent='갱신 중단';
  }finally{
    if(id===serial) {
      if(!$('notice').textContent)$(tab).hidden=false;
      if(tab!=='accounts') timer=setTimeout(refresh,tab==='kube'?5000:2000);
    }
  }
}
// 계정 생성 중에는 폼 입력을 보존하고, 권한이 회수된 세션은 다음 확인 때 화면을 닫는다.
async function checkAdminSession(){
  if(tab!=='accounts')return;
  try{
    const next=await api('/api/session');
    if(!next.authenticated || next.csrf!==session.csrf || next.role!=='admin')location.reload();
  }catch(e){if(tab==='accounts')notify(e.message);}
}
// 주소의 탭 이름은 미리 정의한 범위에서만 선택하며 관리자 탭의 노출을 제한한다.
function route(){
  tab=location.hash.slice(1);
  if(!Object.hasOwn(sections,tab)||(tab==='accounts'&&session.role!=='admin'))tab='overview';
  for(const key of Object.keys(sections))$(key).hidden=key!==tab;
  for(const link of document.querySelectorAll('nav a')) {
    if(link.hash==='#'+tab)link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }
  [$('context').textContent,$('title').textContent]=sections[tab];
  refresh();
}
// 초기 세션을 확인한 뒤 이벤트를 한 번만 연결한다. 실제 쓰기 권한은 서버에서 검증한다.
async function start(){
  session=await api('/api/session');
  if(!session.authenticated){location.replace('/login');return;}
  $('profile').textContent=session.username+' · '+roleNames[session.role];
  $('profile').title='내 비밀번호 변경';
  $('ops-nav').hidden=session.role==='viewer';
  $('admin-nav').hidden=session.role!=='admin';
  $('logout').onclick=async()=>{try{await api('/api/logout',{});location.replace('/login');}catch(e){notify(e.message);}};
  $('profile').onclick=()=>$('settings').showModal();
  $('close').onclick=()=>$('settings').close();
  $('settings').onclose=()=>{$('password-form').reset();$('password-error').textContent='';};
  $('password-form').onsubmit=async event=>{
    event.preventDefault();
    try{await api('/api/password',Object.fromEntries(new FormData(event.currentTarget)));location.replace('/login');}
    catch(e){$('password-error').textContent=e.message;}
  };
  $('register').onsubmit=async event=>{
    event.preventDefault();
    const form=event.currentTarget;
    try{await api('/api/admin/users',Object.fromEntries(new FormData(form)));form.reset();await refresh();}
    catch(e){notify(e.message);}
  };
  $('model-reload').hidden=session.role!=='admin'||!session.writable;
  $('model-reload').onclick=async()=>{
    try{ await api('/api/admin/model/reload',{}); await refresh(); }
    catch(e){ notify(e.message); }
  };
  $('reload').onclick=refresh;
  window.addEventListener('hashchange',route);
  setInterval(checkAdminSession,15000);
  route();
}
start().catch(e=>notify(e.message));
