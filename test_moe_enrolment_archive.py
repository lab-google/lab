import csv
import gzip
import io
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core import moe_enrolment_archive as m
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record

CAT=(f"<div class='spotlight-box'><h2>{m.TITLE}</h2><div class='subtitle'>{m.CHANGE}；"
     "本資料集以每年10月15日為資料標準日</div></div>").encode()


def fixture(key):
    rise=key==m.ROLLING
    years=(113,114) if rise else (111,112)
    header=[*m.ID,*m.TOTAL,*(m.PREP if rise else ()),*m.GRADES,*m.TAIL]
    s=io.StringIO();out=csv.writer(s);out.writerow(header)
    for y in years:
        prep=[1,3] if rise else []
        a,b=20+(prep[0] if prep else 0),10+(prep[1] if prep else 0)
        out.writerow([y,"0001","教學測試","D 日","B 學士",a+b,a,b,*prep,20,10,*([0]*14),"30 臺北市","1 一般"])
    return s.getvalue().encode()


class MoeEnrolmentTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()));self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)));self.reports={}
        for k in m.URLS:
            self.assertEqual(URLS[k],m.URLS[k]);source(self.c,k,m.URLS[k],k)
            b=CAT if k==m.CATALOG else fixture(k);h=digest(b)
            (self.root/(h+".gz")).write_bytes(gzip.compress(b));self.reports[k]=index(self.c,k,b,h)

    def call(self,first=112,last=113,t="2100-01-01T00:00:00Z"):
        return m.lookup(self.c,self.root,[self.reports[k]["raw_sha256"] for k in m.URLS],first,last,t)

    def test_cross_definition_not_a_numeric_change(self):
        got=self.call()
        self.assertEqual(got["comparability"],"COHORT_DEFINITION_CHANGED")
        self.assertIsNone(got["same_scope_numeric_difference"])
        a,b=got["years"]
        self.assertEqual((a["reference_date"],b["reference_date"]),("2023-10-15","2024-10-15"))
        self.assertIsNone(a["statistics"]["prep_male"]);self.assertEqual(b["statistics"]["prep_female"],3)
        self.assertEqual(self.call(113,114)["same_scope_numeric_difference"],0)
        self.assertEqual(self.call(114,115)["status"],"ACADEMIC_YEAR_NOT_ARCHIVED")
        self.assertEqual(self.call(t="2024-10-16T00:00:00+08:00")["status"],"NOT_KNOWN_AT_CUTOFF")

    def test_source_count_and_sqlite_integrity(self):
        rr=m.audit(self.c,"moe",self.reports,self.root,record)
        self.assertEqual((rr["status"],len(rr["checks"])),("DIAGNOSTIC_Z3",6))
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            r=reload_solver_models(c,"moe");self.assertEqual((r["status"],r["reloaded"]),("PASS",6))
        self.c.execute("UPDATE document_sections SET text='changed' WHERE locator='academic-year:113'")
        self.assertEqual(self.call()["status"],"UNVERIFIED_ARCHIVE")
        self.assertNotEqual(reload_solver_models(self.c,"moe")["status"],"PASS")

    def test_temporal_schema_and_inconsistent_component_rejected(self):
        for b in (fixture(m.HISTORY).replace(b",30,20,10,",b",29,20,10,",1),
                  fixture(m.HISTORY).replace(b"111,",b"113,",1),fixture(m.ROLLING)):
            with self.assertRaises(ValueError):m.parse(m.HISTORY,b)
        with self.assertRaises(ValueError):
            m.parse(m.CATALOG,CAT.replace("113學年".encode(),"114學年".encode()))
