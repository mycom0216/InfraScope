'use strict';

/* 화면에 넣는 아이콘은 자체 정의한 선으로만 그린다. 서버가 준 설명문과
 * 작업자 메모는 아래 SVG 경로에 절대 끼워 넣지 않고 textContent로만 표시한다. */
const paths = {
  layers: 'M3 7l9-4 9 4-9 4z M3 12l9 4 9-4 M3 17l9 4 9-4',
  map: 'M9 4h6v5H9z M12 9v3 M5 15v-3h14v3 M2 15h6v5H2z M16 15h6v5h-6z',
  shield: 'M12 2l8 3v6c0 5-4 9-8 11-4-2-8-6-8-11V5z M8.5 11l2.5 2.5 4.5-4.5',
  pulse: 'M2 12h5l3-8 4 16 3-8h5',
  document: 'M5 3h9l5 5v13H5z M14 3v5h5 M9 12h6 M9 16h5',
  print: 'M6 9V3h12v6 M6 17H3V9h18v8h-3 M6 14h12v7H6z M17 11.5h1',
  note: 'M14 4H4v16h16V10 M9 15l.5-3.5L18 3l3 3-8.5 8.5z',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2',
  history: 'M3 10a9 9 0 1 1 2 8 M3 5v5h5 M12 7v5l3 2',
  monitor: 'M3 4h18v13H3z M12 17v3 M8 20h8 M6 11h3l1.5-3 3 6 1.5-3h3',
  database: 'M4 6a8 3.5 0 1 0 16 0 8 3.5 0 1 0-16 0 M4 6v12a8 3.5 0 0 0 16 0V6 M4 12a8 3.5 0 0 0 16 0',
  box: 'M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10 M7.5 4.5l9 5',
  forecast: 'M3 4v16h18 M6 15l5-6 4 3 5-7 M15 5h5v5',
  chip: 'M5 5h14v14H5z M9 9h6v6H9z M9 2v3 M15 2v3 M2 9h3 M2 15h3 M19 9h3 M19 15h3 M9 19v3 M15 19v3',
  server: 'M4 4h16v6H4z M4 14h16v6H4z M7 7h.5 M7 17h.5 M16 7h1 M16 17h1',
  ok: 'M5 12l5 5L19 7',
  x: 'M6 6l12 12 M18 6 6 18',
  warning: 'M12 3L2 21h20z M12 9v5 M12 17v.5',
  help: 'M8 8a4 4 0 1 1 6 3.5l-2 1.4V15 M12 19v.5',
  block: 'M3 12h18',
  restart: 'M6 5a9 9 0 1 1-3 8 M2 3v6h6',
  prev: 'M7 5v14 M18 5l-8 7 8 7z',
  next: 'M17 5v14 M6 5l8 7-8 7z',
  play: 'M6 4l13 8-13 8z',
  pause: 'M8 5v14 M16 5v14',
  down: 'M6 9l6 6 6-6',
  arrow: 'M4 12h16 M14 6l6 6-6 6',
  checkList: 'M9 6h11 M9 12h11 M9 18h11 M3 6l1 1 2-2 M3 12l1 1 2-2 M3 18l1 1 2-2',
  save: 'M4 3h13l3 3v15H4z M8 3v6h8V3 M8 21v-8h8v8',
  external: 'M12 5H4v15h15v-7 M14 3h7v7 M21 3L10 14',
  info: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0 M12 11v5 M12 8v.1',
};

const $ = (query, node = document) => node.querySelector(query);

/** HTML의 동적 문구와 아이콘은 개별 노드로 만든다. */
function tag(name, className, text) {
  const el = document.createElement(name);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

/** 경로 데이터와 viewBox는 스크립트 내부 값만 사용한다. */
function svg(name, attributes) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', name);
  for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
  return el;
}

function icon(name) {
  const image = svg('svg', {viewBox: '0 0 24 24', class: 'icon', 'aria-hidden': 'true'});
  image.append(svg('path', {d: paths[name] || paths.info}));
  return image;
}

