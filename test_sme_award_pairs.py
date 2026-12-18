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
                self.assertEqual(out["amount_comparison_by_plan_year_roc"],{"115":{"below":1}})
                self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
                self.assertFalse(out["publication_date_verified"])
                top,=out["largest_amount_differences"]
                self.assertEqual((top["plan_year_roc"],top["case_number"],top["case_title"]),(115,"one","one"))
                self.assertEqual((top["planned_twd"],top["listed_award_twd"],top["difference_twd"]),(100,80,-20))
                self.assertEqual(top["listed_award_over_planned"],"4/5")
                self.assertEqual(out["largest_relative_amount_differences"],[top])
                ev=top["evidence"]
                self.assertNotEqual(ev["planned"],ev["listed_award"])
                self.assertEqual(ev["planned"],out["checks"][0]["evidence"][0])
                self.assertEqual(top["proof_batch_offset"],0)
                bad=evaluate(c,"bad",report,latest,lambda *args: {"matched":False})
                self.assertEqual(bad["status"],"FAILED")
                self.assertEqual(bad["largest_amount_differences"],[])
                self.assertEqual(bad["largest_relative_amount_differences"],[])
                self.assertIsNone(bad["amount_comparison"])
                self.assertEqual(bad["amount_comparison_by_plan_year_roc"],{})
                self.assertEqual(bad["paired"],1) # The source pairing inventory is still known.
                def mismatch_only_year(*args):
                    proof=record(*args)
                    return {**proof,"matched":False} if args[3].startswith("plan_year:") else proof
                annual_fail=evaluate(c,"annual-fail",report,latest,mismatch_only_year)
                self.assertEqual(annual_fail["status"],"FAILED")
                self.assertIsNone(annual_fail["amount_comparison"])
                self.assertTrue(all(check["matched"] for check in annual_fail["checks"][:-1]))

                self.assertTrue(all(len(row["evidence"])==2 and row["matched"] and not row["executable_profit"] for row in out["checks"]))
                self.assertEqual(evaluate(c,"missing",{KEY:{"status":"FAILED"}},latest,record)["status"],"SOURCE_UNAVAILABLE")
            with connect(path) as c:
                self.assertEqual(reload_solver_models(c,"test")["reloaded"],3)

    def test_reject_altered_calendar_or_award_in_both_model_paths(self):
        from core.official_procurement import evaluate as evaluate_notices
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"db")
            report={}
            for key,rows in [("procurement_sme",[t("one")]),(KEY,[a("one")])]:
                source(c,key,URLS[key],key)
                raw=json.dumps(rows,ensure_ascii=False).encode()
                report[key]=index(c,key,raw,digest(raw))
            self.assertEqual(evaluate(c,"intact",report,latest,record)["paired"],1)
            for key,col,new in [(KEY,"決標金額","9000"),("procurement_sme","end","2026-12-16")]:
                doc=latest(c,key)
                old=c.execute("SELECT text FROM document_sections WHERE document_id=?",(doc,)).fetchone()[0]
                c.execute("UPDATE document_sections SET text=? WHERE document_id=?",
                          (json.dumps({**json.loads(old),col:new}),doc))
                self.assertEqual(evaluate(c,"changed",report,latest,record)["status"],"SOURCE_INCOMPLETE")
                if key=="procurement_sme":
                    self.assertEqual(evaluate_notices(c,"changed-notices",report,latest)["status"],"FAILED")
                c.execute("UPDATE document_sections SET text=? WHERE document_id=?",(old,doc))

    def test_exact_archived_pair_has_no_fallback_and_rejects_duplicates(self):
        from core.sme_award_pairs import lookup_pair
        with connect(":memory:") as c:
            hashes={}
            for key,rows in (("procurement_sme",[t("one"),t("dup")]),(KEY,[a("one"),a("dup"),a("dup")])):
                source(c,key,URLS[key],key)
                raw=json.dumps(rows,ensure_ascii=False).encode()
                hashes[key]=digest(raw)
                index(c,key,raw,hashes[key])
            left,right=hashes["procurement_sme"],hashes[KEY]
            out=lookup_pair(c,left,right,115,"one","one")
            self.assertEqual((out["status"],out["difference_twd"],out["listed_award_over_planned"]),
                             ("VERIFIED_ARCHIVED_SME_PAIR",-20,"4/5"))
            self.assertFalse(out["publication_date_verified"])
            for ref in out["provenance"].values():
                self.assertEqual(ref["original_json_location"],"root[0]")
            self.assertEqual(lookup_pair(c,left,right,115,"dup","dup")["status"],"AMBIGUOUS_PAIR")
            self.assertEqual(lookup_pair(c,left,right,115,"one","changed")["status"],"NO_EXACT_PAIR")
            self.assertEqual(lookup_pair(c,left,"0"*64,115,"one","one")["status"],"SNAPSHOTS_UNAVAILABLE")
            raw=json.dumps([a("one","96")],ensure_ascii=False).encode()
            index(c,KEY,raw,digest(raw))
            self.assertEqual(lookup_pair(c,left,right,115,"one","one")["difference_twd"],-20)
            c.execute("DELETE FROM document_sections WHERE document_id=?",(out["provenance"]["listed_award"]["document_id"],))
            self.assertEqual(lookup_pair(c,left,right,115,"one","one")["status"],"SNAPSHOTS_UNAVAILABLE")

    def test_run_keeps_both_receipts_after_sources_are_superseded(self):
        tender="procurement_sme"
        with connect(":memory:") as c:
            def put(k,r):
                source(c,k,URLS[k],k)
                raw=json.dumps(r,ensure_ascii=False).encode()
                return index(c,k,raw,digest(raw))
            first={tender:put(tender,[t("A")]),KEY:put(KEY,[a("A",amount="80")])}
            newer={tender:put(tender,[t("B")]),KEY:put(KEY,[a("B",amount="90")])}
            result=evaluate(c,"old",first,latest,record)
            self.assertEqual((result["status"],result["paired"]),("DIAGNOSTIC_Z3",1))
            self.assertEqual(result["largest_amount_differences"][0]["case_number"],"A")
            self.assertEqual(result["snapshot_receipts"]["award"]["document_id"],first[KEY]["document_id"])
            for field in ("raw_sha256","document_id"):
                hybrid={**first,KEY:{**first[KEY],field:newer[KEY][field]}}
                self.assertEqual(evaluate(c,"hybrid",hybrid,latest,record)["status"],"SOURCE_INCOMPLETE")

    def test_duplicate_award_amount_cannot_become_archived_evidence(self):
        raw=('['+json.dumps(a("one",amount="80"),ensure_ascii=False)[:-1]+',"決標金額":"999"}]').encode()
        with connect(":memory:") as c:
            source(c,KEY,URLS[KEY],KEY)
            with self.assertRaisesRegex(ValueError,"duplicate SME JSON key"):
                index(c,KEY,raw,digest(raw))
            self.assertEqual(c.execute("SELECT count(*) FROM documents").fetchone(),(0,))
