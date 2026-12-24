"""고정된 2.0 커밋에서 만든 실습용 SQLite를 현재 앱으로 열고 복구와 권한을 확인한다.

저장소 루트에서 python -X utf8 tools/check_upgrade.py로 실행한다. 이전 Git 커밋이
로컬에 있어야 한다. 현재 DB 경로를 받지 않고 모든 파일은 시스템 임시 위치에 만든다.
재시작마다 새 프로세스에서 모듈을 읽어 앞 단계의 메모리와 모델 캐시가 남지 않게 한다.
"""
from pathlib import Path
import io, json, secrets, subprocess, sys, tempfile, zipfile

# 단계마다 동일한 코드를 사용하되 생성 단계에만 원본 2.0 모듈의 디렉터리를 넘긴다.
# subprocess 입력으로 전달한 무작위 자격 증명은 명령행과 로그에 노출하지 않는다.
COMMON = """
import json, sys, time
from pathlib import Path
stage,root=sys.argv[1:]
sys.path.insert(0,root)
import app.store
assert Path(app.store.__file__).resolve().parent.parent==Path(root)
from app.store import Ledger
from app.scenarios import catalog
from app.live import Monitor,Target
from app.auth import Accounts, Credentials, NewUser
from fastapi import HTTPException
pw=json.load(sys.stdin)
assert tuple(pw)==('admin','operator','viewer')
args={r:dict(username='test_'+r,password=p) for r,p in pw.items()}
c=catalog()
assert len(c)==6
path=Path.cwd()/'empty-to-upgrade.sqlite3'
assert path.exists()==(stage!='seed')
ledger=Ledger(path,c)
accounts=Accounts(ledger)
assert accounts.empty()==(stage=='seed')
def login(r):
    # 암호 해시의 보존뿐 아니라 재로그인한 사용자의 실효 권한도 비교한다.
    who=accounts.current(accounts.login(Credentials(**args[r]), 'local-fixture'))
    assert who.username=='test_'+r and who.role==r
    return who
if stage=='seed':
    accounts.add(Credentials(**args['admin']),code=accounts.setup_code)
    creator=login('admin')
    for r in ['operator','viewer']:
        accounts.add(NewUser(**args[r],role=r),actor=creator)
admin,op,view=[login(r) for r in pw]
assert len(accounts.listing(admin))==3
targets=[Target(name='Default',kind='http',url='http://127.0.0.1/one'),
         Target(name='Custom',kind='http',url='http://127.0.0.1/two',slow_ms=900)]
assert [t.slow_ms for t in targets]==[800,900]
m=Monitor(ledger,targets,5)
good=dict(kind='http',state='ok',code=200,error=None,slow=False,ms=30)
bad=dict(kind='http',state='fail',code=503,error='http_error',slow=False,ms=14)
def rows(sql):
    with ledger.connection() as db:
        return [dict(r) for r in db.execute(sql)]
def incidents():
    return rows('SELECT * FROM incidents ORDER BY id')
def tickets():
    return rows('SELECT * FROM tickets ORDER BY incident')
def check_all():
    # 계정과 사건만 남고 메모 작성자나 감사 이력이 누락되는 경우도 잡아낸다.
    assert rows('PRAGMA integrity_check')==[{'integrity_check':'ok'}]
    assert not rows('PRAGMA foreign_key_check')
    assert len(rows('SELECT * FROM notes'))==6
    for rid in c:
        state=ledger.history(rid)
        assert state['version']==1 and len(state['notes'])==1
        n=state['notes'][0]
        assert (n['frame'],n['action'],n['author'],n['body'])==(0,'memo','test_operator','기록 '+rid)
    assert len(rows("SELECT * FROM audit WHERE event='incident.ack' AND actor='test_operator'"))==1
    assert len(rows("SELECT * FROM audit WHERE event='note.memo' AND actor='test_operator'"))==6
"""

SEED = """
for rid in c:
    ledger.append(rid,0,0,'memo','기록 '+rid,actor=op)
# 503 한 번과 200 두 번을 합성한다. 외부 호출 없이 미복구 경보 두 건을 만든다.
for t in targets:
    m.record(t,bad,time.time()-50)
    m.record(t,good,time.time()-48)
    m.record(t,good,time.time()-46)
assert [i['id'] for i in incidents()]==[1,2]
m.ack(op,2)
assert [i['ack_by'] for i in incidents()]==[None,'test_operator']
check_all()
Path('expected.json').write_text(json.dumps(dict(
    targets=[t.key for t in targets],incidents=incidents(),notes=rows('SELECT * FROM notes ORDER BY run_id'),
    samples=rows('SELECT * FROM samples ORDER BY id'))),encoding='utf8')
print('PASS | 959b791 v2.0 | roles 3, operator notes 6, synthetic samples 6, incidents 2 (800/900 ms), ack 1')
"""

