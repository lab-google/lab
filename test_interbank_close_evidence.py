from contextlib import closing
import csv
import gzip
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from core import interbank_close_evidence as fx
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record


def fixture(key):
    days=["20251224","20251226","20251229","20261030"]
    rates=["31.480","31.455","31.511","32.478"]
    if key==fx.ANNUAL:
        rows="".join(f"<tr><td>{d[:4]}/{d[4:6]}/{d[6:]}</td><td>{v}</td></tr>" for d,v in zip(days[:3],rates[:3]))
        return ("<title>中央銀行-2025年 新臺幣對美元銀行間成交之收盤匯率─日資料</title>"
                '<section class="cp"><table><tr><th>Date</th><th>NTD/USD</th></tr>'+rows+'</table></section>').encode()
    out=io.StringIO(newline="")
    writer=csv.writer(out)
    writer.writerow(fx.HEADERS[key])
    for d,v in zip(days,rates,strict=True):
        if key==fx.DAILY:
            writer.writerow([d,v])
        else:
            writer.writerow([d,"30.00","35.00",v,"42.000","7.50"])
    if key==fx.RESEARCH:
        writer.writerow(["20251225","30.00","35.00","-","42.000","7.50"])
    else:
        writer.writerow(["20261218","33.105"])
    return out.getvalue().encode()


class InterbankCloseTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)))

    def ingest(self,replacements=None):
        out={}
        for key in fx.URLS:
            raw=(replacements or {}).get(key,fixture(key))
            h=digest(raw)
            (self.root/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
            self.assertEqual(URLS[key],fx.URLS[key])
            source(self.c,key,URLS[key],key)
            out[key]=index(self.c,key,raw,h)
        self.c.execute("UPDATE documents SET fetched_at='2026-12-18T12:00:00+00:00'")
        self.c.commit()
        return out

    def lookup(self,r,day="2025-12-24"):
        return fx.lookup(self.c,self.root,{k:v["raw_sha256"] for k,v in r.items()},day)

    def test_matches_and_distinct_absence_levels(self):
        r=self.ingest()
        match=self.lookup(r)
        self.assertEqual((match["status"],match["rate_thousandths_twd_per_usd"]),(fx.STATUS,31480))
        self.assertEqual(len(match["provenance"]),3)
        dayless=self.lookup(r,"2025-12-25")
        self.assertEqual(dayless["status"],"SOURCE_DATE_NOT_CORROBORATED")
        self.assertNotIn("rate_thousandths_twd_per_usd",dayless)
        self.assertEqual(dayless["provenance"][fx.RESEARCH]["status"],"EXPLICIT_NO_VALUE")
        latest=self.lookup(r,"2026-12-18")
        self.assertEqual(latest["provenance"][fx.RESEARCH]["status"],"OUTSIDE_SOURCE_RANGE")
        self.assertNotIn(fx.ANNUAL,latest["provenance"])
        self.assertNotIn("rate_thousandths_twd_per_usd",latest)
        self.assertEqual(self.lookup({k:r[k] for k in (fx.DAILY,fx.RESEARCH)})["status"],"ARCHIVE_UNAVAILABLE")

    def test_same_unit_and_date_disagreement_refuses_number(self):
        wrong=fixture(fx.RESEARCH).replace(b"31.480",b"31.481")
        r=self.ingest({fx.RESEARCH:wrong})
        match=self.lookup(r)
        self.assertEqual(match["status"],"SOURCE_VALUE_DISAGREEMENT")
        self.assertNotIn("rate_thousandths_twd_per_usd",match)
        with self.assertRaises(ValueError):
            fx.parse(fx.DAILY,fixture(fx.DAILY).replace(b"NTD/USD",b"USD/NTD"))
        with self.assertRaises(ValueError):
            fx.parse(fx.DAILY,fixture(fx.DAILY)+b"20251224,31.480\n")

    def test_real_readonly_path_and_model_persistence(self):
        r=self.ingest()
        out=fx.audit(self.c,"fixture",r,self.root,record)
        self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
        self.assertEqual(len(out["checks"]),8)
        self.assertEqual(out["years"]["2025"]["counts"][fx.STATUS],3)
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as conn:
            self.assertEqual(reload_solver_models(conn,"fixture")["reloaded"],8)
        before=digest(self.db.read_bytes())
        cmd=[sys.executable,"-m","core.query","--db",str(self.db),"cbc-interbank-close-evidence",
             "--raw-dir",str(self.root),"--date","2025-12-24"]
        for option,k in zip(("daily","research","annual"),fx.URLS,strict=True):
            cmd.extend(["--"+option+"-snapshot",r[k]["raw_sha256"]])
        reply=json.loads(subprocess.check_output(cmd))
        self.assertEqual(digest(self.db.read_bytes()),before)
        self.assertEqual(reply["rate_thousandths_twd_per_usd"],31480)
        dst=self.root/(r[fx.DAILY]["raw_sha256"]+".gz")
        dst.write_bytes(gzip.compress(b"wrong"))
        self.assertEqual(self.lookup(r)["status"],"ARCHIVE_UNAVAILABLE")
