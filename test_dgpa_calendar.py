from contextlib import closing
from datetime import date,timedelta
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core import dgpa_calendar as g
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record

PRESS="""<h2 class='main-title'>行政院修正114年（西元2025年）政府行政機關辦公日曆表</h2>
<div class='title'>公告時間：<span>114.06.13</span></div>
<div class='word_p1'>114年下半年新增孔子誕辰紀念日/教師節（9月28日）、臺灣光復暨金門古寧頭大捷紀念日（10月25日）及行憲紀念日（12月25日）等3個國定假日；
孔子誕辰紀念日/教師節適逢星期日，於次一日9月29日（星期一）補假；臺灣光復暨金門古寧頭大捷紀念日適逢星期六，於前一日10月24日（星期五）補假。</div>""".encode()


def fixture(key):
    modified={"2025-09-28":"孔子誕辰紀念日","2025-09-29":"補假","2025-10-24":"補假",
              "2025-10-25":"臺灣光復暨金門古寧頭大捷紀念日","2025-12-25":"行憲紀念日"}
    lines=[",".join(g.HEADER)]
    for i in range(365):
        day=date(2025,1,1)+timedelta(days=i);iso=day.isoformat()
        remark=modified.get(iso,"") if key==g.PLAIN else ""
        code="2" if remark or (day.weekday()>=5 and iso!="2025-02-08") else "0"
        lines.append(",".join([day.strftime("%Y%m%d"),"一二三四五六日"[day.weekday()],code,remark]))
    return "\n".join(lines).encode("utf-8-sig" if key==g.PLAIN else "cp950")


class DgpaCalendarTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()));self.db=self.root/"qa.sqlite"
        self.c=self.enterContext(closing(connect(self.db)));self.reports={}
        for k in g.URLS:
            raw=PRESS if k==g.PRESS else fixture(k);h=digest(raw)
            self.assertEqual(URLS[k],g.URLS[k]);source(self.c,k,URLS[k],k)
            (self.root/(h+".gz")).write_bytes(gzip.compress(raw));self.reports[k]=index(self.c,k,raw,h)

    def call(self,day="2025-12-25",at="2100-01-01T00:00:00Z"):
        return g.lookup(self.c,self.root,[self.reports[k]["raw_sha256"] for k in g.URLS],day,at)

    def test_lookup_never_trusts_file_name_for_authoritative_version(self):
        for day in ("2025-12-25","2025-09-29","2025-10-24","2025-10-25","2025-09-28"):
            p=self.call(day)
            self.assertEqual(p["verified_against_named_press_date"],{g.PLAIN:True,g.DATED:False})
            self.assertEqual(p["source_packets"][g.PRESS]["row"]["announcement_date"],"2025-06-13")
            self.assertEqual(len(p["calendar_rows_that_differ"]),5)
        p=self.call("2025-02-08")
        self.assertEqual(p["source_packets"][g.PLAIN]["row"]["source_holiday_code"],0)
        self.assertIsNone(p["verified_against_named_press_date"])
        self.assertEqual(self.call("2026-01-01")["status"],"OUTSIDE_ARCHIVED_YEAR")
        self.assertEqual(self.call(at="2025-06-14T00:00:00+08:00")["status"],"NOT_KNOWN_AT_CUTOFF")

    def test_sqlite_rehydration_and_rewrite_no_auto_fallback(self):
        got=g.audit(self.c,"source-check",self.reports,self.root,record)
        self.assertEqual(got["status"],"DIAGNOSTIC_Z3");self.assertEqual(len(got["checks"]),5)
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            res=reload_solver_models(c,"source-check")
            self.assertEqual((res["status"],res["reloaded"]),("PASS",5))
        self.c.execute("UPDATE document_sections SET text='rewritten' WHERE locator='2025-12-25'")
        self.assertEqual(self.call()["status"],"UNVERIFIED_ARCHIVE")
        self.assertNotEqual(reload_solver_models(self.c,"source-check")["status"],"PASS")

    def test_calendar_and_press_structure_fail_closed(self):
        raw=fixture(g.PLAIN)
        for modified in [raw.replace(b"20251224",b"20251225"),raw.replace(b"20250208",b"20250209"),
                         raw.replace(b",2,",b",1,",1),b"\n".join(raw.splitlines()[:-1])]:
            with self.assertRaises(ValueError):g.parse(g.PLAIN,modified)
        with self.assertRaises(ValueError):g.press(PRESS.replace("辦公日曆表".encode(),"學校日曆表".encode()))
