from contextlib import closing
from tempfile import TemporaryDirectory
from pathlib import Path
import gzip,unittest

from core import post_letter_archive as p
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record

BANDS=["不逾20","21-50","51-100","101-250","251-500"]
BASE=[8,16,24,40,72]
ED="民國108年11月1日起實施 單位：新臺幣元"
SPECIAL='<table class="TableStyle_02"><tr><td>資費別</td><td>計算標準</td><td>資費(新台幣元)</td></tr><tr><td>掛號費</td><td rowspan="2">除普通資費外另加</td><td>每件</td><td>20</td></tr><tr><td>限時費</td><td>每件</td><td>7</td></tr></table>'


def tr(*r):
    return "<tr>"+"".join(f"<td>{x}</td>" for x in r)+"</tr>"


def fixture(key):
    grid=[[b,b+7,b+20,b+27] for b in BASE]
    if key==p.FULL:
        head=tr("重量(公克)",*p.CELLS[key],"掛號附回執","限時掛號附回執")
        rows="".join(tr(b,*vals,43,50) for b,vals in zip(BANDS,grid,strict=True))
        content=f'<ul id="accordion-2"><li><a>信函</a><ul><li><p>{ED}</p><table class="rwd-table--expense">{head}{rows}</table></li></ul></li></ul>'
    else:
        head=tr("種類","計費標準")+tr(*[n+"公克" for n in BANDS],"501-1000公克","1001-2000公克","備註")
        rows=""
        for i,amounts in enumerate(zip(*grid,strict=True)):
            rows+=tr(*(["信函"] if i==0 else []),p.CELLS[key][i],*amounts,123,155)
        content=f'<div class="article"><div class="Align_Right">{ED}</div><table class="rwd-table--conciseTariffs">{head}{rows}<tr><td>附回執</td></tr></table></div>'
    return f'<div id="Contents">{content}{SPECIAL}</div>'.encode()


class PostalArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()));self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)));self.reports={}
        for k in p.URLS:
            self.assertEqual(URLS[k],p.URLS[k]);source(self.c,k,p.URLS[k],k)
            self.ingest(k,fixture(k))

    def ingest(self,k,b):
        h=digest(b);(self.root/(h+".gz")).write_bytes(gzip.compress(b))
        self.reports[k]=index(self.c,k,b,h)

    def get(self,grams=20,service="priority-registered",effective="2019-11-01",known="2100-01-01T00:00:00Z"):
        return p.lookup(self.c,self.root,[self.reports[k]["raw_sha256"] for k in p.URLS],grams,service,effective,known)

    def test_intervals_and_service_flags(self):
        for grams,cost in [(1,35),(20,35),(21,43),(50,43),(51,51),(100,51),(101,67),(250,67),(251,99),(500,99)]:
            self.assertEqual(self.get(grams)["postage_twd"],cost)
        self.assertEqual(self.get(20,"ordinary")["postage_twd"],8)
        self.assertEqual(self.get(20,"registered")["postage_twd"],28)
        for grams in (0,501):
            self.assertEqual(self.get(grams)["status"],"OUTSIDE_SUPPORTED_WEIGHT")
        self.assertEqual(self.get(effective="2019-10-31")["status"],"NO_EXACT_EFFECTIVE_EDITION")
        self.assertEqual(self.get(known="2020-01-01T00:00:00+08:00")["status"],"NOT_KNOWN_AT_CUTOFF")

    def test_invariants_rehydrate_and_fail_closed(self):
        r=p.audit(self.c,"post",self.reports,self.root,record)
        self.assertEqual((r["status"],len(r["checks"])),("DIAGNOSTIC_Z3",22))
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            replay=reload_solver_models(c,"post")
            self.assertEqual((replay["status"],replay["reloaded"]),("PASS",22))
        self.ingest(p.SHORT,fixture(p.SHORT).replace(b"<td>35</td>",b"<td>36</td>",1))
        self.assertEqual(self.get()["status"],"SOURCES_DISAGREE")
        self.c.execute("UPDATE document_sections SET text='altered' WHERE locator='weight:20'")
        self.assertEqual(self.get()["status"],"UNVERIFIED_ARCHIVE")
        self.assertNotEqual(reload_solver_models(self.c,"post")["status"],"PASS")

    def test_scope_shape_and_shared_addon_text(self):
        for raw in [fixture(p.FULL).replace("信函".encode(),"印刷物".encode()),
                    fixture(p.FULL).replace(b"21-50",b"22-50"),
                    fixture(p.FULL).replace(b'rowspan="2"',b'rowspan="1"')]:
            with self.assertRaises(ValueError):p.parse(p.FULL,raw)
