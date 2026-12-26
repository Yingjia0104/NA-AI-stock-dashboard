"""Local regression checks for the private point-in-time history archive."""
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import cap_history as h


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        data = root / 'data'
        for sub in ('normalized/massive','private','raw','reports'):
            (data/sub).mkdir(parents=True)
        for key,val in dict(ROOT=root,DATA=data,RAW=data/'raw',DB=data/'normalized/massive/test.sqlite3',
                            REPORT=data/'reports/progress.md').items():
            self.enterContext(patch.object(h,key,val))
        self.db = h.open_archive()
        self.addCleanup(self.db.close)
        self.days = [(dt.date(2026,1,1)+dt.timedelta(days=i)).isoformat() for i in range(252)]
        self.enterContext(patch.object(h,'universe',return_value=['P','SPCX']))

    def snapshot(self, days):
        ids = {'P':{'cik':'123','share_class_figi':'A'},'SPCX':{'cik':'456'}}
        snap = {'asOf':days[-1],'source':'Massive','sessions':days,'incremental':{'securityIdentifiers':ids},
                'histories':{'P':[{'date':d,'close':1} for d in days],
                             'SPCX':[{'date':days[-1],'close':5}]}}
        (h.DATA/'normalized/massive'/(days[-1]+'.json')).write_text(json.dumps(snap))
        (h.DATA/'private/published_state.json').write_text(json.dumps({'asOf':days[-1]}))
        h.import_snapshot(self.db)

    def cap(self, name, row, cik, cap):
        path = h.RAW/(name+'.json')
        path.write_text(json.dumps({'status':'OK','results':{'ticker':row['symbol'],'cik':cik,
                        'market_cap':cap,'weighted_shares_outstanding':100,'currency_name':'usd'}}))
        h.save_observation(self.db,row,path)

    def test_append_replay_and_identity(self):
        self.snapshot(self.days[:-1])
        floor = h.meta(self.db,'floor')
        self.snapshot(self.days[1:])
        self.snapshot(self.days[1:])
        self.assertEqual(h.meta(self.db,'floor'),floor)
        self.assertEqual(self.db.execute("select count(*) from targets where ticker='P'").fetchone()[0],252)
        self.assertEqual(self.db.execute("select count(*) from targets where ticker='SPCX'").fetchone()[0],2)
        row = self.db.execute('select * from targets where day=? and ticker=?',(floor,'P')).fetchone()
        self.assertEqual(row['symbol'],'PSTG')
        self.assertEqual(h.provider_ticker('P','2026-04-17'),'P')
        for name,cik,cap in [('reused','999',100),('null','123',None),('lagged','123',90)]:
            self.cap(name,row,cik,cap)
        self.db.execute("update targets set close=1 where day=?",(floor,))
        def counts():
            return tuple(self.db.execute('select attempts,stored,matched from coverage where day=? and ticker=?',
                                         (floor,'P')).fetchone())
        self.assertEqual(counts(),(3,1,0))
        self.cap('revision',row,'123',100)
        self.cap('revision',row,'123',100)
        self.assertEqual(counts(),(4,2,1))

    def test_dates_adjustment_and_priority(self):
        self.snapshot(self.days[:-1])
        kind,row=h.next_task(self.db)
        self.assertEqual((kind,row['day']),('cap',self.days[-2]))
        self.cap('sample',row,'123',100)
        self.assertEqual(h.next_task(self.db)[0],'close')
        day=row['day']
        p=h.RAW/'bars.json'
        bar={'T':row['symbol'],'c':1,'t':int(dt.datetime.fromisoformat(day+'T16:00:00+00:00').timestamp()*1000)}
        for adjusted,offset in [(True,0),(False,86400000),(False,0)]:
            p.write_text(json.dumps({'status':'OK','adjusted':adjusted,'results':[dict(bar,t=bar['t']+offset)]}))
            if adjusted or offset:
                with self.assertRaises(ValueError):
                    h.import_closes(self.db,day,p)
            else:
                h.import_closes(self.db,day,p)
        self.assertEqual(self.db.execute('select close from targets where day=? and symbol=?',
                          (day,row['symbol'])).fetchone()[0],1)


if __name__ == '__main__':
    unittest.main()
