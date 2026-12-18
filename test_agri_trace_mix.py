import gzip
from pathlib import Path
import tempfile
import unittest

from core.agri_trace import KEY,URL
from core.agri_trace_mix import inspect_mix
from core.db import canonical,connect,digest,source
from core.pipeline import index
from core.query import readonly
from core.rehydrate import reload_solver_models
from core.usability import record


def row(trace,gross="20",weight="5",**extra):
    return {"交易日期":"2026-12-15","作物代號":"A1","市場代號":"104","溯源代號":trace,
            "交易金額_元":gross,"交易量_公斤":weight,**extra}


class ArchivedTraceMix(unittest.TestCase):
    def test_mass_partition_keeps_unknown_absence_separate_and_reopens(self):
        rows=[row("X","40","13"),row("7","12","2"),row("6","9","5"),
              row("4",市場代號="105"),row("4",作物代號="A2"),row("4",交易日期="2026-12-14")]
        raw=canonical(rows).encode();h=digest(raw)
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d);db=dest/"test.sqlite"; archived=dest/(h+".gz")
            archived.write_bytes(gzip.compress(raw))
            args=(h,"2026-12-15","A1","104")
            with connect(db) as c:
                source(c,KEY,URL,KEY);index(c,KEY,raw,h)
                out=inspect_mix(c,*args,raw_dir=dest,diagnostic=("official-mix",record))
                self.assertEqual(out["status"],"VERIFIED_ARCHIVED_TRACE_MIX")
                self.assertEqual([x["status"] for x in out["checks"]],["SAT","UNSAT"])
            previous=db.read_bytes()
            with readonly(db) as c:
                result=inspect_mix(c,*args,raw_dir=dest)
                self.assertEqual((result["published_rows"],result["amount_twd"],result["kilograms"],
                                  result["weighted_twd_per_kg"]),(3,"61","20","61/20"))
                o=result["groups"]["organic"]; t=result["groups"]["traceability"]
                self.assertEqual(o,{"status":"NOT_LISTED_IN_ARCHIVE","observed_codes":[]})
                self.assertEqual((t["observed_codes"],t["kilograms"],t["weighted_twd_per_kg"],
                                  t["share_of_reported_kilograms"]),(["6","7"],"7","3","7/20"))
                self.assertEqual(result["groups"]["other"]["share_of_reported_kilograms"],"13/20")
                self.assertEqual(reload_solver_models(c,"official-mix")["reloaded"],2)
                self.assertEqual(c.total_changes,0)
                self.assertEqual(inspect_mix(c,*args,raw_dir=dest,verify_codebook=True),
                                 {"status":"CODEBOOK_ARCHIVE_UNAVAILABLE"})
            self.assertEqual(db.read_bytes(),previous)
            archived.write_bytes(gzip.compress(raw.replace(b'"13"',b'"14"')))
            with readonly(db) as c:
                self.assertEqual(inspect_mix(c,*args,raw_dir=dest),{"status":"RAW_ARCHIVE_UNAVAILABLE"})

    def test_refuses_ambiguous_or_unknown_codes_and_unbound_sections(self):
        for suspect in (row("9"),row("X"),row("4",weight="0"),row("4",作物代號=None)):
            raw=canonical([row("X"),suspect]).encode();h=digest(raw)
            with self.subTest(row=suspect),connect(":memory:") as c:
                source(c,KEY,URL,KEY);index(c,KEY,raw,h)
                self.assertEqual(inspect_mix(c,h,"2026-12-15","A1","104"),{"status":"UNVERIFIED_TRACE_MIX"})
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY); raw=canonical([row("4")]).encode();h=digest(raw);index(c,KEY,raw,h)
            c.execute("UPDATE document_sections SET id=? WHERE locator='0'",("wrong-section",))
            self.assertEqual(inspect_mix(c,h,"2026-12-15","A1","104"),{"status":"UNVERIFIED_TRACE_MIX"})

    def test_exact_day_market_closure_is_distinct_from_no_data_or_contradiction(self):
        closed=row("休市","0","0",作物代號="rest")
        for records,expected in (([closed],"MARKET_CLOSED_IN_ARCHIVE"),
                                ([row("X",作物代號="A2")],"NO_CROP_OBSERVATION"),
                                ([row("X",市場代號="105")],"NO_MARKET_OBSERVATION"),
                                ([closed,row("X",作物代號="A2")],"UNVERIFIED_MARKET_CLOSURE"),
                                ([closed,closed],"UNVERIFIED_MARKET_CLOSURE"),
                                ([{**closed,"交易量_公斤":"1"}],"UNVERIFIED_MARKET_CLOSURE")):
            with self.subTest(expected=expected),connect(":memory:") as c:
                source(c,KEY,URL,KEY);raw=canonical(records).encode();h=digest(raw);index(c,KEY,raw,h)
                out=inspect_mix(c,h,"2026-12-15","A1","104")
                self.assertEqual(out["status"],expected)
                self.assertNotIn("amount_twd",out)
                if expected=="MARKET_CLOSED_IN_ARCHIVE":self.assertEqual(out["closure_rows"][0]["locator"],"0")
