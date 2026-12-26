import datetime as dt,importlib.util,json,os,sys,tempfile
from pathlib import Path
from zoneinfo import ZoneInfo
project=Path(__file__).resolve().parents[1];sys.path.insert(0,str(project/'scripts'))
spec=importlib.util.spec_from_file_location('auto',project/'scripts/auto_update.py')
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
ET=ZoneInfo('America/New_York');now=dt.datetime(2026,12,8,0,5,tzinfo=ET)
assert now.astimezone(ZoneInfo('Asia/Shanghai')).hour==13
summer=dt.datetime(2026,7,8,0,5,tzinfo=ET)
assert summer.astimezone(ZoneInfo('Asia/Shanghai')).hour==12
assert a.latest_possible_weekday(dt.datetime(2026,12,7,0,5,tzinfo=ET))=='2026-12-04'
assert a.latest_possible_weekday(now)=='2026-12-07'
days={'ticker':'I:NDX','status':'OK','results':[{'t':'2026-12-07'},{'t':'2026-12-08'}]}
assert a.missing_sessions(days,'2026-12-04','2026-12-08',lambda x:x)==['2026-12-07','2026-12-08']
try:a.missing_sessions({**days,'results':days['results']*2},'2026-12-04','2026-12-08',lambda x:x)
except RuntimeError:pass
else:raise AssertionError('Duplicated calendar dates must fail')
assert a.decision({},now,'2026-12-07')=='run'
state={'targets':{'2026-12-07':{'attemptDay':'2026-12-08','attempts':4,'lastAttempt':(now-dt.timedelta(hours=3)).isoformat()}}}
assert a.decision(state,now,'2026-12-07')=='daily_limit'
assert a.decision(state,now+dt.timedelta(days=1),'2026-12-07')=='run'
state['targets']['2026-12-07']['attempts']=1;state['targets']['2026-12-07']['lastAttempt']=now.isoformat()
assert a.decision(state,now+dt.timedelta(hours=1),'2026-12-07')=='cooldown'
assert a.decision(state,now+dt.timedelta(hours=2),'2026-12-07')=='run'
import verify_snapshot as v
original_review=v.review;calls=[]
def deny(*args):raise ValueError('stale market cap')
def forbidden(*args,**kwargs):calls.append(args);raise AssertionError('No publish process should run')
v.review=deny;a.run_checked=forbidden
try:a.publish('2026-12-07',{},[])
except ValueError as e:assert 'stale market cap' in str(e)
else:raise AssertionError('Unverified snapshot must never publish')
assert not calls
v.review=original_review
print('OK: DST schedule, retry caps and acceptance-before-publication')
# Simulate the entire staging/promotion boundary. No real network or deploy calls.
with tempfile.TemporaryDirectory() as td:
    root=Path(td);private=root/'data/private';private.mkdir(parents=True);(root/'app').mkdir()
    a.ROOT=root;a.PRIVATE=private;a.PUBLISHED=private/'published_state.json'
    (root/'data/snapshot.json').write_text('{"asOf":"2026-12-07"}')
    (root/'preview.html').write_text('<main>fixture</main>');(root/'preview.js').write_text('fixture-js');(root/'app/globals.css').write_text('fixture-css')
    a.PUBLISHED.write_text(json.dumps({'asOf':'2026-12-04','deploymentId':'old'}));v.review=lambda *args:None
    a.time.sleep=lambda n:None
    steps=[];old={'id':'old'};new={'id':'new'};states=iter([old,old,new]);a.published_info=lambda env:next(states)
    def fake_run(args,**kwargs):
        steps.append(args)
        assert 'MASSIVE_API_KEY' not in kwargs.get('env',{})
        if args[:2]==['vercel','deploy']:
            stage=Path(args[2]);actual=sorted(str(p.relative_to(stage)) for p in stage.rglob('*') if p.is_file())
            assert actual==['app/globals.css','index.html','preview.js']
            return 'https://ai-market-dashboard-stage123-yurichen.vercel.app\n'
        if args[:2]==['vercel','inspect']:return json.dumps({'name':'ai-market-dashboard','target':'production','readyState':'READY','id':'new'})
        return ''
    a.run_checked=fake_run;verified=[];a.verify_files=lambda host,expected:verified.append(host)
    assert a.publish('2026-12-07',{'MASSIVE_API_KEY':'secret'},['secret'])=='2026-12-07'
    assert [x[:2] for x in steps]==[['npm','run'],['vercel','deploy'],['vercel','inspect'],['vercel','promote']]
    assert verified==['ai-market-dashboard-stage123-yurichen.vercel.app',a.HOST]
    assert json.loads(a.PUBLISHED.read_text())=={'asOf':'2026-12-07','deploymentId':'new'}
    # A concurrent production change aborts before promotion.
    a.PUBLISHED.write_text(json.dumps({'asOf':'2026-12-04','deploymentId':'old'}));steps.clear()
    states=iter([old,{'id':'other'}]);a.published_info=lambda env:next(states)
    try:a.publish('2026-12-07',{'MASSIVE_API_KEY':'secret'},['secret'])
    except RuntimeError as e:assert 'concurrently' in str(e)
    else:raise AssertionError('Concurrent production change must stop promotion')
    assert not any(x[:2]==['vercel','promote'] for x in steps)
    # If verification fails after promotion, restore the last checked deployment.
    steps.clear();states=iter([old,old,new,old]);a.published_info=lambda env:next(states)
    def failing_files(host,expected):
        if host==a.HOST:raise RuntimeError('integrity mismatch')
    a.verify_files=failing_files
    try:a.publish('2026-12-07',{'MASSIVE_API_KEY':'secret'},['secret'])
    except RuntimeError as e:assert 'prior deployment restored' in str(e)
    else:raise AssertionError('Failed production verification must roll back')
    assert any(x[:3]==['vercel','rollback','old'] for x in steps)
    assert json.loads(a.PUBLISHED.read_text())['deploymentId']=='old'
    # The promotion command may fail after switching the alias; verify and restore it.
    steps.clear();states=iter([old,old,new,old]);a.published_info=lambda env:next(states)
    a.verify_files=lambda host,expected:None
    def failed_promote(args,**kwargs):
        if args[:2]==['vercel','promote']:
            steps.append(args);raise RuntimeError('promotion command failed')
        return fake_run(args,**kwargs)
    a.run_checked=failed_promote
    try:a.publish('2026-12-07',{'MASSIVE_API_KEY':'secret'},['secret'])
    except RuntimeError as e:assert 'prior deployment restored' in str(e)
    else:raise AssertionError('A failed promotion that changed the alias must roll back')
    assert any(x[:3]==['vercel','rollback','old'] for x in steps)
v.review=original_review
print('OK: staged-file checks, concurrent-change stop and rollback safety')
