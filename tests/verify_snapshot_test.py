import copy,datetime as dt,importlib.util,json,sys,tempfile
from pathlib import Path
from zoneinfo import ZoneInfo
project=Path(__file__).resolve().parents[1];sys.path.insert(0,str(project/'scripts'))
spec=importlib.util.spec_from_file_location('verify',project/'scripts/verify_snapshot.py')
v=importlib.util.module_from_spec(spec);spec.loader.exec_module(v);v.universe=lambda:['NVDA','AAOI','TSM']
et=ZoneInfo('America/New_York');date='2026-01-05';sessions=['2025-12-31','2026-01-02',date]
def ts(s):return int(dt.datetime.fromisoformat(s).replace(tzinfo=et).timestamp()*1000)
def returns(a,b,c):return {'1D':c/b-1,'5D':None,'10D':None,'20D':None,'60D':None,'120D':None,'250D':None,'YTD':c/a-1}
with tempfile.TemporaryDirectory() as td:
 root=Path(td);raw=root/'data/raw'/date/'massive';raw.mkdir(parents=True);normdir=root/'data/normalized/massive';normdir.mkdir(parents=True);caldir=root/'data/calculated/massive';caldir.mkdir(parents=True)
 def write(p,obj):p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(obj))
 hist={};quotes={};group=[];ids={}
 for i,t in enumerate(v.universe()):
  vals=[100+i,105+i,110+i];hist[t]=[{'date':d,'close':p,'marketCap':p*10} for d,p in zip(sessions,vals)];group.append({'T':t,'t':ts(date),'c':vals[-1]});ids[t]={'cik':str(i+1)}
  quotes[t]={'ticker':t,'price':vals[-1],'marketCap':vals[-1]*10,'returns':returns(*vals),'updatedAt':date}
  write(raw/('reference_'+t+'.json'),{'status':'OK','results':{'ticker':t,'cik':str(i+1),'market_cap':vals[-1]*10,'weighted_shares_outstanding':10}})
  write(raw/('verify_close_'+t+'.json'),{'status':'OK','symbol':t,'from':date,'close':vals[-1]})
 benchmarks={}
 for i,t in enumerate(['NDX','SOX']):
  vals=[200+i,202+i,204+i];hist['I:'+t]=[{'date':d,'close':p,'marketCap':None} for d,p in zip(sessions,vals)];benchmarks[t]={'returns':returns(*vals),'breadth':None};write(raw/('previous_'+t+'.json'),{'ticker':'I:'+t,'status':'OK','results':[{'t':ts(date),'c':vals[-1]}]})
 write(raw/('grouped_'+date+'.json'),{'status':'OK','adjusted':True,'results':group})
 norm={'asOf':date,'source':'Massive','sessions':sessions,'histories':hist,'incremental':{'baseDate':sessions[-2],'securityIdentifiers':ids,'observedSplitEvents':[],'adjustedForNewSplits':[],'missingMarketCaps':[]}}
 base={'asOf':sessions[-2],'source':'Massive','sessions':sessions[:-1],'histories':{t:rows[:-1] for t,rows in hist.items()}}
 split_start=(dt.date.fromisoformat(sessions[-2])-dt.timedelta(days=30)).isoformat()
 write(normdir/(sessions[-2]+'.json'),base);write(raw/('incremental_splits_'+split_start+'_'+date+'.json'),{'status':'OK','results':[]})
 snapshot={'asOf':date,'source':'Massive','quotes':quotes,'benchmarks':benchmarks}
 write(normdir/(date+'.json'),norm);write(caldir/(date+'.json'),snapshot);write(root/'data/snapshot.json',snapshot)
 assert v.review(root,date)['validatedStocks']==3
 # Historical catch-up uses dated benchmark ranges rather than the latest bar.
 historical=copy.deepcopy(norm);next_day=(dt.date.fromisoformat(sessions[-2])+dt.timedelta(days=1)).isoformat()
 historical['incremental']['benchmarkLabels']={}
 for name in ('NDX','SOX'):
  label='incremental_benchmark_'+name+'_'+next_day+'_'+date
  historical['incremental']['benchmarkLabels'][name]=label
  write(raw/(label+'.json'),json.loads((raw/('previous_'+name+'.json')).read_text()))
 write(normdir/(date+'.json'),historical)
 assert v.review(root,date)['validatedStocks']==3
 write(normdir/(date+'.json'),norm)
 # Vendor caps may be stale or absent, but must be represented exactly as supplied.
 stale=copy.deepcopy(norm); stale['histories']['NVDA'][-1]['marketCap']=999
 revised=copy.deepcopy(snapshot);revised['quotes']['NVDA']['marketCap']=999
 write(raw/'reference_NVDA.json',{'status':'OK','results':{'ticker':'NVDA','cik':'1','market_cap':999,'weighted_shares_outstanding':10}})
 write(normdir/(date+'.json'),stale);write(caldir/(date+'.json'),revised);write(root/'data/snapshot.json',revised)
 assert v.review(root,date)['validatedStocks']==3
 stale['histories']['NVDA'][-1]['marketCap']=None;revised['quotes']['NVDA']['marketCap']=None
 write(raw/'reference_NVDA.json',{'status':'OK','results':{'ticker':'NVDA','cik':'1'}})
 write(normdir/(date+'.json'),stale);write(caldir/(date+'.json'),revised);write(root/'data/snapshot.json',revised)
 assert v.review(root,date)['validatedStocks']==3
 write(raw/'reference_NVDA.json',{'status':'OK','results':{'ticker':'NVDA','cik':'1','market_cap':1100,'weighted_shares_outstanding':10}})
 write(normdir/(date+'.json'),norm);write(caldir/(date+'.json'),snapshot);write(root/'data/snapshot.json',snapshot)
 for field in ('price','marketCap','returns'):
  broken=copy.deepcopy(snapshot)
  if field=='returns':broken['quotes']['NVDA']['returns']['1D']=0
  else:broken['quotes']['NVDA'][field]=1
  write(caldir/(date+'.json'),broken);write(root/'data/snapshot.json',broken)
  try:v.review(root,date)
  except ValueError:pass
  else:raise AssertionError('Must reject invalid '+field)
  write(caldir/(date+'.json'),snapshot);write(root/'data/snapshot.json',snapshot)
 broken_norm=copy.deepcopy(norm);broken_norm['histories']['NVDA'][0]['close']=1
 write(normdir/(date+'.json'),broken_norm)
 try:v.review(root,date)
 except ValueError as e:assert 'historical data changed' in str(e)
 else:raise AssertionError('History must remain consistent with the prior accepted snapshot')
 write(normdir/(date+'.json'),norm)
 write(raw/'verify_close_NVDA.json',{'status':'OK','symbol':'NVDA','from':date,'close':1})
 try:v.review(root,date)
 except ValueError as e:assert 'close mismatch' in str(e)
 else:raise AssertionError('Cross-check price must agree with market price')
 bad=copy.deepcopy(snapshot);bad['asOf']='2026-01-06';write(root/'data/snapshot.json',bad)
 try:v.review(root,date)
 except ValueError:pass
 else:raise AssertionError('Must reject an unreviewed public snapshot')
print('OK: acceptance gate rejects wrong prices, caps, returns, dates and output')
