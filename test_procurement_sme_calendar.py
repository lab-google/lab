import json,tempfile,unittest
from pathlib import Path
from core.db import connect,source,digest
from core.pipeline import index
from core.official_procurement import evaluate,URL
from core.usability import latest
from core.rehydrate import reload_solver_models

class SMECalendarTest(unittest.TestCase):
    def test_planning_year_is_not_notice_year_and_end_day_is_metadata_only(self):
        key="procurement_sme"
        with tempfile.TemporaryDirectory() as root:
            db=Path(root)/"test.sqlite"
            with connect(db) as c:
                source(c,key,URL,"procurement")
                data=[
                    ("closed","2025-11-25","2025-12-03","115"),
                    ("last_day","2025-11-25","2025-12-04","115"),
                    ("future","2025-12-24","2026-01-02","115"),
                    ("unknown","2025-11-25","2025-12-03",None),
                ]
                raw=json.dumps([{"案號":code,"計畫名稱":code,"公告日期-起":start,"公告日期-迄":end,
                                 "本年度預計金額":"1000","計畫年度":fiscal}
                                for code,start,end,fiscal in data],ensure_ascii=False).encode()
                actual=evaluate(c,"example",{key:index(c,key,raw,digest(raw))},latest,as_of="2025-12-04")
                cal=actual["publication_calendar"]
                self.assertEqual(cal["window_counts"],{"BEFORE_WINDOW":1,"WITHIN_METADATA":1,"AFTER_WINDOW":1})
                self.assertEqual(cal["year_comparison"],{"same_as_start_year":0,"different_from_start_year":3,"cross_calendar_year_window":1})
                self.assertEqual(cal["missing_calendar_metadata"],1)
                self.assertEqual(cal["status"],"DIAGNOSTIC_Z3")
                self.assertTrue(all(x["matched"] and not x["executable_profit"] and len(x["evidence"])==3 for x in cal["checks"]))
            with connect(db) as c:
                self.assertEqual(reload_solver_models(c,"example")["status"],"PASS")


class SMEHistoricalLookupTest(unittest.TestCase):
    def test_exact_version_raw_position_period_and_ambiguous_case(self):
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from core.db import canonical,connect,digest,source
        from core.official_procurement import URL,lookup_notice
        from core.pipeline import index
        from core.query import readonly
        name="procurement_sme"
        row={"計畫年度":"115","案號":"T-1","計畫名稱":"官方公告","公告日期-起":"20251231",
             "公告日期-迄":"20260103","本年度預計金額":"10000"}
        raw=json.dumps({"Data":[{},row]},ensure_ascii=False).encode()
        with TemporaryDirectory() as t:
            db=Path(t)/"case.sqlite"
            with connect(db) as c:
                source(c,name,URL,name)
                index(c,name,raw,digest(raw))
                conflict=json.dumps([row,dict(row,本年度預計金額="15000")],ensure_ascii=False).encode()
                index(c,name,conflict,digest(conflict))
                with self.assertRaisesRegex(ValueError,"raw snapshot"):
                    index(c,name,raw,"0"*64)
            with readonly(db) as c:
                before=lookup_notice(c,digest(raw),"T-1",115,"2025-12-30")
                self.assertEqual(before["status"],"BEFORE_ANNOUNCEMENT_WINDOW")
                self.assertNotIn("planned_amount_twd",before)
                for day,status in (("2025-12-31","WITHIN_LISTED_DATES"),("2026-01-03","WITHIN_LISTED_DATES"),
                                   ("2026-01-04","AFTER_LISTED_DATES")):
                    got=lookup_notice(c,digest(raw),"T-1",115,day)
                    self.assertEqual((got["status"],got["plan_year_gregorian"],got["planned_amount_twd"]),(status,2026,10000))
                    self.assertEqual(got["provenance"]["original_json_location"],"Data[1]")
                self.assertEqual(lookup_notice(c,digest(raw),"T-1",114,"2026-01-03")["status"],"NOT_FOUND")
                self.assertEqual(lookup_notice(c,digest(conflict),"T-1",115,"2026-01-03")["status"],"AMBIGUOUS_CASE")
                self.assertEqual(c.total_changes,0)
            with connect(db) as c:
                document_id=c.execute("SELECT id FROM documents WHERE raw_sha256=?",(digest(raw),)).fetchone()[0]
                old=c.execute("SELECT text FROM document_sections WHERE document_id=?",(document_id,)).fetchone()[0]
                c.execute("UPDATE document_sections SET text=? WHERE document_id=?",
                          (canonical(dict(json.loads(old),source_locator="Data[0]")),document_id))
                self.assertEqual(lookup_notice(c,digest(raw),"T-1",115,"2026-01-03")["status"],"SOURCE_UNAVAILABLE")

    def test_ambiguous_budget_and_date_cannot_enter_official_snapshot(self):
        from core.official_procurement import rows_from
        base={"計畫年度":"115","案號":"T-1","計畫名稱":"官方公告","公告日期-起":"20251231",
              "公告日期-迄":"20260103","本年度預計金額":"10,000"}
        for field,bad in (("公告日期-起","20251231Tgarbage"),("本年度預計金額","1,00,0"),
                          ("本年度預計金額","1e5"),("案號",["T-1"])):
            with self.subTest(field=field,bad=bad),self.assertRaises(ValueError):
                rows_from([dict(base,**{field:bad})])
        raw=('['+json.dumps(base,ensure_ascii=False)[:-1]+',"本年度預計金額":"99000"}]').encode()
        with connect(":memory:") as c:
            source(c,"procurement_sme",URL,"procurement")
            with self.assertRaisesRegex(ValueError,"duplicate SME JSON key"):
                index(c,"procurement_sme",raw,digest(raw))
            self.assertEqual(c.execute("SELECT count(*) FROM documents").fetchone(),(0,))

    def test_notice_solver_rejects_archive_with_relabelled_official_endpoint(self):
        from core.db import canonical
        from core.official_procurement import verified_snapshot
        key="procurement_sme"
        row={"計畫年度":"115","案號":"T-1","計畫名稱":"官方公告","公告日期-起":"20251231",
             "公告日期-迄":"20260103","本年度預計金額":"10000"}
        raw=json.dumps([row],ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,key,URL,"procurement")
            receipt=index(c,key,raw,digest(raw));doc=latest(c,key)
            self.assertIsNotNone(verified_snapshot(c,key,receipt,doc))
            c.execute("UPDATE documents SET metadata=? WHERE id=?",
                      (canonical({"rows":1,"source_url":"https://example.org/alternate"}),doc))
            self.assertIsNone(verified_snapshot(c,key,receipt,doc))
            out=evaluate(c,"bad",{key:receipt},latest,as_of="2026-01-01")
            self.assertEqual(out["status"],"FAILED")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM solver_results").fetchone()[0],0)