CURRENT = """
check_all()
expected=json.loads(Path('expected.json').read_text(encoding='utf8'))
assert expected['targets']==[t.legacy_key for t in targets]
assert targets[0].key==targets[0].legacy_key and targets[1].key!=targets[1].legacy_key
assert rows('SELECT * FROM notes ORDER BY run_id')==expected['notes']
# 2.0이 쓰던 지연 기준 포함 키만 변환하고, 측정 원문과 접수자가 바뀌지 않았는지 확인한다.
key_map={t.legacy_key:t.key for t in targets}
original=[dict(row,target=key_map[row['target']]) for row in expected['samples']]
assert rows('SELECT * FROM samples ORDER BY id LIMIT 6')==original
assert [i['id'] for i in incidents()]==[1,2]
for current,old in zip(incidents(),expected['incidents']):
    for key in ('id','opened','ack_by','ack_at'):
        assert old[key]==current[key]
    assert key_map[old['target']]==current['target']
assert len(tickets())==2
assert [t['owner'] for t in tickets()]==[None,op.username]
assert [t['status'] for t in tickets()]==['open','working']
for t,i in zip(tickets(),incidents()):
    assert t['incident']==i['id'] and t['target']==i['target']
    assert t['opened']==i['opened'] and t['recovered']==i['closed']
try:
    m.ack(view,1)
except HTTPException as exc:
    assert exc.status_code==403
else:
    raise AssertionError('viewer was incorrectly allowed to ack')
start=m.snapshot(internal=True)
assert len(start['incidents'])==2
assert all(t['stale'] and t['current']['state']=='unknown' for t in start['targets'])
assert all(e['closed'] is not None or e['streak']==0 for e in start['incidents'])
if stage=='migrate':
    assert [len(t['history']) for t in start['targets']]==[3,3]
    assert incidents()==[dict(row,target=key_map[row['target']]) for row in expected['incidents']]
    print('PASS | 3.0 | 6 original notes and 6 sample payloads identical; admin/operator/viewer login and viewer 403; open and working tickets linked')
elif stage=='recover':
    assert [len(t['history']) for t in start['targets']]==[5,5]
    assert [i['streak'] for i in incidents()]==[2,2]
elif stage=='reopen':
    assert [len(t['history']) for t in start['targets']]==[8,8]
    assert all(i['closed'] and i['streak']==3 for i in incidents())
    assert all(t['recovered'] for t in tickets())
    assert len(rows("SELECT * FROM ticket_events WHERE action='recovered'"))==2
    print('PASS | restart 2 | recovered incidents and tickets persisted, no duplicates, integrity and foreign keys valid')
# 프로세스 경계를 넘어 복구 횟수가 이어지면 정상 1회에서 조기에 종료되므로 매번 검사한다.
if stage in ('migrate','recover'):
    count=2 if stage=='migrate' else 3
    for step in range(1,count+1):
        time.sleep(.02)
        for t in targets:
            m.record(t,good,time.time())
        assert [i['streak'] for i in incidents()]==[step,step]
        assert all((i['closed'] is not None)==(step==3) for i in incidents())
        assert all((t['recovered'] is not None)==(step==3) for t in tickets())
    print('PASS | '+stage+' | '+str(count)+' fresh successful samples per incident, recovery only on third sample after restart')
"""

def main():
    """작업 트리를 전환하지 않고 검증할 이전 소스와 공개 실습 자료만 추출한다."""
    src=Path.cwd().resolve()
    rev=subprocess.check_output(['git','rev-parse','--short','HEAD'],text=True).strip()
    print('Current revision',rev,flush=True)
    raw=subprocess.check_output(['git','archive','--format=zip','959b79115915b4a7e7917a3ffed9748bda6a7eef','app','data'])
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            assert all((root/n).resolve().is_relative_to(root) for n in z.namelist())
            z.extractall(root)
        payload=json.dumps({role:secrets.token_urlsafe(24) for role in ('admin','operator','viewer')})
        for stage in ('seed','migrate','recover','reopen'):
            script=COMMON+(SEED if stage=='seed' else CURRENT)+'\nm.close()\n'
            subprocess.run([sys.executable,'-I','-B','-X','utf8','-c',script,stage,
                            str(root if stage=='seed' else src)],cwd=root,check=True,text=True,input=payload)

if __name__=='__main__':
    main()
