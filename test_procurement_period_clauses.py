"""Small schema fixtures for mandated archive-binding and logical checks."""
from contextlib import closing
import gzip
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from core.corpus_reconciliation import reconcile
from core.db import check,connect,digest,source
from core.law_archive_query import lookup_articles
from core.pipeline import URLS,laws
from core.procurement_period_clauses import STATUS,audit,lookup
from core.rehydrate import reload_solver_models
from core.usability import record

FIXTURES = {'law': {'LawName': '政府採購法',
         'LawURL': 'https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=A0030057',
         'LawArticles': [{'ArticleType': 'A',
                          'ArticleNo': '第 28 條',
                          'ArticleContent': '機關辦理招標，其自公告日或邀標日起至截止投標或收件日止之等標期，應訂定合理期限。其期限標準，由主管機關定之。'}]},
 'order': {'LawName': '招標期限標準',
           'LawURL': 'https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=A0030093',
           'LawArticles': [{'ArticleType': 'A',
                            'ArticleNo': '第 1 條',
                            'ArticleContent': '本標準依政府採購法（以下簡稱本法）第二十八條規定訂定之。'},
                           {'ArticleType': 'A',
                            'ArticleNo': '第 2 條',
                            'ArticleContent': '機關辦理公開招標，其公告自刊登政府採購公報日起至截止投標日止之等標期，應視案件性質與廠商準備及遞送投標文件所需時間合理訂定之。\r\n'
                                              '前項等標期，除本標準或我國締結之條約或協定另有規定者外，不得少於下列期限：\r\n'
                                              '一、未達公告金額之採購：七日。\r\n'
                                              '二、公告金額以上未達查核金額之採購：十四日。\r\n'
                                              '三、查核金額以上未達巨額之採購：二十一日。\r\n'
                                              '四、巨額之採購：二十八日。\r\n'
                                              '依本法第四十二條第二項規定辦理後續階段之邀標，其等標期由機關視需要合理訂定之。但不得少於七日。'},
                           {'ArticleType': 'A',
                            'ArticleNo': '第 7 條',
                            'ArticleContent': '機關於等標期截止前變更或補充招標文件內容者，應視需要延長等標期。\r\n'
                                              '前項變更或補充，其非屬重大改變，且於原定截止日前五日公告或書面通知各廠商者，得免延長等標期。'},
                           {'ArticleType': 'A',
                            'ArticleNo': '第 8 條',
                            'ArticleContent': '機關於等標期截止前取消或暫停招標，並於取消或暫停後六個月內重行或續行招標且招標文件內容未經重大改變者，重行或續行招標之等標期，得考量取消或暫停前已公告或邀標之日數，依原定期限酌予縮短。但重行或續行招標之等標期，未達公告金額之採購不得少於三日，公告金額以上之採購不得少於七日。\r\n'
                                              '機關於等標期截止後流標、廢標、撤銷決標或解除契約，並於其後三個月內重行招標且招標文件內容未經重大改變者，準用前項之規定。'}]}}


class ProcurementPeriodClauses(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.path=self.root/"life.sqlite"
        self.c=self.enterContext(closing(connect(self.path)))

    def ingest(self,mutate=None):
        results={}
        for kind,b in FIXTURES.items():
            body=json.loads(json.dumps(b))
            if mutate and kind=="order":
                mutate(body["LawArticles"])
            raw=json.dumps({"Laws":[body]},ensure_ascii=False).encode()
            h=digest(raw)
            (self.root/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
            source(self.c,kind,URLS[kind],kind)
            results[kind]=laws(self.c,kind,raw,h)
            self.assertEqual(reconcile(self.c,"proof",kind,raw,h)["status"],"MATCH")
        # Fixture time and order let a tests run on any current computer date.
        for kind,stamp in [("law","2025-01-01T00:00:00+00:00"),("order","2025-02-01T00:00:00+00:00")]:
            self.c.execute("UPDATE documents SET fetched_at=? WHERE source_id=?",(stamp,kind))
            self.c.execute("""UPDATE corpus_observations SET observed_at=? WHERE
                           document_id IN (SELECT id FROM documents WHERE source_id=?)""",(stamp,kind))
        self.c.commit()
        return results

    def lookup(self,reports,**kw):
        return lookup(self.c,self.root,*(reports[k]["raw_sha256"] for k in ("law","order")),**kw)

    def test_linked_artifact_uses_exact_editions_and_omits_unknown_prior(self):
        reports=self.ingest()
        missed=self.lookup(reports,known_at="2025-01-31T23:59:59.999999+00:00")
        self.assertEqual(missed,{"status":"NOT_KNOWN_AT_CUTOFF","source_kind":"order"})
        got=self.lookup(reports,known_at="2025-02-01T00:00:00+00:00")
        self.assertEqual(got["status"],STATUS)
        self.assertEqual([x["days"] for x in got["terms"]["ordinary_floor_days"]],[7,14,21,28])
        self.assertEqual(got["terms"]["later_stage_invitation_floor_days"],7)
        self.assertEqual(got["terms"]["change_notice"]["literal_days_before_original_end"],5)
        self.assertEqual(got["terms"]["resumption"]["floor_days_by_band"],
                         {"below_announcement_amount":3,"at_or_above_announcement_amount":7})
        self.assertEqual(got["terms"]["resumption"]["post_close_listed_event_window_months"],3)
        self.assertTrue(all(r["known_at"]==got["archive_known_at"] for a in got["provenance"].values() for r in a))
        with self.assertRaises(ValueError):
            lookup_articles(self.c,self.root,"order",reports["order"]["raw_sha256"],"A0030093",("第 2 條","第 2 條"))

    def test_missing_or_changed_clause_does_not_create_partial_terms(self):
        missing=self.ingest(lambda articles: articles.pop(2))
        self.assertEqual(self.lookup(missing),{"status":"ARTICLE_NOT_IN_ARCHIVE","source_kind":"order"})
        bad=self.ingest(lambda articles:articles[2].update(ArticleContent=articles[2]["ArticleContent"].replace("且於","或於")))
        self.assertEqual(self.lookup(bad),{"status":"SOURCE_CLAUSE_SCOPE_UNVERIFIED"})
        status=audit(self.c,"missing",bad,self.root,record)
        self.assertEqual(status["status"],"SOURCE_CLAUSE_SCOPE_UNVERIFIED")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM solver_results").fetchone()[0],0)

    def test_readonly_cli_and_model_rehydrate(self):
        reports=self.ingest()
        got=audit(self.c,"replayed",reports,self.root,record)
        self.assertEqual(got["status"],"DIAGNOSTIC_Z3")
        self.assertEqual(len(got["checks"]),9)
        check(self.c);self.c.commit()
        with closing(connect(self.path)) as c:
            self.assertEqual(reload_solver_models(c,"replayed")["reloaded"],9)
        original=digest(self.path.read_bytes())
        out=json.loads(subprocess.check_output([sys.executable,"-m","core.query","--db",str(self.path),
            "procurement-period-clauses","--raw-dir",str(self.root),"--known-at","2025-02-01T00:00:00+00:00",
            "--law-snapshot",reports["law"]["raw_sha256"],"--order-snapshot",reports["order"]["raw_sha256"]]))
        self.assertEqual(out["status"],STATUS)
        self.assertEqual(digest(self.path.read_bytes()),original)
        self.c.execute("UPDATE document_sections SET text='changed in local QA' WHERE locator LIKE '%第 7 條'")
        self.assertEqual(self.lookup(reports)["status"],"UNVERIFIED_ARTICLE")
