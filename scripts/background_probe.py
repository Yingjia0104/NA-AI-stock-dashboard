#!/usr/bin/env python3
"""Report background access without disclosing credentials or account identifiers."""
import datetime as dt, json, os, re, subprocess, sys
from pathlib import Path
from urllib import request
from zoneinfo import ZoneInfo

root=Path(__file__).resolve().parents[1]
result={'credentialsReadable':os.access(root/'data/private/credentials.env',os.R_OK)}
env=os.environ.copy();env['PATH']='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
try:
    proc=subprocess.run(['/opt/homebrew/bin/vercel','whoami'],cwd=root,env=env,capture_output=True,text=True,timeout=30)
    result['vercelAuthenticated']=proc.returncode==0
except Exception:result['vercelAuthenticated']=False
try:
    with request.urlopen('https://ai-market-dashboard-yurichen.vercel.app/',timeout=30) as response:
        result['siteReachable']=response.status==200
except Exception:result['siteReachable']=False
try:
    for line in (root/'data/private/credentials.env').read_text().splitlines():
        if '=' in line:
            key,value=(x.strip() for x in line.split('=',1))
            if key=='MASSIVE_API_KEY' and re.fullmatch(r'[A-Za-z0-9_-]+',value):os.environ[key]=value
    sys.path.insert(0,str(root/'scripts'))
    import fetch_snapshot as collector
    now=dt.datetime.now(ZoneInfo('America/New_York'))
    collector.ASOF=now.date().isoformat();collector.RAW=root/'data/raw'/('_schedule_'+collector.ASOF)
    response,_=collector.api('massive','background_permission_probe','/v2/aggs/ticker/I:NDX/prev',{'adjusted':'true'})
    result['massiveAuthenticated']=response.get('ticker')=='I:NDX' and bool(response.get('results'))
except BaseException:result['massiveAuthenticated']=False
(root/'data/private/background-probe.json').write_text(json.dumps(result))
