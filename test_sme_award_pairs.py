import json,tempfile,unittest
from pathlib import Path
from core.db import connect,digest,source
from core.pipeline import index,URLS
from core.sme_award_pairs import KEY,evaluate
from core.usability import latest,record
from core.rehydrate import reload_solver_models

def base(case,year="115",title=None):
    return {"計畫年度":year,"案號":case,"計畫名稱":title or case}
def t(case,**kw):
    return {**base(case,**kw),"公告日期-起":"20251201","公告日期-迄":"20251211","本年度預計金額":"100"}
def a(case,amount="80",**kw):
    return {**base(case,**kw),"決標金額":amount}

class SMEPairTest(unittest.TestCase):
    def test_only_unique_exact_positive_pair_enters_solver(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"data.sqlite"
            with connect(path) as c:
                report={}
                for k,rows in [("procurement_sme",[t("one"),t("dup"),t("different"),t("zero"),t("year")]),
                    (KEY,[a("one"),a("dup"),a("dup"),a("different",title="different title"),a("zero","0"),a("year",year="114")])]:
                    source(c,k,URLS[k],k);raw=json.dumps(rows,ensure_ascii=False).encode()
                    report[k]=index(c,k,raw,digest(raw))
                out=evaluate(c,"test",report,latest,record)
                self.assertEqual(out["paired"],1)
                self.assertEqual(out["withheld"],{"non_unique_exact_key":1,"tender_without_exact_award_key":2,"missing_amount":1})
                self.assertEqual(out["amount_comparison"],{"below":1,"equal":0,"above":0})
                self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
                self.assertFalse(out["publication_date_verified"])
                top,=out["largest_amount_differences"]
                self.assertEqual((top["plan_year_roc"],top["case_number"],top["case_title"]),(115,"one","one"))
                self.assertEqual((top["planned_twd"],top["listed_award_twd"],top["difference_twd"]),(100,80,-20))
                ev=top["evidence"]
                self.assertNotEqual(ev["planned"],ev["listed_award"])
                self.assertEqual(ev["planned"],out["checks"][0]["evidence"][0])
                self.assertEqual(top["proof_batch_offset"],0)
                bad=evaluate(c,"bad",report,latest,lambda *args: {"matched":False})
                self.assertEqual(bad["status"],"FAILED")
                self.assertEqual(bad["largest_amount_differences"],[])

                self.assertTrue(all(len(row["evidence"])==2 and row["matched"] and not row["executable_profit"] for row in out["checks"]))
                self.assertEqual(evaluate(c,"missing",{KEY:{"status":"FAILED"}},latest,record)["status"],"SOURCE_UNAVAILABLE")
            with connect(path) as c:
                self.assertEqual(reload_solver_models(c,"test")["reloaded"],2)
