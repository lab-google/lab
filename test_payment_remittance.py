import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
import unittest

from core import payment_limit_evidence as pay
from core import payment_remittance as r
from core.db import check,connect,digest,source
from core.rehydrate import reload_solver_models
from core.usability import record
from test_payment_limit_evidence import fixture

def sample(key):
    s=fixture(key)
    clauses=["國內外小額匯兌之每筆金額，以等值新臺幣十萬元為限。個人使用者辦理國內外小額匯兌之每月累計收款及付款金額，分別以等值新臺幣一百萬元為限；非個人使用者辦理國內外小額匯兌之每月累計收款及付款金額，分別以等值新臺幣一千萬元為限。",
             "國內外小額匯兌之每筆金額，以等值新臺幣五萬元為限。",
             "自同機構之直系血親或監護人電子支付帳戶進行國內外小額匯兌之收款金額，每月累計以等值新臺幣一萬元為限。"]
    for clause in clauses:s=s.replace("本測試不建模。",clause,1)
    return s

class RemittanceTests(unittest.TestCase):
    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.path/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)))
        self.reports={}
        for k in r.URLS:
            source(self.c,k,r.URLS[k],k);self.ingest(k,sample(k))
        self.at="2100-01-01T00:00:00Z"

    def ingest(self,k,s):
        raw=s.encode();sha=digest(raw)
        (self.path/(sha+".gz")).write_bytes(gzip.compress(raw))
        self.reports[k]=pay.store(self.c,k,raw,sha)

    def lookup(self,at=None):
        return r.lookup(self.c,self.path,*(self.reports[k]["raw_sha256"] for k in r.URLS),at or self.at)

    def test_typed_bounds_and_reload(self):
        p=self.lookup()
        self.assertEqual(p["limits_by_tier"],[{"per_transfer_twd":100000,"personal_month_each_direction_twd":1000000,"nonpersonal_month_each_direction_twd":10000000},{"per_transfer_twd":50000},{"scoped_incoming_month_twd":10000}])
        audit=r.audit(self.c,"test",self.reports,self.path,record)
        self.assertEqual(audit["status"],r.STATUS)
        self.assertEqual([x["status"] for x in audit["checks"]],["SAT","UNSAT","SAT","UNSAT","SAT","UNSAT","SAT","SAT","UNSAT","UNSAT"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0],0)
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            outcome=reload_solver_models(c,"test")
            self.assertEqual((outcome["status"],outcome["reloaded"]),("PASS",10))
            c.execute("UPDATE document_sections SET text='changed' WHERE locator='article20:tier1:sub3'")
            self.assertNotEqual(reload_solver_models(c,"test")["status"],"PASS")

    def test_cutoff_and_tamper(self):
        self.c.execute("UPDATE documents SET fetched_at='2026-12-19T01:00:00+08:00' WHERE external_id=? AND source_id=?",(r.KIND,r.TEMPLATE))
        self.c.execute("UPDATE documents SET fetched_at='2026-12-18T16:00:00Z' WHERE external_id=? AND source_id=?",(r.KIND,r.RULE))
        self.assertEqual(self.lookup("2026-12-18T16:59:59Z"),{"status":"NOT_KNOWN_AT_CUTOFF"})
        self.assertEqual(self.lookup("2026-12-18T17:00:00Z")["status"],r.STATUS)
        with self.assertRaises(ValueError):self.lookup("2026-12-18")
        self.c.execute("UPDATE document_sections SET text='changed' WHERE locator='clause5:tier3:sub3'")
        self.assertEqual(self.lookup(),{"status":"UNVERIFIED_ARCHIVE"})

    def test_disagreement_and_missing_condition(self):
        self.ingest(r.TEMPLATE,sample(r.TEMPLATE).replace("一千萬元","五百萬元"))
        self.assertEqual(self.lookup(),{"status":"SOURCE_DISAGREEMENT"})
        for old,new in [("同機構","其他機構"),("之每筆金額","之每日金額"),("分別以等值新臺幣一百萬元","合計以等值新臺幣一百萬元"),("之收款金額，每月","之付款金額，每月"),("監護人","朋友"),("每筆金額，以等值新臺幣五萬元為限。","每筆金額，以等值新臺幣五萬元為限。但得例外。")]:
            with self.subTest(old=old):
                self.ingest(r.RULE,sample(r.RULE).replace(old,new))
                self.assertEqual(self.reports[r.RULE]["remittance"],"UNSUPPORTED_CLAUSE")
                self.assertEqual(self.lookup(),{"status":"UNVERIFIED_ARCHIVE"})
