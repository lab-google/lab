from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import gzip,json,unittest

from core import taipower_net_archive as t
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record

STAMP="2025-12-18T02:10:00"


def fixture():
    def row(category,name,amount):return {t.CATEGORY:category,t.NAME:name,t.NET:amount,t.CAP:"-",t.RATIO:"-"}
    return {"DateTime":STAMP,"aaData":[
        row("燃氣","QA#1","7.75"),row("燃氣","QA#2","0.0"),row("燃氣","小計","7.75(22.01%)"),
        row("水力","QA#3","3.05"),row("水力","QA#4","N/A"),row("水力","小計","3.05(10.500%)"),
        row("風力","QA#5","4.001"),row("風力","小計(註5)","4.002(23.243%)"),
        row(t.LOAD_LABEL,"QA#6","-36.6"),row(t.LOAD_LABEL,"QA#7","0.0")]}


def raw(p):return json.dumps(p,ensure_ascii=False).encode()


class TaipowerArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()));self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)))
        self.assertEqual(URLS[t.SOURCE],t.URL);source(self.c,t.SOURCE,t.URL,t.SOURCE)
        self.ingest(fixture())

    def ingest(self,data):
        b=raw(data);self.hash=digest(b)
        (self.root/(self.hash+".gz")).write_bytes(gzip.compress(b))
        self.report=index(self.c,t.SOURCE,b,self.hash)

    def get(self,cat=t.LOAD,source_at=STAMP+"+08:00",known_at="2100-01-01T00:00:00Z"):
        return t.lookup(self.c,self.root,self.hash,source_at,cat,known_at)

    def test_missing_subtotal_sign_unit_and_exact_time(self):
        self.assertEqual(self.get()["aggregates"]["known_detail_power_kw"],-36600)
        self.assertEqual(self.get()["aggregates"]["negative_detail_count"],1)
        self.assertEqual(self.get()["aggregates"]["scope"],"storage_load")
        self.assertEqual(self.get("燃氣")["aggregates"]["known_detail_power_kw"],7750)
        self.assertEqual(self.get("燃氣")["aggregates"]["observed_delta_from_publisher_kw"],0)
        hyd=self.get("水力")["aggregates"]
        self.assertEqual(hyd["unknown_detail_rows"],[5])
        self.assertEqual(hyd["subtotal_reconciliation"],"PARTIAL_MISSING_ROWS")
        self.assertIsNone(hyd["observed_delta_from_publisher_kw"])
        self.assertEqual(self.get("風力")["aggregates"]["observed_delta_from_publisher_kw"],-1)
        self.assertEqual(self.get("風力")["aggregates"]["subtotal_reconciliation"],"PUBLISHED_SUBTOTAL_DIFFERS")
        self.assertEqual(self.get(source_at="2025-12-17T18:10:00Z")["status"],t.STATUS)
        self.assertEqual(self.get(source_at="2025-12-17T18:09:59Z")["status"],"EXACT_SNAPSHOT_TIME_MISMATCH")
        self.assertEqual(self.get(known_at="2025-12-19T00:00:00+08:00")["status"],"NOT_KNOWN_AT_CUTOFF")

    def test_persisted_proofs_and_sqlite_rewrite(self):
        result=t.audit(self.c,"net",self.report,self.root,record)
        self.assertEqual((result["status"],len(result["checks"])),("DIAGNOSTIC_Z3",7))
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            r=reload_solver_models(c,"net")
            self.assertEqual((r["status"],r["reloaded"]),("PASS",7))
        self.c.execute("UPDATE document_sections SET text='edited' WHERE locator='category:儲能負載'")
        self.assertEqual(self.get()["status"],"UNVERIFIED_ARCHIVE")
        self.assertNotEqual(reload_solver_models(self.c,"net")["status"],"PASS")

    def test_malformed_duplicate_or_future_source_fails(self):
        d=fixture();d["aaData"].insert(2,d["aaData"][2].copy())
        with self.assertRaises(ValueError):t.parse(raw(d))
        d=fixture();d["aaData"][0][t.NET]="not data"
        with self.assertRaises(ValueError):t.parse(raw(d))
        d=fixture();d["DateTime"]="2099-01-01T00:00:00";self.ingest(d)
        self.assertEqual(self.get(source_at=d["DateTime"]+"+08:00")["status"],"UNVERIFIED_ARCHIVE")
