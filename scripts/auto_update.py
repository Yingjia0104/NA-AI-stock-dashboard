#!/usr/bin/env python3
"""Prepared Mac launchd job. Not installed by this script.

Checks one new session, applies strict acceptance, stages an unaliased production
build, checks its bytes, and only then promotes. No scheduled task is enabled here.
"""
import argparse, datetime as dt, fcntl, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from urllib import request
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
ET=ZoneInfo('America/New_York')
DEPLOYMENT_CONFIG=ROOT/'data/private/deployment.json'
_deploy=json.loads(DEPLOYMENT_CONFIG.read_text()) if DEPLOYMENT_CONFIG.is_file() else {}
PROJECT=os.environ.get('AI_MARKET_VERCEL_PROJECT') or _deploy.get('project')
TEAM=os.environ.get('AI_MARKET_VERCEL_TEAM') or _deploy.get('team')
HOST=os.environ.get('AI_MARKET_VERCEL_HOST') or _deploy.get('host','ai-market-dashboard-yurichen.vercel.app')
PRIVATE=ROOT/'data/private'
STATE=PRIVATE/'automatic_state.json'
PUBLISHED=PRIVATE/'published_state.json'
PERIODS=4

def write_state(state):
    tmp=STATE.with_suffix('.tmp');tmp.write_text(json.dumps(state,ensure_ascii=False,indent=2));os.chmod(tmp,0o600);tmp.replace(STATE)
def decision(state,now,target):
    """Bound retry rate; target is the latest completed NYSE session."""
    info=state.get('targets',{}).get(target,{})
    if info.get('status')=='published':return 'already_published'
    if info.get('attemptDay')==now.date().isoformat() and info.get('attempts',0)>=PERIODS:return 'daily_limit'
    last=info.get('lastAttempt')
    if last and (now-dt.datetime.fromisoformat(last)).total_seconds()<7200:return 'cooldown'
    return 'run'
def latest_possible_weekday(now):
    day=now.date()-dt.timedelta(days=1)
    while day.weekday()>=5:day-=dt.timedelta(days=1)
    return day.isoformat()
def missing_sessions(body,previous,target,session,ticker='I:NDX'):
    if body.get('ticker')!=ticker or body.get('status') not in ('OK','DELAYED') or body.get('next_url') or not isinstance(body.get('results'),list):
        raise RuntimeError('Benchmark calendar unavailable or incomplete')
    days=[]
    for row in body['results']:
        day=session(row['t'])
        if previous<day<=target and dt.date.fromisoformat(day).weekday()<5:
            if day in days:raise RuntimeError('Duplicate benchmark session')
            days.append(day)
    days.sort()
    if not days or days[-1]!=target:raise RuntimeError('Latest benchmark session missing from calendar')
    return days
def run_checked(args,*,cwd=ROOT,env=None,timeout=3600):
    proc=subprocess.run(args,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=timeout)
    if proc.returncode:
        detail=''
        if len(args)>1 and args[1]=='scripts/incremental_snapshot.py':
            detail=(proc.stderr.strip().splitlines() or proc.stdout.strip().splitlines() or ['unknown failure'])[-1][:300]
            for key in ('MASSIVE_API_KEY','FMP_API_KEY'):
                value=(env or {}).get(key,'')
                if value:detail=detail.replace(value,'[REDACTED]')
        raise RuntimeError(Path(args[0]).name+' failed (exit '+str(proc.returncode)+')'+(': '+detail if detail else ''))
    return proc.stdout

def read_key():
    values={}
    for line in (PRIVATE/'credentials.env').read_text().splitlines():
        if '=' in line:
            k,v=line.split('=',1);k=k.strip();v=v.strip()
            if k in ('MASSIVE_API_KEY','FMP_API_KEY') and re.fullmatch(r'[A-Za-z0-9_-]+',v):values[k]=v
    if not values.get('MASSIVE_API_KEY'):raise RuntimeError('Massive credential missing or malformed')
    return values

def published_info(env):
    if not PROJECT or not TEAM:raise RuntimeError('Local Vercel project/team settings are missing')
    value=json.loads(run_checked(['vercel','inspect',HOST,'--json','--scope',TEAM],env=env,timeout=120))
    if value.get('name')!='ai-market-dashboard' or value.get('target')!='production' or value.get('readyState')!='READY' or not value.get('id'):
        raise RuntimeError('Production deployment identity or state could not be verified')
    return value

