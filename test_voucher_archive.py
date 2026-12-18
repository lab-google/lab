from contextlib import closing
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch

from core import voucher_archive as v
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record

P1=v.TITLE+(
    "中華民國109年4月10日以"+v.ISSUE+"、農防字第1081497232號公告訂定。自110年1月1日生效，但業者得自願自公告日起適用。"
    "前項所稱商品(服務)禮券不包括發行人無償發行之抵用券、折扣(價)券，及電子票證發行管理條例所稱之電子票證。"
    "二、發行人應依下列方式之一提供消費者自出售日起算至少一年期間之履約保障機制："
    "(六)履約保障機制，並載明逾保障期間者，發行人仍負履約責任。")
P3="參、不得記載事項 一、不得記載使用期限。"
CPC=("<div class='words'><h2 class='h2'>參觀旅展購買禮券應注意哪些事項？</h2>"
     "<div class='words_content'><div class='data_left'><p>6.禮券上不得有使用期限、不合理之使用限制的記載。</p>"
     "</div></div></div>").encode()

def pdfmock(p1=P1,p3=P3):
    return Mock(is_encrypted=False,pages=[Mock(**{"extract_text.return_value":p1}),Mock(),
                                          Mock(**{"extract_text.return_value":p3})])

class VoucherArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)))
        self.mock=self.enterContext(patch.object(v,"PdfReader",return_value=pdfmock()))
        self.reports={}
        for key,raw in [(v.RULE,b"%PDF- QA"),(v.CPC,CPC)]:
            self.assertEqual(URLS[key],v.URLS[key]);source(self.c,key,v.URLS[key],key)
            h=digest(raw);(self.root/(h+".gz")).write_bytes(gzip.compress(raw))
            self.reports[key]=index(self.c,key,raw,h)

    def get(self,day="2021-01-01",scope="assumed-in-scope",opt="unknown",known="2100-01-01T00:00:00Z"):
        return v.lookup(self.c,self.root,[self.reports[k]["raw_sha256"] for k in v.URLS],day,scope,opt,known)

    def test_two_distinct_clocks_and_no_guess_during_opt_in(self):
        self.assertEqual(self.get("2020-04-09",opt="yes")["status"],"BEFORE_ARCHIVED_PUBLICATION")
        self.assertEqual(self.get("2020-04-10")["status"],"EARLY_ADOPTION_UNKNOWN")
        self.assertEqual(self.get("2020-12-31",opt="no")["status"],"NO_ADOPTION_ASSUMED_BEFORE_MANDATORY_DATE")
        self.assertEqual(self.get("2020-04-10",opt="yes")["phase"],"assumed-voluntary")
        r=self.get()
        self.assertEqual((r["phase"],r["minimum_guarantee_years_from_sale"]),("ordinary",1))
        self.assertTrue(r["voucher_use_expiry_clause_forbidden"]);self.assertTrue(r["issuer_obligation_continues_after_guarantee"])
        self.assertEqual(self.get(scope="unknown")["status"],"VOUCHER_SCOPE_UNKNOWN")
        for scope in ("free-discount","electronic-money-ticket"):
            self.assertEqual(self.get(scope=scope)["status"],"EXCLUDED_CATEGORY_NOT_MODELED")
        self.assertEqual(self.get(known="2020-05-01T00:00:00+08:00")["status"],"NOT_KNOWN_AT_CUTOFF")

    def test_model_file_reloads_and_rejects_sqlite_rewrite(self):
        result=v.audit(self.c,"v-test",self.reports,self.root,record)
        self.assertEqual(result["status"],"DIAGNOSTIC_Z3")
        self.assertEqual(len(result["checks"]),8)
        self.assertEqual(sum(r["status"]=="SAT" for r in result["checks"]),2)
        self.assertEqual(self.c.execute("SELECT count(*) FROM opportunities").fetchone()[0],0)
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            r=reload_solver_models(c,"v-test")
            self.assertEqual((r["status"],r["reloaded"]),("PASS",8))
        self.c.execute("UPDATE document_sections SET text='replaced' WHERE locator='no-voucher-use-expiry'")
        self.assertEqual(self.get()["status"],"UNVERIFIED_ARCHIVE")
        self.assertNotEqual(reload_solver_models(self.c,"v-test")["status"],"PASS")

    def test_recognizes_only_exact_scope_and_dates(self):
        for p1,p3 in [(P1.replace("自願自公告日起","依規定"),P3),
                      (P1,"參、不得記載事項 一、不得記載履約保障期間。"),
                      (P1.replace("出售日起算","發行日起算"),P3),
                      (P1.replace("無償發行","付費發行"),P3)]:
            with self.subTest(snippet=p1[-30:]),self.assertRaises(ValueError):
                self.mock.return_value=pdfmock(p1,p3)
                v.parse(v.RULE,b"%PDF- QA")
