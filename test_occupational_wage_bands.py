import csv
from contextlib import closing
import gzip
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core import occupational_wage_bands as bands
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record

PAYLOAD=[["1150101","1","1","29500元以下","29500"],
         ["1150101","2","2","29501元至30300元","30300"],
         ["1150101","3","3","30301元以上","31800"]]
BULLETIN="""<div class='news-article-title'><h1>116年1月1日起適用之勞保、災保投保薪資分級表</h1></div>
<div class='news-article-info'>發布日期：2026-11-17</div>
<div class='text-area'>修正「勞工職業災害保險投保薪資分級表」，自116年1月1日起第1級投保薪資調整為30,900元。</div>"""


def csv_fixture(rows=PAYLOAD):
    stream=io.StringIO()
    csv.writer(stream).writerows([bands.FIELDS,*rows])
    return stream.getvalue().encode()


def json_fixture(rows=PAYLOAD):
    return json.dumps([dict(zip(bands.FIELDS,r)) for r in rows],ensure_ascii=False).encode()


class BandsTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)))
        self.r={}
        for k,raw in zip(bands.URLS,[csv_fixture(),json_fixture(),BULLETIN.encode()],strict=True):
            self.assertEqual(URLS[k],bands.URLS[k])
            source(self.c,k,URLS[k],k);self.ingest(k,raw)

    def ingest(self,k,raw):
        h=digest(raw)
        (self.root/(h+".gz")).write_bytes(gzip.compress(raw))
        self.r[k]=index(self.c,k,raw,h)

    def get(self,wage=29501,day="2026-12-18",t="2100-01-01T00:00:00Z"):
        return bands.lookup(self.c,self.root,[self.r[k]["raw_sha256"] for k in bands.URLS],wage,day,t)

    def test_adjacent_inclusive_boundaries_and_next_edition(self):
        for number,grade,insured in [(1,1,29500),(29500,1,29500),(29501,2,30300),(30300,2,30300),(30301,3,31800),(1_000_000,3,31800)]:
            with self.subTest(number=number):
                p=self.get(number)
                self.assertEqual((p["band"]["grade"],p["band"]["insured_monthly_wage_twd"]),(grade,insured))
        self.assertIsNone(self.get(1)["band"]["lower_twd"])
        self.assertIsNone(self.get(30301)["band"]["upper_twd"])
        self.assertEqual(self.get(day="2026-12-31")["status"],bands.STATUS)
        self.assertEqual(self.get(day="2027-01-01")["status"],"DATE_OUTSIDE_THIS_ARCHIVED_EDITION")
        self.assertEqual(self.get(day="2025-12-31")["status"],"DATE_OUTSIDE_THIS_ARCHIVED_EDITION")
        with self.assertRaises(ValueError):self.get(wage=0)

    def test_live_scope_model_reload_time_and_sqlite_rewrite(self):
        c=self.c
        c.execute("UPDATE documents SET fetched_at='2026-12-18T23:00:00+08:00' WHERE source_id!=?",(bands.NOTICE,))
        c.execute("UPDATE documents SET fetched_at='2026-12-19T00:00:00+08:00' WHERE source_id=?",(bands.NOTICE,))
        self.assertEqual(self.get(t="2026-12-18T15:59:59Z")["status"],"NOT_KNOWN_AT_CUTOFF")
        self.assertEqual(self.get(t="2026-12-18T16:00:00Z")["status"],bands.STATUS)
        receipt=bands.audit(c,"bands",self.r,self.root,record)
        self.assertEqual([p["status"] for p in receipt["checks"]],["UNSAT"]*4+["SAT"])
        check(c);c.commit()
        with closing(connect(self.db)) as reopened:
            re=reload_solver_models(reopened,"bands")
            self.assertEqual((re["status"],re["reloaded"]),("PASS",5))
        c.execute("UPDATE document_sections SET text='unexpected' WHERE locator='grade:2'")
        self.assertEqual(self.get()["status"],"UNVERIFIED_ARCHIVE")
        self.assertEqual(reload_solver_models(c,"bands")["reloaded"],0)

    def test_valid_edition_mismatch_and_invalid_table_do_not_fallback(self):
        data=[row.copy() for row in PAYLOAD]
        data[-1][-1]="32000"
        self.ingest(bands.JSON,json_fixture(data))
        self.assertEqual(self.get()["status"],"SOURCE_DISAGREEMENT")
        for broken in [csv_fixture().replace(b"29501",b"29502"),csv_fixture().replace(b"29501",b"29500"),csv_fixture().replace(b"1150101",b"1160101")]:
            with self.assertRaises(ValueError):bands.parse(bands.CSV,broken)
        with self.assertRaises(ValueError):
            bands.parse(bands.NOTICE,BULLETIN.replace("自116年","自117年").encode())