for (const el of document.querySelectorAll('[data-icon]')) {
  el.replaceChildren(icon(el.dataset.icon));
}

// 상태의 의미는 백엔드의 판정이 결정한다. 브라우저는 성공 횟수나
// 관측값에 따라 상태를 재해석하지 않고 표기와 접근성만 일관되게 유지한다.
const states = {
  ok: ['정상', 'ok'],
  fail: ['장애', 'x'],
  warn: ['주의', 'warning'],
  unknown: ['미확인', 'help'],
  checking: ['확인 중', 'clock'],
  maintenance: ['정비 중', 'block'],
};
const sources = {
  demo: '가상 시나리오',
  'wms-stub': '실습 기록 · 모의 AI',
  'wms-live': '실습 기록 · AI 연동',
};
const actions = {memo:'메모', ack:'접수 확인', handover:'인수인계'};
const labels = {
  api: ['WmsCore API', 'server', '기본 상태 점검만으로 각 업무의 성공을 보장할 수 없습니다.'],
  stock: ['재고 입출고', 'box', 'DB에 입고·주문·출하 결과와 최종 수량을 확인합니다.'],
  forecast: ['발주 추천', 'forecast', '출고 이력과 재고를 읽은 뒤 AI 서비스에 예측을 요청합니다.'],
  db: ['재고 DB', 'database', '재고 입출고와 발주 추천이 함께 사용하는 저장소입니다.'],
  ai: ['예측 서비스', 'chip', '발주 추천이 호출하는 AI입니다. 다른 업무는 별도 점검이 필요합니다.'],
};

// catalog에는 읽기·쓰기 권한과 현재 브라우저용 CSRF 토큰이 있다.
// 토큰 및 메모 초안은 URL, 로그, 브라우저의 영속 저장소에 남기지 않는다.
let catalog;
let run;
let cursor = 0;
let timer = null;
let saving = false;
let selected = null;
const drafts = new Map();
const nodes = new Map();

function statusBadge(state) {
  const [label, symbol] = states[state] || states.unknown;
  const badge = tag('span', 'badge');
  badge.dataset.state = state;
  badge.append(icon(symbol), label);
  return badge;
}

function elapsed(ms) {
  // 시간을 먼저 정수 밀리초로 나눠 부동소수점 오차가 표시되지 않게 한다.
  const hours = Math.floor(ms / 3600000);
  const minutes = Math.floor(ms / 60000) % 60;
  return (hours ? hours + '시간 ' : '') + (minutes ? minutes + '분 ' : '') + (ms % 60000) / 1000 + '초';
}

const timeFormat = new Intl.DateTimeFormat('ko-KR', {
  year: 'numeric', month:'2-digit', day:'2-digit',
  hour:'2-digit', minute:'2-digit', hourCycle:'h23', timeZone:'Asia/Seoul',
});

function formatTime(iso) {
  return iso ? timeFormat.format(new Date(iso)) + ' KST' : '';
}

/**
 * 서비스 구조는 WmsCore의 호출 관계를 사람이 검토해 적은 고정 도식이다.
 * 선은 의존 방향만 의미한다. 같은 시각의 오류를 공통 원인으로 단정하지 않는다.
 * 각 선 끝의 화살표는 세로 배치에서도 요청 대상을 향하도록 별도로 그린다.
 */
