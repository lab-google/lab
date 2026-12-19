from contextlib import closing
from datetime import datetime,timezone
import gzip
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.sax.saxutils import escape
from zipfile import ZipFile

from core import moa_disaster_archive as m
from core.db import connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record


def ods(key, *, unit=m.UNIT, dup=False, malformed=False):
    def cell(v=""):
        return f"<t:table-cell><x:p>{escape(v)}</x:p></t:table-cell>"
    def total(v):
        if v is None:
            return cell("-")
        return f'<t:table-cell o:value-type="float" o:value="{v}"><x:p>{int(float(v)+.5):,}</x:p></t:table-cell>'
    def row(*part):
        return "<t:table-row>"+"".join(part)+"".join([cell()]*(11-len(part)))+"</t:table-row>"
    year=m.YEARS[key]
    strips=[row(),row(cell("年報"),*(cell() for _ in range(9)),cell(m.FORM)),row(),
            row(cell(m.TITLE+("(第二次修正)" if year==113 else ""))),
            row(*(cell() for _ in range(8)),cell(unit)),row(cell(f"中華民國{year}年")),
            row(cell(),cell(),cell("總計")),row(cell(),cell(),cell("產物損失"),cell("設施損失"))]
    for i,name in enumerate(m.REGIONS):
        candidate=m.REGIONS[i-1] if dup and i==2 else name
        product=None if name=="連江縣" else ("1000.5" if year==114 else "1200.4")
        facility=None if name=="連江縣" or (name=="新北市" and year==114) else "20"
        t=total(product)
        if malformed and name=="新北市":
            t=t.replace('>1,001<','>1,000<')
        strips.append(row(cell(candidate),cell(),t,total(facility)))
    b=BytesIO()
    with ZipFile(b,"w") as z:
        z.writestr("mimetype",m.MIME)
        z.writestr("content.xml",
            f'<o:document-content xmlns:o="{m.O[1:-1]}" xmlns:t="{m.T[1:-1]}" xmlns:x="{m.P[1:].split("}")[0]}">'
            '<o:body><o:spreadsheet><t:table t:name="1">'+"".join(strips)+'</t:table></o:spreadsheet></o:body></o:document-content>')
    return b.getvalue()


class DisasterRegistryTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.root/"run.sqlite";self.c=self.enterContext(closing(connect(self.db)));self.rs={}
        for k,v in m.URLS.items():
            self.assertEqual(URLS[k],v)
            raw=ods(k);h=digest(raw);source(self.c,k,v,k)
            (self.root/(h+".gz")).write_bytes(gzip.compress(raw))
            self.rs[k]=index(self.c,k,raw,h)
        self.shas=[self.rs[k]["raw_sha256"] for k in m.URLS]

    def lookup(self,region="嘉義縣",at="2100-01-01T00:00:00Z"):
        return m.lookup(self.c,self.root,self.shas,region,at)

    def test_scope_cells_display_rounding_and_unknown(self):
        out=self.lookup()
        self.assertEqual(out["status"],"VERIFIED_ARCHIVED_TOTALS")
        self.assertEqual(out["comparison"]["product"]["delta_thousand_twd"],-199)
        self.assertEqual(out["comparison"]["facility"]["delta_thousand_twd"],0)
        self.assertEqual([e["row"]["values"]["product"]["cell"] for e in out["evidence"]],["C22","C22"])
        missing=self.lookup("新北市")["comparison"]["facility"]
        self.assertEqual(missing["status"],"MISSING_PUBLISHER_AMOUNT")
        self.assertNotIn("delta_thousand_twd",missing)
        self.assertEqual(self.lookup("連江縣")["status"],"NO_COMPARABLE_AMOUNTS")
        self.assertEqual(self.lookup("桃園縣")["status"],"REGION_NOT_IN_REPORT")

    def test_wrong_unit_wrong_statistical_year_disagreement_and_duplicate(self):
        for raw in (ods(m.Y114,unit="單位：元"),ods(m.Y113),ods(m.Y114,dup=True),ods(m.Y114,malformed=True),b"report_name,year\nA,114"):
            with self.subTest(size=len(raw)),self.assertRaises((ValueError,m.BadZipFile)):
                m.parse(m.Y114,raw)

    def test_historical_cutoff_exact_byte_and_sqlite_source_binding(self):
        self.assertEqual(self.lookup(at="2025-12-31T00:00:00Z")["status"],"NOT_KNOWN_AT_CUTOFF")
        report=m.audit(self.c,"moa",self.rs,self.root,record)
        self.assertEqual((report["status"],report["verified_regions"]),("DIAGNOSTIC_Z3",22))
        self.c.commit()
        with closing(connect(self.db)) as c:
            r=reload_solver_models(c,"moa",diagnostics_only=True,raw_dir=self.root)
            self.assertEqual((r["status"],r["reloaded"],r["source_bound_diagnostics"]),("PASS",44,44))
        self.c.execute("UPDATE document_sections SET text='fake' WHERE locator='嘉義縣'")
        self.assertEqual(self.lookup(),{"status":"UNVERIFIED_ARCHIVE"})
        self.assertEqual(reload_solver_models(self.c,"moa")["status"],"FAILED")
        self.c.rollback()
        (self.root/(self.shas[1]+".gz")).write_bytes(gzip.compress(ods(m.Y113)))
        self.assertEqual(self.lookup(),{"status":"UNVERIFIED_ARCHIVE"})
