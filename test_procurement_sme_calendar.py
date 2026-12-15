import tempfile,unittest
from pathlib import Path
from core.db import connect,source,digest,canonical,document,section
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
                doc,_=document(c,key,"snapshot","v0",digest("original"))
                data=[
                    ("closed","2025-11-25","2025-12-03","115"),
                    ("last_day","2025-11-25","2025-12-04","115"),
                    ("future","2025-12-24","2026-01-02","115"),
                    ("unknown","2025-11-25","2025-12-03",None),
                ]
                for code,start,end,fiscal in data:
                    section(c,doc,code,canonical({"case":code,"start":start,"end":end,
                        "planned_amount_twd":1000,"original":{"計畫年度":fiscal}}))
                actual=evaluate(c,"example",{key:{"status":"OBSERVED"}},latest,as_of="2025-12-04")
                cal=actual["publication_calendar"]
                self.assertEqual(cal["window_counts"],{"BEFORE_WINDOW":1,"WITHIN_METADATA":1,"AFTER_WINDOW":1})
                self.assertEqual(cal["year_comparison"],{"same_as_start_year":0,"different_from_start_year":3,"cross_calendar_year_window":1})
                self.assertEqual(cal["missing_calendar_metadata"],1)
                self.assertEqual(cal["status"],"DIAGNOSTIC_Z3")
                self.assertTrue(all(x["matched"] and not x["executable_profit"] and len(x["evidence"])==3 for x in cal["checks"]))
            with connect(db) as c:
                self.assertEqual(reload_solver_models(c,"example")["status"],"PASS")