function drawEdges() {
  if (!run || $('#dashboard').hidden) return;
  const layer = $('#paths');
  const base = $('#map').getBoundingClientRect();
  const vertical = window.matchMedia('(max-width: 620px)').matches;
  const parts = [];
  const edges = [
    ['api', 'stock', .5, .5], ['api', 'forecast', .5, .5],
    ['stock', 'db', .5, .40], ['forecast', 'db', .30, .72], ['forecast', 'ai', .5, .5],
  ];
  for (const [from, to, outAt, inAt] of edges) {
    const a = nodes.get(from).getBoundingClientRect();
    const b = nodes.get(to).getBoundingClientRect();
    const x1 = a.left - base.left + a.width * (vertical ? outAt : 1);
    const y1 = a.top - base.top + a.height * (vertical ? 1 : outAt);
    const x2 = b.left - base.left + (vertical ? b.width * inAt : -3);
    const y2 = b.top - base.top + (vertical ? -3 : b.height * inAt);
    const bend = vertical ? (y2 - y1) * .56 : (x2 - x1) * .56;
    const curve = vertical
      ? [x1, y1 + bend, x2, y2 - bend, x2, y2]
      : [x1 + bend, y1, x2 - bend, y2, x2, y2];
    const group = svg('g', {
      class: to === selected || from === selected ? 'related' : '',
      'data-state': run.frames[cursor].nodes[to].state,
    });
    group.append(
      svg('path', {d: 'M' + x1 + ' ' + y1 + ' C' + curve.join(' '), class:'edge'}),
      svg('path', {d: 'M' + x2 + ' ' + y2 + (vertical ? ' l-4 -6h8z' : ' l-6 -4v8z'), class:'tip'}),
    );
    parts.push(group);
  }
  layer.replaceChildren(...parts);
}

// 노드를 한 번만 만들고 하위 문구만 바꾸면 재생 중에도 키보드 포커스가 유지된다.
for (const [id, [name, symbol]] of Object.entries(labels)) {
  const button = tag('button', 'node');
  button.type = 'button';
  button.dataset.node = id;
  button.setAttribute('aria-controls', 'selection');
  const heading = tag('span', 'node-label');
  heading.append(icon(symbol), name);
  button.append(heading, tag('span', 'node-value'), tag('span', 'node-status'));
  button.addEventListener('click', () => {
    selected = selected === id ? null : id;
    paintMap();
  });
  nodes.set(id, button);
  $('.nodes').append(button);
}

function paintMap() {
  const frame = run.frames[cursor];
  for (const [id, button] of nodes) {
    const item = frame.nodes[id];
    button.dataset.state = item.state;
    button.setAttribute('aria-pressed', String(selected === id));
    $('.node-status', button).replaceChildren(statusBadge(item.state));
    $('.node-value', button).textContent = item.value;
  }
  const foot = $('#selection');
  if (selected) {
    const [name, symbol, meaning] = labels[selected];
    foot.replaceChildren(icon(symbol), tag('strong', '', name), tag('span', '', meaning));
  } else {
    foot.replaceChildren(icon('info'), tag('span', '', '화살표는 호출 방향입니다. 항목을 선택하면 역할을 확인할 수 있습니다.'));
  }
  drawEdges();
}

// 확대/축소나 긴 관측값의 줄바꿈으로 도형의 크기가 달라져도 선을 다시 맞춘다.
const geometry = new ResizeObserver(drawEdges);
geometry.observe($('#map'));
for (const button of nodes.values()) geometry.observe(button);
window.addEventListener('resize', drawEdges);

function paintEvidence(frame) {
  const body = $('#rows');
  $('#evidence-count').textContent = frame.evidence.length + '건 · 선택 시점';
  body.replaceChildren();
  for (const item of frame.evidence) {
    const row = tag('tr');
    const key = tag('th', '', item.name);
    key.scope = 'row';
    const badge = tag('td');
    badge.append(statusBadge(item.state));
    row.append(key, tag('td', 'metric', item.value), badge, tag('td', 'explanation', item.note));
    body.append(row);
  }
  if (!body.rows.length) {
    const empty = tag('td', 'empty', '이 시점에 확인된 점검 근거가 없습니다.');
    empty.colSpan = 4;
    body.insertRow().append(empty);
  }
}

function paintVerdict(frame) {
  $('#verdict').dataset.state = frame.state;
  $('#status').replaceChildren(statusBadge(frame.state));
  $('#group').textContent = frame.group > 0
    ? '대응 구간 ' + String(frame.group).padStart(2, '0') + (frame.closed ? ' · 종료' : ' · 진행 중')
    : '열린 대응 구간 없음';
  $('#headline').textContent = frame.headline;
  $('#detail').textContent = frame.detail;
  $('#next').textContent = frame.next;
  $('#streak').textContent = frame.group > 0
    ? '복구 검증 · 연속 성공 ' + frame.streak + ' / 3회'
    : '복구 기준 · 영향 항목 3회 연속 성공';
}

