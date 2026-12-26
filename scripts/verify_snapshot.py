#!/usr/bin/env python3
"""Fail-closed review of a locally generated snapshot. Never deploys or fetches data."""
import argparse, datetime as dt, json, math
from pathlib import Path
from normalize_snapshot import session, universe
from incremental_snapshot import INACTIVE, valid_number, cap_matches_close

ROOT=Path(__file__).resolve().parents[1]
PERIODS={'1D':1,'5D':5,'10D':10,'20D':20,'60D':60,'120D':120,'250D':250}
def read(path):
    if not path.is_file():raise ValueError(f'Missing input: {path.name}')
    return json.loads(path.read_text())
def same(a,b,tol=1e-8):
    if a is None or b is None:return a is None and b is None
    return isinstance(a,(int,float)) and not isinstance(a,bool) and math.isfinite(a) and abs(a-b)<=tol*max(1,abs(b))
def review(root,date):
    raw=root/'data/raw'/date/'massive'
    norm=read(root/'data/normalized/massive'/(date+'.json'))
    snapshot=read(root/'data/calculated/massive'/(date+'.json'))
    public=read(root/'data/snapshot.json')
    if snapshot!=public:raise ValueError('Public and reviewed calculated snapshots differ')
    if norm.get('asOf')!=date or snapshot.get('asOf')!=date or norm.get('source')!='Massive' or snapshot.get('source')!='Massive':raise ValueError('Snapshot date or source mismatch')
    sessions=norm.get('sessions',[])
    if len(sessions)<2 or sessions[-1]!=date or sessions!=sorted(set(sessions)):raise ValueError('Invalid market calendar')
    meta=norm.get('incremental',{})
    if meta.get('baseDate')!=sessions[-2] or not isinstance(meta.get('securityIdentifiers'),dict) or not isinstance(meta.get('observedSplitEvents'),list):raise ValueError('Incremental provenance missing')
    previous=meta['baseDate'];base=read(root/'data/normalized/massive'/(previous+'.json'))
    if base.get('asOf')!=previous or base.get('source')!='Massive' or base.get('sessions')!=sessions[:-1]:raise ValueError('Base snapshot or calendar mismatch')
    split_start=(dt.date.fromisoformat(previous)-dt.timedelta(days=30)).isoformat()
    splitdata=read(raw/('incremental_splits_'+split_start+'_'+date+'.json'))
    if splitdata.get('status') not in ('OK','DELAYED') or not isinstance(splitdata.get('results'),list) or splitdata.get('next_url'):raise ValueError('Split records incomplete')
    expected_splits=[]
    for event in splitdata['results']:
        if event.get('ticker') in universe() and previous<event.get('execution_date','')<=date:
            if not valid_number(event.get('split_from')) or not valid_number(event.get('split_to')):raise ValueError('Invalid split ratio')
            expected_splits.append({'ticker':event['ticker'],'date':event['execution_date'],'factor':event['split_from']/event['split_to']})
    order=lambda a:(a['ticker'],a['date'],a['factor'])
    if sorted(meta.get('adjustedForNewSplits',[]),key=order)!=sorted(expected_splits,key=order):raise ValueError('Split adjustment provenance mismatch')
    group=read(raw/('grouped_'+date+'.json'))
    if group.get('status') not in ('OK','DELAYED') or group.get('adjusted') is not True or group.get('next_url') or not isinstance(group.get('results'),list):raise ValueError('Invalid grouped prices')
    grouped={}
    for row in group['results']:
        t=row.get('T')
        if t in grouped:raise ValueError('Duplicate ticker in grouped prices')
        if t and session(row['t'])==date:grouped[t]=row.get('c')
    tickers=universe(); quotes=snapshot.get('quotes',{});histories=norm.get('histories',{})
    if set(quotes)!=set(tickers):raise ValueError('Stock universe differs')
    for ticker in tickers+['I:NDX','I:SOX']:
        original=base.get('histories',{}).get(ticker)
        current=[p for p in histories.get(ticker,[]) if p.get('date','')<date]
        if original is None or len(original)!=len(current):raise ValueError(ticker+': historical coverage changed')
        for old,new in zip(original,current):
            factor=math.prod(a['factor'] for a in expected_splits if a['ticker']==ticker and old['date']<a['date'])
            old_close=old.get('close');adjusted=old_close*factor if valid_number(old_close) else old_close
            if old['date']!=new.get('date') or not same(adjusted,new.get('close')) or not same(old.get('marketCap'),new.get('marketCap')):raise ValueError(ticker+': historical data changed unexpectedly')
    ytd=next((i for i in range(len(sessions)-1,-1,-1) if sessions[i][:4]<date[:4]),-1)
    def check_returns(ticker,returns):
        hist=histories.get(ticker,[]);points={p['date']:p for p in hist}
        if len(points)!=len(hist):raise ValueError(ticker+': duplicate dates')
        def calc(start):
            if start<0 or any(not valid_number(points.get(s,{}).get('close')) for s in sessions[start:]):return None
            return points[date]['close']/points[sessions[start]]['close']-1
        expected={k:calc(len(sessions)-1-n) for k,n in PERIODS.items()};expected['YTD']=calc(ytd)
        for k,v in expected.items():
            if not same(returns.get(k),v):raise ValueError(ticker+': incorrect or missing '+k+' return')
        return points
    coverage=0
    for t in tickers:
        q=quotes[t]; inactive=t in INACTIVE and date>=INACTIVE[t]
        points=check_returns(t,q.get('returns',{})); current=points.get(date,{})
        if inactive:
            if t in grouped or q.get('price') is not None or q.get('marketCap') is not None:raise ValueError(t+': inactive ticker has live price or market cap')
            continue
        p=grouped.get(t)
        if not valid_number(p) or not same(q.get('price'),p) or not same(current.get('close'),p):raise ValueError(t+': price missing or mismatched')
        if q.get('updatedAt')!=date:raise ValueError(t+': wrong price date')
        raw_ref=read(raw/('reference_'+t+'.json'));ref=raw_ref.get('results',{})
        cap=ref.get('market_cap'); cap=cap if valid_number(cap) else None
        if ref.get('ticker')!=t or not same(q.get('marketCap'),cap) or not same(current.get('marketCap'),cap):raise ValueError(t+': market-cap provenance failed')
        oldids=meta['securityIdentifiers'].get(t,{})
        if not oldids or any(ref.get(k)!=v for k,v in oldids.items()):raise ValueError(t+': security identity mismatch')
        coverage+=1
    for t in ('NVDA','AAOI','TSM'):
        sample=read(raw/('verify_close_'+t+'.json'))
        if sample.get('status') not in ('OK','DELAYED') or sample.get('from')!=date or sample.get('symbol')!=t or not same(sample.get('close'),grouped.get(t)):raise ValueError(t+': independently queried close mismatch')
    for name in ('NDX','SOX'):
        symbol='I:'+name
        label=meta.get('benchmarkLabels',{}).get(name,'previous_'+name)
        expected_range='incremental_benchmark_'+name+'_'+(dt.date.fromisoformat(previous)+dt.timedelta(days=1)).isoformat()+'_'+date
        if label not in ('previous_'+name,expected_range):raise ValueError(symbol+': invalid benchmark source label')
        ref=read(raw/(label+'.json'))
        rows=ref.get('results',[])
        matches=[r for r in rows if session(r['t'])==date]
        if ref.get('ticker')!=symbol or len(matches)!=1 or not valid_number(matches[0].get('c')):raise ValueError(symbol+': benchmark unavailable or wrong date')
        points=check_returns(symbol,snapshot.get('benchmarks',{}).get(name,{}).get('returns',{}))
        if not same(points.get(date,{}).get('close'),matches[0]['c']):raise ValueError(symbol+': benchmark price mismatch')
    from sector_weights import verify as verify_sectors
    sector_coverage=verify_sectors(root,date,norm,snapshot)
    result={'date':date,'validatedStocks':coverage,'universe':len(tickers),'inactive':[t for t in tickers if t in INACTIVE and date>=INACTIVE[t]]}
    if sector_coverage is not None:result['sectorCoverage']=sector_coverage
    return result
def main():
    p=argparse.ArgumentParser();p.add_argument('--as-of',required=True);a=p.parse_args();date=dt.date.fromisoformat(a.as_of).isoformat()
    try:report=review(ROOT,date)
    except (ValueError,KeyError,TypeError,IndexError,OSError) as exc:raise SystemExit('REJECTED: '+str(exc)) from exc
    print(json.dumps(report,ensure_ascii=False))
if __name__=='__main__':main()
