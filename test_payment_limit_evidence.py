from contextlib import closing
import gzip
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from core import payment_limit_evidence as pay
from core.db import check, connect, digest, source
from core.pipeline import URLS, index
from core.rehydrate import reload_solver_models
from core.usability import record


def fixture(key):
    title=pay.SPECS[key][0]
    agency="電子支付機構" if key==pay.RULE else "本公司"
    poss="其" if key==pay.RULE else ""
    start="第 20 條" if key==pay.RULE else "第五條 （電子支付帳戶使用說明）"
    end="第 21 條" if key==pay.RULE else "第六條 （儲值卡使用說明）"
    edition="修正日期" if key==pay.RULE else "公發布日"
    equivalent="等值新臺幣"
    m="每月累計代理收付實質交易款項之付款金額"
    return (
        f"<title>金融監督管理委員會主管法規共用系統-法規內容-{title}</title>"
        f"<table><tr><th>{edition}：</th><td>民國 110 年 06 月 30 日</td></tr></table>"
        f'<div id="ctl00_cp_content_divContent"><div class="law-content-render">{start}<br>'
        "一、第一類電子支付帳戶："
        f"（一）每月累計代理收付實質交易款項之收款及付款金額，由{agency}與使用者約定之。"
        f"（二）儲值餘額以{equivalent}十萬元為限。（三）本測試不建模。"
        "二、第二類電子支付帳戶："
        f"（一）每月累計收款及付款金額，分別以{equivalent}三十萬元為限。"
        f"（二）儲值餘額以{equivalent}五萬元為限。（三）本測試不建模。"
        "三、第三類電子支付帳戶："
        f"（一）{m}，以{equivalent}三萬元為限。{agency}得視{poss}風險承擔能力或使用者實際需要，提高{m}，"
        f"但{m}，不得超過{equivalent}十萬元，且每年累計代理收付實質交易款項之付款金額，以{equivalent}三十六萬元為限。"
        f"（二）儲值餘額以{equivalent}一萬元為限。（三）本測試不建模。"
        f"<br>{end}<br>下一段不採用。</div></div>"
    )


class PaymentLimitEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)))

    def ingest(self,data=None):
        results={}
        for key in pay.URLS:
            raw=(data[key] if data else fixture(key)).encode()
            h=digest(raw)
            (self.root/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
            self.assertEqual(URLS[key],pay.URLS[key])
            source(self.c,key,URLS[key],key)
            results[key]=index(self.c,key,raw,h)
        self.c.commit()
        return results

    def query(self,results):
        return pay.lookup(self.c,self.root,*(results[key]["raw_sha256"] for key in pay.URLS))

    def test_bounds_and_sources_real_model_reload_readonly_cli(self):
        reports=self.ingest()
        got=pay.audit(self.c,"archive-proof",reports,self.root,record)
        self.assertEqual(got["status"],pay.STATUS)
        self.assertEqual([x["status"] for x in got["checks"]],["UNSAT","SAT","UNSAT","UNSAT","UNSAT"])
        self.assertIsNone(got["covered_fields"]["tier1:monthly-real-trade"]["published_fixed_twd"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0],0)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM evidence").fetchone()[0],4)
        check(self.c); self.c.commit()
        with closing(connect(self.db)) as reopened:
            replay=reload_solver_models(reopened,"archive-proof")
            self.assertEqual((replay["status"],replay["reloaded"]),("PASS",5))
        rule,tmpl=(reports[k]["raw_sha256"] for k in pay.URLS)
        before=digest(self.db.read_bytes())
        response=json.loads(subprocess.check_output([sys.executable,"-m","core.query","--db",str(self.db),
             "fsc-payment-limit-evidence","--raw-dir",str(self.root),"--regulation-snapshot",rule,
             "--template-snapshot",tmpl]))
        self.assertEqual(digest(self.db.read_bytes()),before)
        self.assertEqual(response["status"],pay.STATUS)
        self.assertEqual(len(response["provenance"][pay.RULE]["sections"]),6)

    def test_source_disagreement_and_missing_source_have_no_numeric_diagnostic(self):
        data={key:fixture(key) for key in pay.URLS}
        data[pay.TEMPLATE]=data[pay.TEMPLATE].replace("三十六萬元","三十四萬元")
        reports=self.ingest(data)
        self.assertEqual(self.query(reports),{"status":"SOURCE_DISAGREEMENT"})
        self.assertEqual(pay.audit(self.c,"mismatch",reports,self.root,record)["status"],"SOURCE_DISAGREEMENT")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM solver_results").fetchone()[0],0)
        self.assertEqual(pay.audit(self.c,"missing",{pay.RULE:reports[pay.RULE]},self.root,record)["missing"],
                         [pay.TEMPLATE])

    def test_missing_condition_or_period_do_not_turn_enhancement_into_default(self):
        for before,after in (("或使用者實際需要","且視機構"),("且每年累計","或每月累計"),
                             ("二、第二類電子支付帳戶","二、第三類電子支付帳戶"),
                             ("由電子支付機構與使用者約定之","以等值新臺幣十萬元為限")):
            with self.subTest(after=after),self.assertRaises(ValueError):
                pay.parse(pay.RULE,fixture(pay.RULE).replace(before,after).encode())

    def test_archive_or_sqlite_tampering_fails_closed(self):
        reports=self.ingest()
        sha=reports[pay.RULE]["raw_sha256"]
        p=self.root/(sha+".gz")
        original=p.read_bytes()
        p.write_bytes(gzip.compress(b"wrong bytes"))
        self.assertEqual(self.query(reports),{"status":"ARCHIVE_UNAVAILABLE"})
        p.write_bytes(original)
        self.c.execute("UPDATE document_sections SET text='QA rewrite' WHERE document_id=?",(reports[pay.RULE]["document_id"],))
        self.assertEqual(self.query(reports),{"status":"ARCHIVE_UNAVAILABLE"})