// 일반 재생은 각 관측에 같은 읽기 시간을 준다. 실제 경과 시간은 각 지점에 따로 표시한다.
const tickLimit = 9;
let tickStart = -1;

function prepareTimeline() {
  // 외부 관측 파일은 최대 500개 시점을 담는다. 슬라이더는 전체 범위를 유지하고
  // 아래 버튼은 화면에 들어가는 수만큼만 묶어 10번째 이후에도 가로 스크롤을 막는다.
  tickStart = -1;
  $('.seek').style.setProperty('--count', Math.max(2, run.frames.length));
  $('#range').max = String(run.frames.length - 1);
  $('#range').disabled = run.frames.length === 1;
}

function renderTicks() {
  const ticks = $('#ticks');
  const first = Math.floor(cursor / tickLimit) * tickLimit;
  if (tickStart === first) return;
  tickStart = first;
  ticks.replaceChildren();
  run.frames.slice(first, first + tickLimit).forEach((frame, offset) => {
    const number = first + offset;
    const button = tag('button', 'tick');
    button.type = 'button';
    button.dataset.state = frame.state;
    button.dataset.index = String(number);
    const position = String(number + 1).padStart(2,'0');
    button.append(tag('span', 'tick-seq', position), tag('span', 'tick-name', frame.label));
    button.setAttribute('aria-label', position + ' ' + frame.label + ', ' + states[frame.state][0] + ', 경과 ' + elapsed(frame.t));
    button.title = frame.label + ' · ' + elapsed(frame.t);
    button.addEventListener('click', () => jump(number));
    ticks.append(button);
  });
}

/** 메모는 입력을 시작한 시점에 고정한다. 뒤로 이동해도 메모의 귀속 시점을 몰래 바꾸지 않는다. */
function paintTarget() {
  const at = drafts.get(run.id)?.frame ?? cursor;
  $('#target-step').textContent = '기록 대상 ' + (at + 1) + ' · ' + run.frames[at].label;
}

/** 현재 선택 시점은 분석, 표, 보고서가 함께 사용하는 유일한 위치다. */
function showFrame(index) {
  cursor = Math.max(0, Math.min(index, run.frames.length - 1));
  const frame = run.frames[cursor];
  $('#step').textContent = (cursor + 1) + ' / ' + run.frames.length;
  $('#elapsed').textContent = '경과 ' + elapsed(frame.t);
  $('#frame-name').textContent = frame.label;
  $('#range').value = String(cursor);
  $('#range').setAttribute('aria-valuetext', (cursor + 1) + ' ' + frame.label + ' 경과 ' + elapsed(frame.t));
  renderTicks();
  Array.from($('#ticks').children).forEach(button => {
    button.setAttribute('aria-pressed', String(Number(button.dataset.index) === cursor));
  });
  $('#back').disabled = cursor === 0;
  $('#forward').disabled = cursor === run.frames.length - 1;
  $('#play').disabled = run.frames.length === 1;
  for (const kind of ['customer', 'technical']) {
    const link = $('#' + kind);
    link.href = '/reports/' + encodeURIComponent(run.id) + '/' + kind + '?frame=' + cursor;
    link.title = frame.label + ' · ' + (kind === 'customer' ? '고객용' : '기술자용') + ' 보고서 새 창에서 열기';
  }
  paintMap();
  paintVerdict(frame);
  paintEvidence(frame);
  renderDiagnosis($('#replay-ai'),frame.diagnosis);
  paintTarget();
}

function pause() {
  if (timer !== null) clearInterval(timer);
  timer = null;
  $('#play').replaceChildren(icon('play'));
  $('#play').setAttribute('aria-label', '순서대로 재생');
}

