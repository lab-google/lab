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
