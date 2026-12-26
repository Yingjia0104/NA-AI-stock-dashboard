#!/usr/bin/env python3
"""Write a local, credential-free review of a completed calculated snapshot."""
import argparse, collections, json, statistics
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser();parser.add_argument('--as-of',required=True);date=parser.parse_args().as_of
norm=json.loads((ROOT/'data/normalized/massive'/f'{date}.json').read_text())
snap=json.loads((ROOT/'data/calculated/massive'/f'{date}.json').read_text())
logs=[]
for line in (ROOT/'data/reports/requests.jsonl').read_text().splitlines():
    row=json.loads(line)
    if row.get('asOf')==date:logs.append(row)
quotes=snap['quotes'];n=len(quotes); priced=[t for t,q in quotes.items() if q.get('price') is not None]
caps=[t for t,q in quotes.items() if q.get('marketCap') is not None]
missing_price=[t for t in quotes if t not in priced];missing_cap=[t for t in quotes if t not in caps]
warnings=norm['incremental'].get('marketCapTimingWarnings',[])
lines=[f'# {date} 美股收盘快照验收','',f'- 股票池 {n} 只；收盘价 {len(priced)}/{n}；供应商有效市值 {len(caps)}/{n}。',
       f'- 缺少收盘价：{", ".join(missing_price) or "无"}；缺少市值：{", ".join(missing_cap) or "无"}。',
       f'- 市值与股数和收盘价不一致或股数不可核实：{len(warnings)} 只。市值为供应商原值，实际生效日未证实；不用于加权收益。',
       '- 提示代码：'+(', '.join(warnings) or '无')+'。',
       '- 股票价格来自拆股调整后的日线；各周期收益以交易日收盘价计算。','']
for k in ('NDX','SOX'):
    row=next(x for x in norm['histories']['I:'+k] if x['date']==date)
    returns=snap['benchmarks'][k]['returns']
    lines.append(f'- {k}：{row["close"]} 点；1D {returns["1D"]*100:+.2f}%；YTD {returns["YTD"]*100:+.2f}%。')
lines+=['','## 数据覆盖','']
for period in ('1D','5D','10D','20D','60D','120D','250D','YTD'):
    count=sum(q['returns'].get(period) is not None for q in quotes.values())
    lines.append(f'- {period}：{count}/{n} 只。')
lines+=['','## 请求记录','']
for source in ('massive','fmp'):
    rows=[x for x in logs if x.get('source')==source];statuses=collections.Counter(str(x.get('status')) for x in rows)
    times=[x['seconds'] for x in rows if isinstance(x.get('seconds'),(int,float)) and x.get('status')]
    timing=f'；响应时间中位数 {statistics.median(times):.2f} 秒，最大 {max(times):.2f} 秒' if times else ''
    lines.append(f'- {source.upper()}：记录 {len(rows)} 次，状态 {dict(statuses)}{timing}。包含先前核验及本轮补采；本地缓存读取不计请求。')
lines+=['','页面刷新、筛选和排序使用静态快照。250 日市值加权收益仍属独立任务。','']
path=ROOT/'data/reports'/f'快照验收_{date}.md';path.write_text('\n'.join(lines));print(path)