function jump(index) {
  pause();
  showFrame(index);
}

$('#range').addEventListener('input', event => jump(Number(event.target.value)));
$('#back').addEventListener('click', () => jump(cursor - 1));
$('#forward').addEventListener('click', () => jump(cursor + 1));
$('#play').addEventListener('click', () => {
  if (timer !== null) return pause();
  if (cursor === run.frames.length - 1) showFrame(0);
  $('#play').replaceChildren(icon('pause'));
  $('#play').setAttribute('aria-label', '일시 정지');
  timer = setInterval(() => {
    showFrame(cursor + 1);
    if (cursor === run.frames.length - 1) pause();
  }, 2800);
});
document.addEventListener('visibilitychange', () => { if (document.hidden) pause(); });
$('.reports').addEventListener('click', pause);
$('#note-form').addEventListener('focusin', pause);


// 메모와 접수 기록은 관측값을 덮어쓰지 않는다. 모든 시점의 이력을 보되
// 각 메모가 어떤 시점에 남겨졌는지 버튼으로 표시하고 그 위치로 돌아간다.
function paintHistory() {
  const history = $('#history');
  history.replaceChildren();
  $('#note-count').textContent = run.notes.length + '건 · ' + (catalog.writable ? '전체 시점' : '읽기 전용');
  const sorted = [...run.notes].sort((a, b) => b.version - a.version);
  for (const note of sorted) {
    const row = tag('li');
    const meta = tag('div', 'history-meta');
    const link = tag('button', 'jump', actions[note.action] + ' · ' + (note.frame + 1) + '번 시점');
    link.type = 'button';
    link.addEventListener('click', () => {
      jump(note.frame);
      $('#range').focus({preventScroll:true});
      $('#timeline').scrollIntoView({block:'center'});
    });
    const stamp = tag('time', 'small', formatTime(note.at));
    stamp.dateTime = note.at;
    meta.append(link, tag('span','small',note.author||'legacy'), stamp);
    row.append(meta, tag('p','body-text', note.body));
    history.append(row);
  }
  if (!run.notes.length) history.append(tag('li', 'empty', '아직 작업 기록이 없습니다.'));
}

function message(text, error = false) {
  const el = $('.save-result');
  el.hidden = !text;
  el.classList.toggle('error', error);
  el.textContent = text;
}

function adjustSave() {
  $('#save').disabled = saving || !$('#note-body').value.trim() || !catalog.writable;
}

/** 여러 창이 동시에 기록할 수 있으므로 저장 중에는 입력값과 대상 실행을 고정한다. */
function lockForm(value) {
  saving = value;
  $('#run').disabled = value;
  $('#action').disabled = value;
  $('#note-body').disabled = value;
  $('#save').textContent = value ? '저장 중' : '저장';
  adjustSave();
}

function draftInput() {
  const previous = drafts.get(run.id);
  const body = $('#note-body').value;
  if (body.trim()) {
    drafts.set(run.id, {body, action:$('#action').value, frame:previous?.frame ?? cursor});
  } else {
    drafts.delete(run.id);
  }
  paintTarget();
  adjustSave();
  message('');
}
$('#note-body').addEventListener('input', draftInput);
$('#action').addEventListener('change', draftInput);

async function getJson(url) {
  const res = await fetch(url, {cache:'no-store'});
  if (res.status===401) location.replace('/login');
  if (!res.ok) throw new Error('HTTP ' + res.status);
  return res.json();
}

