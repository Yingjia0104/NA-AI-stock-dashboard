"""Accumulate vendor-reported historical USD market caps without altering production."""
import argparse
import contextlib
import datetime as dt
import fcntl
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import time

import fetch_snapshot as vendor
from auto_update import read_key
from incremental_snapshot import valid_number
from normalize_snapshot import session, universe

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
RAW = DATA / 'raw'
DB = DATA / 'normalized/massive/cap-history.sqlite3'
REPORT = DATA / 'reports/历史市值回补进度.md'
IDS = ('cik', 'share_class_figi', 'composite_figi')
UTC = dt.timezone.utc


def read(path):
    return json.loads(path.read_text())


def open_archive():
    db = sqlite3.connect(DB, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute('pragma journal_mode=WAL')
    db.executescript("""
        create table if not exists meta (k text primary key, v text not null);
        create table if not exists targets (
            day text, ticker text, symbol text not null, ids text not null,
            close real, primary key(day,ticker));
        create table if not exists observations (
            path text primary key, day text, ticker text, retrieved text,
            cap real, shares real, identity_ok integer, issue text);
        create index if not exists observation_target on observations(day,ticker);
        create table if not exists close_batches (day text primary key, path text);
        create table if not exists failures (
            job text primary key, attempts integer, next_try real, reason text);
        create view if not exists coverage as select t.*,
            (select count(*) from observations o where o.day=t.day and o.ticker=t.ticker) as attempts,
            (select count(*) from observations o where o.day=t.day and o.ticker=t.ticker and
                o.identity_ok=1 and o.cap>0) as stored,
            (select count(*) from observations o where o.day=t.day and o.ticker=t.ticker and
                o.identity_ok=1 and o.cap>0 and o.shares>0 and t.close>0 and
                abs(o.cap-o.shares*t.close)/(o.shares*t.close)<0.005) as matched
            from targets t;
    """)
    return db


def meta(db, key, default=None):
    row = db.execute('select v from meta where k=?', (key,)).fetchone()
    return row[0] if row else default


def put(db, key, value):
    db.execute('insert or replace into meta values(?,?)', (key, str(value)))


def provider_ticker(ticker, day):
    return 'PSTG' if ticker == 'P' and day < '2026-04-17' else ticker


def import_snapshot(db):
    latest = read(DATA / 'private/published_state.json')['asOf']
    if meta(db, 'snapshot') == latest:
        return
    snap = read(DATA / 'normalized/massive' / (latest + '.json'))
    days = snap['sessions']
    if (snap.get('source') != 'Massive' or snap.get('asOf') != latest or
            len(days) < 251 or days != sorted(set(days)) or days[-1] != latest):
        raise ValueError('invalid published source or session calendar')
    floor = meta(db, 'floor', days[-251])
    allowed = {d for d in days if d >= floor}
    identifiers = snap['incremental']['securityIdentifiers']
    for ticker in universe():
        # Nasdaq-delisted CyberArk: SEC issuer 0001598110, last traded 2026-02-10.
        identity = identifiers.get(ticker) or ({'cik':'0001598110'} if ticker == 'CYBR' else {})
        if not any(identity.get(k) for k in IDS):
            raise ValueError('missing security identity: ' + ticker)
        targets = [(p['date'], ticker, provider_ticker(ticker, p['date']), json.dumps(identity))
                   for p in snap['histories'][ticker] if p['date'] in allowed and valid_number(p.get('close'))]
        db.executemany('insert or ignore into targets(day,ticker,symbol,ids) values(?,?,?,?)', targets)
    previous = meta(db, 'snapshot', '')
    for folder in sorted(RAW.glob('20??-??-??')):
        if not previous < folder.name <= latest:
            continue
        for path in sorted((folder / 'massive').glob('*.json')):
            standard = re.fullmatch(r'reference_([A-Z]+)', path.stem)
            historic = re.fullmatch(r'historical_reference_([A-Z]+)_(\d{4}-\d\d-\d\d)', path.stem)
            if not (standard or historic):
                continue
            symbol, day = (standard[1], folder.name) if standard else (historic[1], historic[2])
            key = 'P' if symbol == 'PSTG' else symbol
            target = db.execute('select * from targets where day=? and ticker=? and symbol=?',
                                (day, key, symbol)).fetchone()
            if target:
                save_observation(db, target, path)
    put(db, 'floor', floor)
    put(db, 'snapshot', latest)
    db.commit()


def save_observation(db, row, path):
    result = read(path)
    ref = result.get('results') or {}
    anchor = json.loads(row['ids'])
    comparable = [k for k in IDS if anchor.get(k) and ref.get(k)]
    same = (result.get('status') in {'OK','DELAYED'} and ref.get('ticker') == row['symbol']
            and bool(comparable) and all(anchor[k] == ref[k] for k in comparable)
            and ref.get('currency_name','').lower() == 'usd')
    cap, shares = ref.get('market_cap'), ref.get('weighted_shares_outstanding')
    issue = '' if same and valid_number(cap) else ('identity_or_currency' if not same else 'missing_cap')
    db.execute('insert or ignore into observations values(?,?,?,?,?,?,?,?)',
               (str(path.relative_to(ROOT)), row['day'], row['ticker'],
                dt.datetime.fromtimestamp(path.stat().st_mtime,UTC).isoformat(),
                cap if valid_number(cap) else None, shares if valid_number(shares) else None, int(same), issue))


def import_closes(db, day, path):
    body = read(path)
    if body.get('adjusted') is not False or body.get('status') not in {'OK','DELAYED'} or body.get('next_url'):
        raise ValueError('invalid unadjusted close response')
    symbols = {r[0] for r in db.execute('select symbol from targets where day=?',(day,))}
    values = {}
    for p in body.get('results', []):
        symbol = p.get('T')
        if symbol not in symbols:
            continue
        if not p.get('t') or session(p['t']) != day or symbol in values:
            raise ValueError('wrong session or duplicate close')
        if valid_number(p.get('c')):
            values[symbol] = p['c']
    if not values:
        raise ValueError('no matching securities with dated closes')
    db.executemany('update targets set close=? where day=? and symbol=?',
                   [(v, day, s) for s,v in values.items()])
    db.execute('insert or replace into close_batches values(?,?)',(day,str(path.relative_to(ROOT))))


def next_task(db):
    # Finish one cross-section at a time. Every raw cap can be retained without its validation bar.
    where_due = """not exists (select 1 from failures f where f.job='cap/'||t.day||'/'||t.ticker
                    and f.next_try>?)"""
    row = db.execute("""select * from targets t where not exists
          (select 1 from observations o where o.day=t.day and o.ticker=t.ticker) and """
          + where_due + " order by t.day desc,t.ticker limit 1",(time.time(),)).fetchone()
    # Ensure the six imported full cross-sections also get independent regular close checks.
    group = db.execute("""select distinct t.day from targets t where not exists
        (select 1 from close_batches b where b.day=t.day) and exists
        (select 1 from observations o where o.day=t.day and o.ticker=t.ticker)
        and not exists (select 1 from failures f where f.job='close/'||t.day and f.next_try>?)
        order by t.day desc limit 1""",(time.time(),)).fetchone()
    if group and (not row or group['day'] >= row['day']):
        return 'close', group
    if row:
        return 'cap', row
    # Re-query early saved snapshots once dates have matured and the close check found a discrepancy.
    cutoff = (dt.datetime.now(UTC).date() - dt.timedelta(days=3)).isoformat()
    retry = db.execute("""select * from coverage t where t.day<=? and t.close>0 and t.matched=0
        and not exists (select 1 from observations o where o.day=t.day and o.ticker=t.ticker
            and o.path like 'data/raw/cap-history/%') and """ + where_due +
        ' order by t.day desc,t.ticker limit 1',(cutoff,time.time())).fetchone()
    return ('cap',retry) if retry else None


def fetch(db, kind, row):
    day = row['day']
    root = RAW / 'cap-history' / day
    vendor.ASOF, vendor.RAW = day, root
    if kind == 'close':
        label, endpoint, params = 'unadjusted_'+day, '/v2/aggs/grouped/locale/us/market/stocks/'+day, {'adjusted':'false'}
        job = 'close/' + day
    else:
        symbol = row['symbol']
        label, endpoint, params = 'cap_'+symbol, '/v3/reference/tickers/'+symbol, {'date':day}
        job = 'cap/' + day + '/' + row['ticker']
    path = root / 'massive' / (label+'.json')
    with contextlib.redirect_stdout(io.StringIO()) as capture:
        _, called = vendor.api('massive',label,endpoint,params)
    status = json.loads(capture.getvalue().strip())['status'] if called else 200
    if path.exists():
        try:
            if kind == 'close':
                import_closes(db,day,path)
            else:
                save_observation(db,row,path)
            db.execute('delete from failures where job=?',(job,))
            db.commit()
            return
        except ValueError:
            # Preserve unexpected payload for inspection; allow a later fresh request.
            path.rename(path.with_name(path.stem+'.invalid-'+str(time.time_ns())+'.json'))
            status = 'invalid_payload'
    attempts = db.execute('select attempts from failures where job=?',(job,)).fetchone()
    n = 1 + (attempts[0] if attempts else 0)
    retry = 7*86400 if status in {404,'invalid_payload'} else min(3600,300*2**min(n-1,4))
    db.execute('insert or replace into failures values(?,?,?,?)',(job,n,time.time()+retry,str(status)))
    # Stop a slice on unavailable networks, expired permissions, or upstream service outages.
    if status in {401,402,403,None} or isinstance(status,int) and status >= 500:
        put(db,'next_run',time.time()+(21600 if status in {401,402,403} else retry))
        db.commit()
        raise RuntimeError('provider status '+str(status))
    db.commit()


def report(db, state):
    days = list(db.execute("""select day,count(*) target,sum(stored>0) stored,sum(matched>0) matched
        from coverage group by day order by day desc"""))
    total = sum(r['target'] for r in days)
    stored = sum(r['stored'] for r in days)
    matched = sum(r['matched'] for r in days)
    recent = days[:251]
    stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec='seconds')
    lines = ['# 历史市值回补进度','',f'北京时间 {stamp}。{state}。','',
             f'归档区间 {days[-1]["day"]} 至 {days[0]["day"]}，共 {len(days)} 个交易日。',
             f'应存 {total:,} 条股票日市值，已有 {stored:,} 条，待取得 {total-stored:,} 条。',
             f'其中 {matched:,} 条通过证券身份、币种及未复权收盘价一致性核对（相对误差小于 0.5%）。',
             f'已收齐 {sum(r["stored"] == r["target"] for r in days)} 个完整截面。以最新交易日为终点，250 日收益所需的前 250 个权重截面已收齐 {sum(r["stored"] == r["target"] for r in recent[1:])} 个。',
             '', '来源为 Massive 按日期返回的美元市值。查询日期和抓取时间分别保存，实际生效时点仍需核验。原值单独归档，尚未作为加权指数发布。股票池以各交易日已有有效收盘价的成分股为准。',
             '', '| 美股交易日 | 应存 | 已存 | 收盘价核对通过 |','|---|---:|---:|---:|']
    lines.extend(f'| {r["day"]} | {r["target"]} | {r["stored"]} | {r["matched"]} |' for r in days)
    issues = list(db.execute('select reason,count(*) n from failures group by reason'))
    if issues:
        lines.extend(['','待重试请求（返回状态 / 数量）']+[f'- {r[0]} / {r[1]}' for r in issues])
    tmp = REPORT.with_suffix('.tmp')
    tmp.write_text('\n'.join(lines)+'\n')
    tmp.replace(REPORT)
    return lines[5]


def daily_active():
    with (DATA/'private/automatic.lock').open('a+') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--steps',type=int,default=120,help='maximum jobs per invocation; 0 imports existing local data only')
    args = p.parse_args()
    os.umask(0o077)
    with (DATA/'private/cap-history.lock').open('a+') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with contextlib.closing(open_archive()) as db:
            import_snapshot(db)
            state = '已导入本地记录'
            try:
                if args.steps and float(meta(db,'next_run',0)) <= time.time():
                    vendor.KEYS['massive'] = os.environ.get('MASSIVE_API_KEY') or read_key()['MASSIVE_API_KEY']
                    for i in range(args.steps):
                        if daily_active():
                            state = '正在为每日行情更新让出额度'
                            break
                        job = next_task(db)
                        if not job:
                            state = '已完成可执行的请求，等待新增行情或到期重试'
                            break
                        fetch(db,*job)
                        state = '已保存进度，按最近交易日向前回补'
                        if i % 5 == 0:
                            report(db,state)
                elif args.steps:
                    state = '供应商退避期间，等待到期重试'
            except (RuntimeError,SystemExit) as e:
                state = '暂停，稍后重试（'+str(e)+'）'
            finally:
                print(report(db,state),flush=True)


if __name__ == '__main__':
    main()
