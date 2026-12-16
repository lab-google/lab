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
