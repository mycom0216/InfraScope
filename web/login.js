'use strict';
// 등록 코드는 콘솔에서만 확인한다. URL·브라우저 저장소·로그에 쓰지 않는다.
const $ = x => document.getElementById(x);
let setup = false;
async function request(path, data) {
  const response = await fetch(path,data ? {
    method:'POST', headers:{'Content-Type':'application/json'},body:JSON.stringify(data)
  } : {cache:'no-store'});
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail);
  return result;
}
// 서버의 초기화 상태에 따라 동일한 화면을 관리자 등록 또는 기존 사용자 로그인에 쓴다.
async function init() {
  const status = await request('/api/session');
  if (status.authenticated) return location.replace('/');
  setup = status.setup;
  $('setup-field').hidden = $('hint').hidden = !setup;
  $('code').required = setup;
  $('password').autocomplete = setup ? 'new-password':'current-password';
  $('title').textContent = setup ? '첫 관리자 등록' : '로그인';
  $('instructions').textContent = setup ? '실행 창의 setup code를 입력하세요. 15분이 지나면 프로그램을 다시 시작하세요.' : '관제 서버에 등록된 계정으로 접속하세요.';
  $('submit').textContent = setup ? '관리자 등록 후 시작' : '로그인';
  $('submit').disabled = false;
}
// 초기 등록이 끝나면 같은 정보로 로그인하고 등록 코드를 재사용하지 않는다.
// 네트워크 오류가 난 경우 실제 서버 상태를 다시 확인하여 폼을 복원한다.
$('login').addEventListener('submit',async event=>{
  event.preventDefault();
  $('submit').disabled = true;
  $('notice').textContent = '';
  const user = {username:$('username').value,password:$('password').value};
  try {
    if (setup) {
      await request('/api/setup',{...user,code:$('code').value.trim()});
      setup=false;
    }
    await request('/api/login',user);
    location.replace('/');
  } catch(error) {
    $('notice').textContent=error.message;
    $('password').value='';
    await init().catch(()=>{ $('notice').textContent='서버 연결을 확인하세요.'; });
  }
});
init().catch(()=>{ $('notice').textContent='서버를 확인하고 새로고침하세요.'; });
