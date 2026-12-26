#!/usr/bin/env python3
"""Build the local, auditable prior-session weights used by the sector overview."""
import argparse, json, sqlite3, math, os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SECTOR_PERIODS={'1D':1,'5D':5,'10D':10,'20D':20}
METHOD='massive-verified-archive-prior-close-v1'
def valid(x):
    return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) and x>0

def build_weights(root,date):
    norm=json.loads((root/'data/normalized/massive'/f'{date}.json').read_text())
    sessions=norm['sessions']
    if norm['asOf']!=date or norm['source']!='Massive' or sessions[-1]!=date or sessions!=sorted(set(sessions)):
        raise ValueError('Invalid sector calendar/provenance')
    days=sessions[-21:-1]
    weights={d:{} for d in days}
    db=root/'data/normalized/massive/cap-history.sqlite3'
    # Missing or busy history must not prevent the existing constituent update.
    # Never substitute current cap, price-times-shares, or an unverified cap.
    if db.is_file() and days:
        try:
            with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=10) as con:
                sql="""SELECT o.day,o.ticker,o.cap,o.path,o.retrieved
                  FROM observations o JOIN targets t USING(day,ticker)
                  WHERE o.identity_ok=1 AND o.cap>0 AND o.shares>0 AND t.close>0
                    AND abs(o.cap-o.shares*t.close)/(o.shares*t.close)<0.005
                    AND o.day>=? AND o.day<=?
                  ORDER BY o.retrieved,o.path"""
                for day,ticker,cap,path,retrieved in con.execute(sql,(days[0],days[-1])):
                    if day in weights and valid(cap):
                        weights[day][ticker]={'cap':cap,'path':path,'retrieved':retrieved}
        except sqlite3.Error:
            # A temporarily busy/unavailable database produces unavailable rows, not fabricated weights.
            weights={d:{} for d in days}
    return {'asOf':date,'method':METHOD,'days':days,'weights':weights}

def active_tickers(tickers, date):
    # CYBR is a known delisting, not an arbitrary missing quote.
    return list(dict.fromkeys(t for t in tickers if t!='CYBR' or date<'2026-02-11'))

def scopes(root,date):
    import re
    u=(root/'lib/universe.ts').read_text()
    group_pattern=r"group\('([^']+)','([^']+)','([^']+)'\)"
    sector_pattern=r"\{id:'([^']+)',name:'([^']+)',aggregate:(true|false),groups:\[(.*?)\]\}"
    groups={g:active_tickers(ts.split(),date) for g,n,ts in re.findall(group_pattern,u)}
    sectors={}
    for ident,name,aggregate,body in re.findall(sector_pattern,u,re.S):
        if aggregate=='true':
            sectors[ident]=active_tickers([t for g,n,ts in re.findall(group_pattern,body) for t in ts.split()],date)
    if not groups or not sectors: raise ValueError('No sector members found')
    return {'groups':groups,'sectors':sectors}

def verify(root,date,norm,snapshot):
    path=root/'data/private/sector-weights'/f'{date}.json'
    if not path.exists():
        if snapshot.get('sectorReturnMethod') is not None: raise ValueError('Missing sector weight provenance')
        return
    pack=json.loads(path.read_text())
    sessions=norm['sessions']
    if pack.get('asOf')!=date or pack.get('method')!=METHOD or pack.get('days')!=sessions[-21:-1] or snapshot.get('sectorReturnMethod')!=METHOD:
        raise ValueError('Sector weighting provenance mismatch')
    weights=pack['weights']
    # Independently verify every frozen cap against the original vendor response and its archived close.
    # The frozen artifact is private; nothing except calculated returns/method is published.
    db=root/'data/normalized/massive/cap-history.sqlite3'
    if any(weights.values()):
        with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=15) as con:
            for d,rows in weights.items():
                for t,record in rows.items():
                    row=con.execute("""SELECT o.cap,o.shares,t.close,o.identity_ok,o.retrieved
                        FROM observations o JOIN targets t USING(day,ticker)
                        WHERE o.day=? AND o.ticker=? AND o.path=?""",(d,t,record['path'])).fetchone()
                    if row is None or row[3]!=1 or row[4]!=record['retrieved'] or not all(valid(x) for x in row[:3]) or row[0]!=record['cap'] or abs(row[0]-row[1]*row[2])/(row[1]*row[2])>=0.005:
                        raise ValueError('Sector weight does not match archive: '+t+' '+d)
    prices={t:{p['date']:p.get('close') for p in hist} for t,hist in norm['histories'].items()}
    coverage={}
    for kind,values in scopes(root,date).items():
        coverage[kind]={}
        for key,members in values.items():
            observed=snapshot[kind][key]['returns']
            coverage[kind][key]=0
            for label,n in SECTOR_PERIODS.items():
                expected=None
                if len(sessions)>n and members:
                    daily=[]
                    for a,b in zip(sessions[-n-1:-1],sessions[-n:]):
                        terms=[]
                        for t in members:
                            cap=weights.get(a,{}).get(t,{}).get('cap')
                            p=prices.get(t,{}).get(a); c=prices.get(t,{}).get(b)
                            if not all(valid(x) for x in (cap,p,c)):break
                            terms.append((cap,c/p-1))
                        if len(terms)!=len(members):break
                        daily.append(sum(w*r for w,r in terms)/sum(w for w,r in terms))
                    if len(daily)==n:expected=math.prod(1+r for r in daily)-1
                actual=observed.get(label)
                if label not in observed or (expected is None and actual is not None) or (expected is not None and (not isinstance(actual,(int,float)) or isinstance(actual,bool) or not math.isfinite(actual) or abs(actual-expected)>1e-10)):
                    raise ValueError('Sector return mismatch: '+kind+' '+key+' '+label)
                if expected is not None:coverage[kind][key]+=1
    return coverage

def main():
    p=argparse.ArgumentParser();p.add_argument('date');a=p.parse_args()
    data=build_weights(ROOT,a.date)
    path=ROOT/'data/private/sector-weights'/f'{a.date}.json';path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,separators=(',',':')));os.chmod(tmp,0o600);tmp.replace(path)
    print(json.dumps(data,separators=(',',':')))
if __name__=='__main__':main()
