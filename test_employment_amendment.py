from contextlib import closing
import gzip
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from core import employment_amendment as job
from core.db import check, connect, digest, source
from core.pipeline import index, URLS
from core.rehydrate import reload_solver_models
from core.usability import record

# Small offline selector fixture. The official four-page replay is separate.
def clause(rate, limit="期限"):
    return ("符合失業給付請領條件，於失業給付請領"+limit+"屆滿前受僱工作，"
            "並依規定參加本保險為被保險人滿三個月以上者，得向保險人申請，"
            "按其尚未請領之失業給付金額之百分之"+rate+"十，一次發給提早就業獎助津貼。")


def fixture():
    return {
        job.NEW: (f'<title>就業保險法-全國法規資料庫</title>'
                  '<a id="hlLawName" href="LawAll.aspx?pcode=N0050021">就業保險法</a>'
                  '<table><tr id="trLNNDate"><td>民國 115 年 12 月 02 日</td></tr>'
                  '<tr id="VaildState"><td><p>※本法規部分或全部條文尚未生效，最後生效日期：未定'
                  '<a id="hyLawCon" href="/LawClass/LawOldVer.aspx?pcode=N0050021">連結舊法規內容</a></p>'
                  '<div class="law-vaildMemo">一百十五年十二月二日修正之第17、18、19-2條條文；'
                  '增訂第9-1條條文，施行日期，由行政院定之。</div></td></tr></table>'
                  '<div id="pnLawFla"><div class="row"><div class="col-no">'
                  '<a name="18" href="LawSingle.aspx?pcode=N0050021&flno=18">第 18 條</a></div>'
                  f'<div class="col-data">{clause("六", "期間")}</div></div></div>'),
        job.OLD: ('<title>就業保險法 歷史法規所有條文-全國法規資料庫</title>'
                  '<div class="table-title">法規名稱：就業保險法 修正日期：民國 111 年 1 月 12 日</div>'
                  '<div class="law-content"><div class="row"><div class="col-no">第 18 條</div>'
                  f'<div class="col-data">{clause("五")}</div></div></div>'),
        job.BUREAU: ('<title>勞動部勞工保險局全球資訊網-法令規章-就業保險-就業保險法</title>'
                     '<div class="main"><div class="text-area">'
                     f'<p><strong>第十八條</strong><br>{clause("五")}<br><strong>第十九條</strong></p>'
                     '</div></div>'),
        job.ORDER: ('<title>增訂並修正就業保險法條文-公報內容-公報查詢-總統府公報｜中華民國總統府</title>'
                    '<div id="announcement"><div class="article1"><h4>公布日期：115年12月02日 '
                    '號次：第7896號</h4><p>華總一義字第11500119071號</p><p>茲增訂就業保險法第九條之一條文；'
                    '並修正第十七條、第十八條、第二十五條條文'
                    f'<a href="{job.ORDER_PDF}">[pdf]</a>，公布之。</p></div></div>'),
    }


class EmploymentAmendmentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "lab.sqlite"

    def ingest(self, c, data):
        out = {}
        for key in job.URLS:
            raw = data[key].encode()
            sha = digest(raw)
            self.assertEqual(URLS[key], job.URLS[key])
            source(c, key, URLS[key], key)
            out[key] = index(c, key, raw, sha)
            (self.root / (sha+".gz")).write_bytes(gzip.compress(raw, mtime=0))
        c.commit()
        return out

    def lookup(self, c, report):
        return job.lookup(c, self.root, *(report[k]["raw_sha256"] for k in job.URLS))

    def test_evidence_is_exposed_readonly_and_typed_proof_reloads(self):
        with closing(connect(self.path)) as c:
            report = self.ingest(c, fixture())
            outcome = job.audit(c, "amendment", report, self.root, record)
            self.assertEqual(outcome["status"], job.STATUS)
            self.assertEqual([p["status"] for p in outcome["checks"]], ["SAT", "UNSAT", "UNSAT"])
            self.assertEqual(c.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 5)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 0)
            check(c)
            c.commit()
        with closing(connect(self.path)) as c:
            replay = reload_solver_models(c, "amendment")
            self.assertEqual((replay["status"], replay["reloaded"]), ("PASS", 3))
        argv = [sys.executable, "-m", "core.query", "--db", str(self.path), "employment-amendment-evidence",
                "--raw-dir", str(self.root)]
        for option, k in zip(("published", "predecessor", "bureau", "order"), job.URLS, strict=True):
            argv += ["--"+option+"-snapshot", report[k]["raw_sha256"]]
        initial = digest(self.path.read_bytes())
        response = json.loads(subprocess.check_output(argv))
        self.assertEqual(digest(self.path.read_bytes()), initial)
        self.assertEqual((response["documented_predecessor_rate_pct"], response["published_amendment_rate_pct"]), (50, 60))
        self.assertIsNone(response["effective_on"])
        self.assertEqual(response["published_on"], "2026-12-02")
        self.assertIn(job.ACTIVATION, response["provenance"][job.NEW]["sections"])

    def test_missing_specific_activation_or_predecessor_link_is_not_a_proof(self):
        data = fixture()
        for old, new in (("17、18、19-2", "17、19-2"), ("最後生效日期：未定", "最後生效日期：2027-01-01"),
                         ("/LawClass/LawOldVer.aspx?pcode=N0050021", "/LawClass/LawOldVer.aspx?pcode=N0050022")):
            with self.subTest(new=new), self.assertRaises(ValueError):
                job.parse(job.NEW, data[job.NEW].replace(old, new).encode())

    def test_reject_raw_tampering_cross_wiring_and_sqlite_tampering(self):
        with closing(connect(self.path)) as c:
            report = self.ingest(c, fixture())
            new, old, bureau, order = (report[k]["raw_sha256"] for k in job.URLS)
            self.assertEqual(job.lookup(c, self.root, old, new, bureau, order)["status"], "ARCHIVE_UNAVAILABLE")
            arc = self.root / (old+".gz")
            original = arc.read_bytes()
            arc.write_bytes(gzip.compress(b"changed"))
            self.assertEqual(self.lookup(c, report)["status"], "ARCHIVE_UNAVAILABLE")
            arc.write_bytes(original)
            c.execute("UPDATE document_sections SET text='fabricated' WHERE document_id=?", (report[job.NEW]["document_id"],))
            self.assertEqual(self.lookup(c, report)["status"], "ARCHIVE_UNAVAILABLE")

    def test_presidential_order_must_match_amendment_date_and_article(self):
        data = fixture()
        with self.assertRaises(ValueError):
            job.parse(job.ORDER, data[job.ORDER].replace("第十八條、", "").encode())
        data[job.ORDER] = data[job.ORDER].replace("115年12月02日", "115年12月03日")
        with closing(connect(self.path)) as c:
            report = self.ingest(c, data)
            self.assertEqual(self.lookup(c, report)["status"], "SOURCE_DISAGREEMENT")

    def test_independent_disagreement_and_source_outage_remain_unresolved(self):
        with closing(connect(self.path)) as c:
            data = fixture()
            data[job.BUREAU] = data[job.BUREAU].replace("百分之五十", "百分之六十")
            report = self.ingest(c, data)
            self.assertEqual(self.lookup(c, report)["status"], "SOURCE_DISAGREEMENT")
            report[job.BUREAU]["status"] = "FAILED"
            self.assertEqual(job.audit(c, "amendment", report, self.root, record)["status"], "SOURCE_UNAVAILABLE")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM solver_results").fetchone()[0], 0)
