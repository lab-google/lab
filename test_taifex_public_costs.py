from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.db import canonical, connect, digest, document, section, source
from core.rehydrate import reload_solver_models
from core.taifex_public_costs import evaluate, parse, URLS
from core.usability import latest, record

MARGIN="taifex_index_margin"
FEES="taifex_fee_schedule"
MARGINS={"Contract":"臺指選擇權風險保證金(C)值","Date":"20261214",
         "ClearingMargin":"0","MaintenanceMargin":"0","InitialMargin":"0"}
FEE={"Contract":"TX","TransactionFee":"12","ClearingFee":"8","SettlementFee":"8","FuturesTransactionTaxRate":"0.00002 "}


class TaifexCosts(unittest.TestCase):
    def test_option_parameters_and_phase_fees_are_not_account_totals(self):
        name,day,kind,values=parse(MARGINS,MARGIN)
        self.assertEqual((day,kind,values),("2026-12-14","option_risk_parameter",(0,0,0)))
        name,day,kind,values=parse(FEE,FEES)
        self.assertEqual((name,day,kind),("TX",None,"exchange_fee_components"))
        self.assertEqual(tuple(map(str,values)),("12","8","8","1/50000"))
        self.assertIsNone(parse({"Contract":""},FEES))
        with self.assertRaises(ValueError):
            parse({**FEE,"TransactionFee":"--"},FEES)

    def run_with_rows(self, fees, margins):
        with TemporaryDirectory() as tmp:
            c=connect(Path(tmp)/"lab.sqlite")
            report={}
            for key,rows in ((FEES,fees),(MARGIN,margins)):
                source(c,key,URLS[key],key)
                doc,_=document(c,key,"snapshot",rows,digest(rows))
                for i,row in enumerate(rows):
                    section(c,doc,str(i),canonical(row))
                report[key]={"status":"OBSERVED"}
            output=evaluate(c,"cost-test",report,record,latest)
            evidence_rows=c.execute("SELECT count(*) FROM evidence WHERE section_id IS NOT NULL").fetchone()[0]
            reload=reload_solver_models(c,"cost-test")
            c.close()
            return output,evidence_rows,reload

    def test_real_source_shapes_preserve_evidence_and_fail_for_ambiguous_terms(self):
        out,n,reload=self.run_with_rows([FEE,{"Contract":""}],[MARGINS])
        self.assertEqual((out["status"],n,reload["reloaded"]),("DIAGNOSTIC_Z3",2,2))
        self.assertEqual(out["sources"][FEES]["blank_placeholders"],1)
        self.assertEqual(out["sources"][MARGIN]["normalized_rows"][0]["kind"],"option_risk_parameter")
        bad,_,_=self.run_with_rows([FEE,{**FEE,"TransactionFee":"13"}],[{**MARGINS,"ClearingMargin":"10"}])
        self.assertEqual(bad["status"],"FAILED")
        self.assertEqual(bad["sources"][FEES]["ambiguous_identities"],1)
        self.assertEqual(bad["sources"][MARGIN]["status"],"FAILED")