def sha(data):return hashlib.sha256(data).hexdigest()
def verify_files(host,expected):
    parsed=urlparse('https://'+host)
    if parsed.hostname!=host or not host.endswith('.vercel.app') or parsed.path:raise RuntimeError('Unexpected deployment host')
    for path,digest in expected.items():
        with request.urlopen('https://'+host+'/'+path,timeout=25) as resp:
            if resp.status!=200 or sha(resp.read())!=digest:raise RuntimeError('Deployed file failed integrity check: '+path)

def publish(date,env,secrets,existing_host=None):
    from verify_snapshot import review
    review(ROOT,date)
    clean_env=env.copy()
    for key in ('MASSIVE_API_KEY','FMP_API_KEY'):clean_env.pop(key,None)
    before=published_info(clean_env)
    baseline=json.loads(PUBLISHED.read_text()) if PUBLISHED.exists() else {}
    if baseline.get('deploymentId')!=before['id']:raise RuntimeError('Production changed or published baseline is not verified')
    data_path=ROOT/'data/snapshot.json';snapshot_hash=sha(data_path.read_bytes())
    run_checked(['npm','run','preview:build'],env=clean_env,timeout=300)
    if sha(data_path.read_bytes())!=snapshot_hash:raise RuntimeError('Snapshot changed during build')
    review(ROOT,date)
    with tempfile.TemporaryDirectory(prefix='market-publish-',dir=PRIVATE) as td:
        folder=Path(td);(folder/'app').mkdir()
        for dest,src in [('index.html','preview.html'),('preview.js','preview.js'),('app/globals.css','app/globals.css')]:
            content=(ROOT/src).read_bytes()
            if any(s.encode() in content for s in secrets if s):raise RuntimeError('Credential detected in deployment input')
            (folder/dest).write_bytes(content)
        expected={name:sha((folder/name).read_bytes()) for name in ('index.html','preview.js','app/globals.css')}
        raw_url=existing_host or run_checked(['vercel','deploy',str(folder),'--prod','--skip-domain','--project',PROJECT,'--scope',TEAM,'--yes'],cwd=folder,env=clean_env,timeout=900).strip()
        host=urlparse(raw_url if '://' in raw_url else 'https://'+raw_url).hostname or ''
        if not re.fullmatch(r'ai-market-dashboard-[a-z0-9-]+-yurichen\.vercel\.app',host):raise RuntimeError('Unexpected staging deployment hostname')
        staged=json.loads(run_checked(['vercel','inspect',host,'--json','--scope',TEAM],env=clean_env,timeout=120))
        if staged.get('name')!='ai-market-dashboard' or staged.get('target')!='production' or staged.get('readyState')!='READY' or not staged.get('id'):
            raise RuntimeError('Staged deployment identity or readiness failed')
        verify_files(host,expected)
        current=published_info(clean_env)
        if current['id']!=before['id']:raise RuntimeError('Production changed concurrently; promotion cancelled')
        try:
            run_checked(['vercel','promote',host,'--scope',TEAM,'--yes'],env=clean_env,timeout=300)
            for attempt in range(3):
                try:verify_files(HOST,expected);break
                except Exception:
                    if attempt==2:raise
                    time.sleep(5)
            after=published_info(clean_env)
            if after['id']!=staged['id']:raise RuntimeError('Production alias does not point to the verified deployment')
            temp=PUBLISHED.with_suffix('.tmp');temp.write_text(json.dumps({'asOf':date,'deploymentId':after['id']}));os.chmod(temp,0o600);temp.replace(PUBLISHED)
        except Exception as exc:
            observed=published_info(clean_env)['id']
            if observed==before['id']:
                raise RuntimeError('Promotion failed; prior production deployment remains active') from exc
            if observed!=staged['id']:
                raise RuntimeError('Production changed concurrently; automatic rollback stopped') from exc
            run_checked(['vercel','rollback',before['id'],'--scope',TEAM,'--yes'],env=clean_env,timeout=300)
            if published_info(clean_env)['id']!=before['id']:
                raise RuntimeError('Rollback requested but prior production deployment could not be verified') from exc
            raise RuntimeError('Production integrity failed; prior deployment restored') from exc
    return date

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--execute',action='store_true');args=parser.parse_args()
    if not args.execute:
        print('Preparation only: no API calls, launchd changes or deployment.');return
    PRIVATE.mkdir(parents=True,exist_ok=True);os.umask(0o077)
    with (PRIVATE/'automatic.lock').open('a+') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:print('Another update is in progress.');return
        state=json.loads(STATE.read_text()) if STATE.exists() else {'targets':{}}
        now=dt.datetime.now(ET)
        if not PUBLISHED.exists():raise RuntimeError('Published snapshot baseline has not been verified')
        existing=json.loads(PUBLISHED.read_text())['asOf']
        if existing>=latest_possible_weekday(now):print('No possible new trading session.');return
        keys=read_key();env=os.environ.copy();env.update(keys)
        env['PATH']='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
        os.environ.update(keys)
        import fetch_snapshot as collector
        from normalize_snapshot import session
        collector.ASOF=now.date().isoformat();collector.RAW=ROOT/'data/raw'/('_schedule_'+now.date().isoformat())
        # An early delayed response can still contain Friday's close. Refresh on
        # subsequent hourly checks, while sharing cached successes within the hour.
        response,_=collector.api('massive','previous_NDX_'+now.strftime('%H'),'/v2/aggs/ticker/I:NDX/prev',{'adjusted':'true'})
        rows=response.get('results',[]) if isinstance(response,dict) else []
        if response.get('ticker')!='I:NDX' or len(rows)!=1:raise RuntimeError('Latest completed benchmark session unavailable')
        target=session(rows[0]['t'])
        if target>=now.date().isoformat():raise RuntimeError('Latest benchmark is not yet a completed prior trading day')
        if target<=existing:print('No new trading session.');return
        verdict=decision(state,now,target)
        if verdict!='run':print('Update deferred:',verdict);return
        entry=state.setdefault('targets',{}).setdefault(target,{})
        today=now.date().isoformat()
        entry['attempts']=(entry.get('attempts',0) if entry.get('attemptDay')==today else 0)+1
        entry['attemptDay']=today;entry['lastAttempt']=now.isoformat();entry['status']='running';write_state(state)
        # The date is checked against the official benchmark before the cached response is reused.
        cached=ROOT/'data/raw'/target/'massive'/'previous_NDX.json';cached.parent.mkdir(parents=True,exist_ok=True)
        if not cached.exists():cached.write_text(json.dumps(response,ensure_ascii=False))
        try:
            first=(dt.date.fromisoformat(existing)+dt.timedelta(days=1)).isoformat()
            if first==target:
                pending=[target]
            else:
                from incremental_snapshot import archive_unready
                calendars=[];labels=[]
                for name in ('NDX','SOX'):
                    label='calendar_'+name+'_'+first+'_'+target;labels.append(label)
                    calendar,_=collector.api('massive',label,'/v2/aggs/ticker/I:'+name+'/range/1/day/'+first+'/'+target,{'adjusted':'true','sort':'asc','limit':5000})
                    try:calendars.append(missing_sessions(calendar,existing,target,session,'I:'+name))
                    except (KeyError,TypeError,ValueError,RuntimeError):
                        archive_unready(label);raise
                if calendars[0]!=calendars[1]:
                    for label in labels:archive_unready(label)
                    raise RuntimeError('Benchmark calendars disagree; retry when both are complete')
                pending=calendars[0]
            from verify_snapshot import review
            base=existing
            for day in pending:
                command=[sys.executable,'scripts/incremental_snapshot.py','--base',base,'--as-of',day]
                if day!=target:command.append('--historical')
                run_checked(command,env=env,timeout=3600)
                review(ROOT,day)
                base=day
            publish(target,env,list(keys.values()))
        except Exception as exc:
            entry['status']='failed';entry['reason']=str(exc);write_state(state)
            raise
        entry['status']='published';entry['reason']='';write_state(state)
        print('Published validated snapshot:',target)
if __name__=='__main__':main()