$('#note-form').addEventListener('submit', async event => {
  event.preventDefault();
  const draft = drafts.get(run.id);
  if (!draft || saving || !catalog.writable) return;
  pause();
  lockForm(true);
  const path = '/api/runs/' + encodeURIComponent(run.id);
  try {
    const res = await fetch(path + '/notes', {
      method:'POST',
      headers:{'Content-Type':'application/json', 'X-Infra-CSRF':catalog.csrf},
      body:JSON.stringify({...draft, body:draft.body.trim(), version:run.version}),
    });
    // 충돌 시 최신 기록을 다시 받아 보여 주되 사용자 동의 없이 재시도하지 않는다.
    if (res.status === 409) {
      const fresh = await getJson(path);
      run.notes = fresh.notes;
      run.version = fresh.version;
      paintHistory();
      message('다른 창의 새 기록을 불러왔습니다. 중복 여부를 확인한 뒤 다시 저장하세요.', true);
      return;
    }
    if (!res.ok) {
      const reason = (await res.json().catch(() => null))?.detail;
      message(typeof reason === 'string' ? reason : '저장 실패 · 기록 내용과 쓰기 권한을 확인하세요.', true);
      return;
    }
    const data = await res.json();
    run.notes = data.notes;
    run.version = data.version;
    drafts.delete(run.id);
    $('#note-body').value = '';
    paintTarget();
    paintHistory();
    message((draft.frame + 1) + '번 시점에 저장했습니다.');
  } catch {
    message('저장 결과를 확인하지 못했습니다. 연결과 최신 기록을 확인하세요.', true);
  } finally {
    lockForm(false);
  }
});

function setOptions() {
  const list = $('#run');
  list.replaceChildren();
  for (const item of catalog.runs) {
    const option = tag('option', '', item.title);
    option.value = item.id;
    list.append(option);
  }
  $('.run-selector').hidden = false;
}

function paintRun() {
  $('#run').value = run.id;
  $('#dashboard').hidden = false;
  $('.reports').hidden = false;
  $('#summary').textContent = run.summary;
  $('#source').textContent = run.imported ? '사용자 파일 · 출처 미검증' : (sources[run.source] || '출처 미확인');
  $('#source').dataset.kind = run.source;
  $('#captured').dateTime = run.captured_at || '';
  $('#captured').textContent = formatTime(run.captured_at);
  $('#note-form').hidden = !catalog.writable;
  $('#technical').hidden = $('#notes').hidden = !catalog.internal;
  document.querySelector('a[href="#notes"]').hidden = !catalog.internal;
  $('.lower').style.gridTemplateColumns = catalog.internal ? '' : '1fr';
  $('#note-body').value = drafts.get(run.id)?.body || '';
  $('#action').value = drafts.get(run.id)?.action || 'memo';
  selected = null;
  message('');
  adjustSave();
  paintHistory();
  prepareTimeline();
  showFrame(Number.isInteger(run.focus) ? run.focus : 0);
}

async function load(id) {
  pause();
  $('#loading').hidden = false;
  $('#problem').hidden = $('#dashboard').hidden = $('.reports').hidden = true;
  $('#run').disabled = true;
  try {
    if (!catalog) {
      catalog = await getJson('/api/catalog');
      setOptions();
    }
    const requested = id || catalog.runs[0]?.id;
    if (!requested) throw new Error('기록 없음');
    const next = await getJson('/api/runs/' + encodeURIComponent(requested));
    if (!next.frames?.length) throw new Error('관측 자료 없음');
    run = next;
    paintRun();
  } catch {
    $('#dashboard').hidden = $('.reports').hidden = true;
    $('#problem').hidden = false;
    $('#problem-text').textContent = '점검 기록을 열 수 없습니다. 서버 연결과 저장된 기록을 확인하세요.';
  } finally {
    $('#run').disabled = false;
    $('#loading').hidden = true;
  }
}
$('#run').addEventListener('change', event => load(event.target.value));
$('#retry').addEventListener('click', () => {
  const id = $('#run').value;
  catalog = null;
  load(id);
});

// 짧은 화면에서도 사용자가 방금 선택한 이동 위치를 표시한다.
function updateNav() {
  for (const link of document.querySelectorAll('nav a')) {
    if (link.hash === (location.hash === '#top' ? '#analysis' : location.hash || '#analysis')) {
      link.setAttribute('aria-current','location');
    } else link.removeAttribute('aria-current');
  }
}
window.addEventListener('hashchange', updateNav);
updateNav();
load();
