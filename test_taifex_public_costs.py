from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.db import canonical, connect, digest, document, section, source
from core.rehydrate import reload_solver_models
from core.taifex_public_costs import archive_payload, evaluate, parse, URLS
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
                doc,_=document(c,key,"snapshot",archive_payload(key,digest(rows),rows),digest(rows),{"source_url":URLS[key],"rows":len(rows)})
                for i,row in enumerate(rows):
                    section(c,doc,str(i),canonical(row))
                report[key]={"status":"OBSERVED","rows":len(rows),"raw_sha256":digest(rows)}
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

    def test_observed_receipt_must_match_current_complete_sections(self):
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"lab.sqlite") as c:
            source(c,FEES,URLS[FEES],FEES)
            old_rows=[FEE,{"Contract":""}]
            old,_=document(c,FEES,"snapshot",archive_payload(FEES,digest(old_rows),old_rows),digest(old_rows),{"source_url":URLS[FEES],"rows":len(old_rows)})
            for i,row in enumerate(old_rows):
                section(c,old,str(i),canonical(row))
            current_rows=[{**FEE,"TransactionFee":"13"},{"Contract":""}]
            current,_=document(c,FEES,"snapshot",archive_payload(FEES,digest(current_rows),current_rows),digest(current_rows),{"source_url":URLS[FEES],"rows":len(current_rows)})
            for i,row in enumerate(current_rows):
                section(c,current,str(i),canonical(row))
            old_receipt={FEES:{"status":"OBSERVED","rows":2,"raw_sha256":digest(old_rows)}}
            good_receipt={FEES:{"status":"OBSERVED","rows":2,"raw_sha256":digest(current_rows)}}
            self.assertEqual(evaluate(c,"ok",good_receipt,record,latest)["sources"][FEES]["status"],"DIAGNOSTIC_Z3")
            for run,receipt in (("old",old_receipt),("status-only",{FEES:{"status":"OBSERVED"}})):
                with self.subTest(run=run):
                    result=evaluate(c,run,receipt,record,latest)
                    self.assertEqual(result["sources"][FEES]["status"],"SOURCE_UNAVAILABLE")
                    self.assertEqual(result["checks"],[])
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator='1'",(current,))
            incomplete=evaluate(c,"incomplete",good_receipt,record,latest)
            self.assertEqual(incomplete["sources"][FEES]["status"],"SOURCE_UNAVAILABLE")
            self.assertEqual(incomplete["checks"],[])

    def test_option_triplets_are_exact_same_product_and_date_only(self):
        from core.taifex_public_costs import FIELDS
        def row(phase,day,values):
            return {**MARGINS,"Contract":f"臺指選擇權風險保證金({phase})值","Date":day,
                    **dict(zip(FIELDS[MARGIN],values))}
        a=row("A","20261214",("11","13","17"))
        b=row("B","20261214",("5","6","8"))
        c=row("C","20261214",("0","0","0"))
        stale={**c,"Date":"20261213"}
        out,_,reload=self.run_with_rows([FEE],[a,b,c,stale])
        margin=out["sources"][MARGIN]
        self.assertEqual(margin["option_risk_incomplete_triplets"],1)
        groups=margin["option_risk_comparisons"]
        self.assertEqual(len(groups),1)
        self.assertEqual(groups[0]["parameter_differences"]["MaintenanceMargin"],{"a_minus_b":"7","b_minus_c":"6"})
        self.assertEqual(len(set(groups[0]["evidence_ids"])),3)
        self.assertEqual(reload["reloaded"],6)
        out,_,_=self.run_with_rows([FEE],[a,b,stale])
        self.assertFalse(out["sources"][MARGIN]["option_risk_comparisons"])

    def test_one_edited_published_fee_cannot_pass_an_unchanged_snapshot_receipt(self):
        from core.pipeline import index
        raw=canonical([FEE,{"Contract":""}]).encode()
        with connect(":memory:") as c:
            source(c,FEES,URLS[FEES],FEES)
            receipt=index(c,FEES,raw,digest(raw))
            doc=latest(c,FEES)
            self.assertEqual(evaluate(c,"original",{FEES:receipt},record,latest)["sources"][FEES]["status"],"DIAGNOSTIC_Z3")
            c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator='0'",
                      (canonical({**FEE,"TransactionFee":"1200"}),doc))
            out=evaluate(c,"altered",{FEES:receipt},record,latest)
            self.assertEqual(out["sources"][FEES]["status"],"SOURCE_UNAVAILABLE")
            self.assertEqual(out["checks"],[])
            self.assertEqual(out["sources"][FEES]["normalized_rows"],[])
            with self.assertRaisesRegex(ValueError,"TAIFEX schedule raw"):
                index(c,FEES,raw,"0"*64)

    def test_exact_readonly_schedule_lookup_does_not_infer_date_or_accept_duplicate(self):
        from core.pipeline import index
        from core.taifex_public_costs import lookup_schedule
        with connect(":memory:") as c:
            entries=((FEES,[{"Contract":""},FEE]),(MARGIN,[MARGINS]))
            sha={}
            for key,rows in entries:
                source(c,key,URLS[key],key)
                raw=canonical(rows).encode();sha[key]=digest(raw)
                index(c,key,raw,sha[key])
            initial=c.total_changes
            fee=lookup_schedule(c,FEES,sha[FEES],"TX")
            self.assertEqual(fee["report_date"],None)
            self.assertEqual(fee["published"]["TransactionFee"],"12")
            self.assertEqual(fee["provenance"]["original_position"],1)
            margin=lookup_schedule(c,MARGIN,sha[MARGIN],MARGINS["Contract"],"2026-12-14")
            self.assertEqual(margin["kind"],"option_risk_parameter")
            self.assertEqual(lookup_schedule(c,MARGIN,sha[MARGIN],MARGINS["Contract"],"2026-12-15")["status"],"NO_OBSERVATION")
            with self.assertRaises(ValueError):lookup_schedule(c,FEES,sha[FEES],"TX","2026-12-14")
            self.assertEqual(initial,c.total_changes)
            duplicate=canonical([FEE,FEE]).encode()
            index(c,FEES,duplicate,digest(duplicate))
            self.assertEqual(lookup_schedule(c,FEES,digest(duplicate),"TX")["status"],"AMBIGUOUS_OBSERVATION")
            original=c.execute("SELECT id FROM documents WHERE raw_sha256=?",(sha[FEES],)).fetchone()[0]
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator='0'",(original,))
            self.assertEqual(lookup_schedule(c,FEES,sha[FEES],"TX")["status"],"SNAPSHOT_UNAVAILABLE")


    def test_exact_source_identity_is_required_even_when_rows_and_hash_match(self):
        from core.pipeline import index
        from core.taifex_public_costs import lookup_schedule
        with connect(":memory:") as c:
            raw=canonical([FEE]).encode()
            sha=digest(raw)
            url=URLS[FEES]
            source(c,FEES,url,FEES)
            receipt=index(c,FEES,raw,sha)
            doc=c.execute("SELECT id FROM documents WHERE source_id=?",(FEES,)).fetchone()[0]
            self.assertEqual(receipt["document_id"],doc)
            def report(change=None):
                data=receipt if change is None else {**receipt,**change}
                return evaluate(c,"test",{FEES:data},record,latest)["sources"][FEES]
            def read():
                return lookup_schedule(c,FEES,sha,"TX")["status"]
            self.assertEqual(report()["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(report({"document_id":"wrong"})["reason"],"snapshot_receipt_mismatch")
            for meta in ({"source_url":url,"rows":True},{"source_url":url,"rows":2},
                         {"source_url":"https://wrong.example","rows":1}):
                c.execute("UPDATE documents SET metadata=? WHERE id=?",(canonical(meta),doc))
                self.assertEqual(report()["reason"],"snapshot_official_source_mismatch")
                self.assertEqual(read(),"SNAPSHOT_UNAVAILABLE")
            c.execute("UPDATE documents SET metadata=? WHERE id=?",(canonical({"source_url":url,"rows":1}),doc))
            c.execute("UPDATE sources SET url='https://wrong.example' WHERE id=?",(FEES,))
            self.assertEqual(report()["reason"],"snapshot_official_source_mismatch")
            self.assertEqual(read(),"SNAPSHOT_UNAVAILABLE")
            source(c,FEES,url,FEES,status="FAILED")
            self.assertEqual(report()["reason"],"snapshot_official_source_mismatch")
            self.assertEqual(read(),"VERIFIED_ARCHIVED_SCHEDULE_ROW")

    def test_margin_date_cannot_be_later_than_taipei_capture(self):
        import json
        from core.pipeline import index
        from core.taifex_public_costs import lookup_schedule
        m={**MARGINS,"Date":"20261215"}
        raw=json.dumps([m]).encode()
        sha=digest(raw)
        with connect(":memory:") as c:
            source(c,MARGIN,URLS[MARGIN],MARGIN)
            receipt=index(c,MARGIN,raw,sha)
            doc=receipt["document_id"]
            def test_capture(stamp):
                c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(stamp,doc))
                checked=evaluate(c,"capture",{MARGIN:receipt},record,latest)["sources"][MARGIN]
                looked=lookup_schedule(c,MARGIN,sha,m["Contract"],"2026-12-15")
                return checked,looked
            early,lookup=test_capture("2026-12-14T15:59:59+00:00")
            self.assertEqual((early["status"],early["post_capture_rows"],early["normalized_rows"],lookup["status"]),
                             ("FAILED",1,[],"NO_OBSERVATION"))
            good,lookup=test_capture("2026-12-14T16:00:00+00:00")
            self.assertEqual((good["status"],good["capture_date_taipei"],lookup["status"]),
                             ("DIAGNOSTIC_Z3","2026-12-15","VERIFIED_ARCHIVED_SCHEDULE_ROW"))
            invalid,lookup=test_capture("2026-12-15T00:00:00")
            self.assertEqual((invalid["reason"],lookup["status"]),("unverified_capture_date","SNAPSHOT_UNAVAILABLE"))
