import unittest,tempfile
from pathlib import Path
from datetime import date
from core.db import connect,source,digest
from core.pipeline import index
from core.official_finance import URL
from core.cbc_term_deposits import evaluate
from core.usability import record,latest
from test_cbc_term_deposits import row,make

class CBCInstitutionComparison(unittest.TestCase):
    def test_same_band_only_and_distinct_institutions(self):
        a=row(rate="01000")
        b=row(rate="01500")
        b[1:3]=["0050000","第二銀行"]
        c=row(lower="00060",upper="00089",label="2月",rate="09900")
        c[1:3]=["0050000","第二銀行"]
        d=row("定期儲蓄存款","40",rate="09900")
        raw=make([a,b,c,d])
        with tempfile.TemporaryDirectory() as tmp:
            db=connect(Path(tmp)/"test.sqlite")
            self.addCleanup(db.close)
            source(db,"bank_deposit_cbc",URL,"finance")
            result=evaluate(db,"run",{"bank_deposit_cbc":index(db,"bank_deposit_cbc",raw,digest(raw))},
                record,latest,as_of=date(2026,12,15))["institution_comparison"]
            self.assertEqual(result["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(result["comparable_bands"],1)
            self.assertEqual(result["single_institution_bands"],2)
            r=result["top_rate_gaps"][0]
            self.assertEqual(r["annual_rate_gap_percentage_points"],"1/2")
            self.assertEqual(r["highest"][0]["bank_code"],"0050000")
            self.assertEqual(r["lowest"][0]["bank_code"],"0040000")
            self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in result["checks"]))

    def test_mismatched_range_proof_withholds_ranking(self):
        a=row(rate="01000")
        b=row(rate="01500")
        b[1:3]=["0050000","第二銀行"]
        raw=make([a,b])
        def fault(c,run,domain,key,solver,want,refs,scope):
            if domain=="cbc_institution_comparison" and key.endswith(":incorrect_range"):
                want="SAT"  # Inject mismatched validation after the actual Z3 check.
            return record(c,run,domain,key,solver,want,refs,scope)
        with tempfile.TemporaryDirectory() as tmp:
            with connect(Path(tmp)/"test.sqlite") as db:
                source(db,"bank_deposit_cbc",URL,"finance")
                out=evaluate(db,"run",{"bank_deposit_cbc":index(db,"bank_deposit_cbc",raw,digest(raw))},
                    fault,latest,as_of=date(2026,12,15))
                result=out["institution_comparison"]
                self.assertEqual(out["status"],"FAILED")
                self.assertEqual(result["status"],"FAILED")
                self.assertEqual(result["comparable_bands"],1)
                self.assertEqual(result["top_rate_gaps"],[])
                self.assertTrue(any(not x["matched"] for x in result["checks"]))

    def test_exact_band_discloses_effective_clock_and_preserves_unknown_clock(self):
        from core.cbc_term_deposits import lookup
        with tempfile.TemporaryDirectory() as tmp,connect(Path(tmp)/"test.sqlite") as db:
            source(db,"bank_deposit_cbc",URL,"finance")
            for clock in ("0900","2460",""):
                a=row(rate="01000",effective="1151215");a[11]=clock
                raw=make([a]);receipt=index(db,"bank_deposit_cbc",raw,digest(raw))
                args=(db,receipt["raw_sha256"],"2026-12-15","0040000","term","fixed",30)
                answer=lookup(*args)
                self.assertEqual(answer["status"],"VERIFIED_HISTORICAL_OBSERVATION")
                if clock=="0900":
                    self.assertEqual(answer["matches"][0]["effective_at_taipei"],"2026-12-15T09:00:00+08:00")
                    self.assertEqual(lookup(*args,effective_by="2026-12-15T08:59+08:00")["status"],"NO_EFFECTIVE_OBSERVATION")
                    self.assertEqual(lookup(*args,effective_by="2026-12-15T09:00+08:00")["status"],"VERIFIED_HISTORICAL_OBSERVATION")
                else:
                    self.assertIsNone(answer["matches"][0]["effective_at_taipei"])
                    self.assertEqual(lookup(*args,effective_by="2026-12-15T09:00+08:00")["status"],"EFFECTIVE_TIME_UNAVAILABLE")
