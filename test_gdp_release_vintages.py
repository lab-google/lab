import gzip
import json
from contextlib import closing
from datetime import datetime,timedelta
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from core import gdp_release_vintages as g
from core.db import check,connect,digest,source
from core.pipeline import index,URLS
from core.rehydrate import reload_solver_models
from core.usability import record

HEADS={
    g.JULY:"115年第2季經濟成長率概估統計saar為9.91％，yoy為12.92％",
    g.AUG:"115年第2季經濟成長率saar為5.70％，yoy為12.93％；預測115年為11.05％",
    g.OCT:"115年第3季經濟成長率概估統計saar為13.48％，yoy為14.36％",
    g.NOV:"115年第3季經濟成長率saar為11.94％，yoy為14.39％；預測115年為13.28％",
}
DATES={g.JULY:"115-07-31",g.AUG:"115-08-14",g.OCT:"115-10-30",g.NOV:"115-11-27"}
BODIES={
    g.JULY:"一、115年第2季未經季節調整實質GDP與114年同季比較之經濟成長率(yoy)概估為12.92％，較5月預測數(10.83％)增加2.09個百分點。",
    g.AUG:"(二)115年第2季實質GDP初步統計yoy為12.93％(7月概估數為12.92％)，經季節調整後對上季增率折成年率(saar)為5.70％。",
    g.OCT:"一、115年第3季未經季節調整實質GDP與114年同季比較之經濟成長率(yoy)概估為14.36％，較8月預測數(11.42％)增加2.94個百分點。",
    g.NOV:"二、115年第1、2季經濟成長率(yoy)修正為15.44％(原統計為15.43％)及13.31％(12.93％)；第3季初步統計經濟成長率為14.39％，較10月概估數14.36％增加0.03個百分點。",
}


def fixture(k,headline=None,body=None):
    if k==g.INDEX:
        return '<table><tbody>'+''.join(
            f'<tr><td><a href="News_Content.aspx?n=2677&amp;s={g.CODES[key]}">{title}</a></td>'
            f'<td>{DATES[key]}</td><td>國民所得</td><td>綜合統計處</td></tr>'
            for key,title in HEADS.items())+'</tbody></table>'
    return (f'<div id="CCMS_Content"><div class="simple-text title"><h3>{headline or HEADS[k]}</h3></div>'
            f'<div class="essay"><div class="p"><p>{body or BODIES[k]}</p></div></div></div>')


class GdpReleaseVintagesTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.path=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.path)))

    def ingest(self,data=None):
        out={}
        for key in g.URLS:
            raw=((data or {}).get(key) or fixture(key)).encode()
            h=digest(raw)
            (self.root/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
            self.assertEqual(URLS[key],g.URLS[key])
            source(self.c,key,URLS[key],key)
            out[key]=index(self.c,key,raw,h)
        # Fixed synthetic system capture for fixture portability on other dates.
        self.c.execute("UPDATE documents SET fetched_at='2026-12-18T12:00:00+00:00'")
        self.c.commit()
        return out

    def lookup(self,h,period="2026Q2",d="2026-11-27"):
        return g.lookup(self.c,self.root,h,period,d)

    def test_publication_vintages_and_no_hindsight(self):
        r=self.ingest()
        h={key:r[key]["raw_sha256"] for key in g.URLS}
        for period,day,wanted,stage in (
                ("2026Q2","2026-07-31",1292,"advance"),("2026Q2","2026-11-26",1293,"preliminary"),
                ("2026Q2","2026-11-27",1331,"revised"),("2026Q3","2026-11-26",1436,"advance"),
                ("2026Q3","2026-11-27",1439,"preliminary")):
            with self.subTest(period=period,day=day):
                seen=self.lookup(h,period,day)
                self.assertEqual((seen["status"],seen["value_bps"],seen["stage"]),(g.STATUS,wanted,stage))
                self.assertTrue(all(x["published_on"]<=day for x in seen["vintages"]))
        self.assertEqual(self.lookup(h,d="2026-07-30")["status"],"NO_PUBLICATION_BY_CUTOFF")
        self.assertEqual(self.lookup(h,d="2026-12-19")["status"],"CUTOFF_AFTER_CAPTURE")
        h.pop(g.NOV)
        self.assertEqual(self.lookup(h,d="2026-11-26")["value_bps"],1293)
        self.assertEqual(self.lookup(h,d="2026-11-27")["status"],"ARCHIVE_UNAVAILABLE")

    def test_amount_identity_broken_chain_and_tampered_db_fail_closed(self):
        r=self.ingest({g.NOV:fixture(g.NOV,body=BODIES[g.NOV].replace("13.31％(12.93％)","13.31％(12.94％)"))})
        h={key:r[key]["raw_sha256"] for key in g.URLS}
        self.assertEqual(self.lookup(h)["status"],"BROKEN_REVISION_CHAIN")
        self.c.execute("UPDATE document_sections SET text='tampered index' WHERE document_id=?",(r[g.INDEX]["document_id"],))
        self.assertEqual(self.lookup(h)["status"],"ARCHIVE_UNAVAILABLE")
        with self.assertRaises(ValueError):
            g.parse(g.AUG,fixture(g.AUG,body=BODIES[g.AUG].replace("yoy為12.93","yoy為5.70")).encode())

    def test_dated_index_identity_and_readonly_cli_actual_proofs(self):
        r=self.ingest()
        out=g.audit(self.c,"test",r,self.root,record)
        self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
        self.assertEqual(len(out["checks"]),10)
        check(self.c);self.c.commit()
        with closing(connect(self.path)) as reopen:
            self.assertEqual(reload_solver_models(reopen,"test")["reloaded"],10)
            self.assertEqual(reopen.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0],0)
        before=digest(self.path.read_bytes())
        got=json.loads(subprocess.check_output([sys.executable,"-m","core.query","--db",str(self.path),
              "dgbas-gdp-vintage","--raw-dir",str(self.root),"--as-of","2026-11-27","--period","2026Q3",
              "--index-snapshot",r[g.INDEX]["raw_sha256"],"--october-snapshot",r[g.OCT]["raw_sha256"],
              "--november-snapshot",r[g.NOV]["raw_sha256"]]))
        self.assertEqual(digest(self.path.read_bytes()),before)
        self.assertEqual((got["value_bps"],got["revision_bps"]),(1439,3))
        self.assertEqual(got["vintages"][-1]["publication_index"]["published_on"],"2026-11-27")
