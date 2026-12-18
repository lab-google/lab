from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import gzip,unittest

from core import taipei_water_archive as t
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record


def faq(key):
    head=("105年3月1日以前" if key==t.OLD else "自105年3月1日起")+"水費應繳總金額如何計算?"
    rate="5.20" if key==t.OLD else "6.70"
    gap="4" if key==t.OLD else "34"
    published="126" if key==t.OLD else "134"
    rates=["5.00","5.20","5.70","6.50","7.60"] if key==t.OLD else ["5.0","6.7","8.5","14.0","20.0"]
    offsets=["-",gap,"34","194","1,294"] if key==t.OLD else ["-",gap,"142","1,242","7,242"]
    def tr(*row):return "<tr>"+"".join(f"<td>{v}</td>" for v in row)+"</tr>"
    body=("內含5%營業稅。水費金額計算至元為止，元以下按四捨五入計算。自105年3月1日起實施。"
          f"用水費(含營業稅)：{rate}元【21-60度單價】＊25度-{gap}元【累進差額】={published}元。")
    rows=(tr("用水量級別",*t.ROMAN)+tr("用水量(立方公尺)","1~20","21~60","61~200","201~1,000","1,001以上")
          +tr("每立方公尺單價(元)",*rates)+tr("累進差額(元)",*offsets))
    return (f'<meta property="og:title" content="{head}"><div id="CCMS_Content"><div class="essay">{body}<table>{rows}</table></div></div>').encode()


class TaipeiWaterArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()));self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)));self.rs={}
        for k in t.URLS:
            raw=faq(k);sha=digest(raw)
            self.assertEqual(URLS[k],t.URLS[k]);source(self.c,k,URLS[k],k)
            self.rs[k]=index(self.c,k,raw,sha);(self.root/(sha+".gz")).write_bytes(gzip.compress(raw))

    def get(self,q=25,day="2016-03-01",known_at="2100-01-01T00:00:00Z"):
        return t.lookup(self.c,self.root,[self.rs[k]["raw_sha256"] for k in t.URLS],q,day,known_at)

    def test_real_boundary_shape_and_half_up(self):
        b=self.get(day="2016-02-29");a=self.get()
        self.assertEqual((b["selected_edition"],b["usage_charge_cents_twd_before_rounding"],b["usage_charge_rounded_twd"]),(t.OLD,12600,126))
        self.assertEqual((a["selected_edition"],a["usage_charge_cents_twd_before_rounding"],a["usage_charge_rounded_twd"]),(t.NEW,13350,134))
        for q,n in [(1,1),(20,1),(21,2),(60,2),(61,3),(200,3),(201,4),(1000,4),(1001,5)]:
            self.assertEqual(self.get(q)["band"]["band"],n)
        self.assertEqual(self.get(day="2016-01-31")["status"],"OUTSIDE_REPLAY_MONTHS")
        self.assertEqual(self.get(day="2016-04-01")["status"],"OUTSIDE_REPLAY_MONTHS")
        self.assertEqual(self.get(known_at="2016-04-01T00:00:00+08:00")["status"],"NOT_KNOWN_AT_CUTOFF")
        with self.assertRaises(ValueError):self.get(0)

    def test_rehydrate_and_integrity(self):
        outcome=t.audit(self.c,"checks",self.rs,self.root,record)
        self.assertEqual(outcome["status"],"DIAGNOSTIC_Z3")
        self.assertEqual(len(outcome["checks"]),12)
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            o=reload_solver_models(c,"checks")
            self.assertEqual((o["status"],o["reloaded"]),("PASS",12))
        self.c.execute("UPDATE document_sections SET text='changed' WHERE locator='band:5'")
        self.assertEqual(self.get()["status"],"UNVERIFIED_ARCHIVE")
        self.assertNotEqual(reload_solver_models(self.c,"checks")["status"],"PASS")

    def test_table_and_official_example_have_to_agree(self):
        raw=faq(t.NEW)
        for mutant in (raw.replace(b"21~60",b"22~60"),raw.replace(b"7,242",b"7,241"),
                       raw.replace(b"=134",b"=133"),raw.replace("四捨五入".encode(),"無條件進位".encode())):
            with self.assertRaises(ValueError):t.parse(t.NEW,mutant)
