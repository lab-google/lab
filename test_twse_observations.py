import json
import tempfile
import unittest
from datetime import date
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from core.cross_source import stock_tax
from core.db import connect,digest,source,document,section,evidence,canonical
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.twse_observations import company,evaluate,quote
from core.usability import latest,record

ROW={"Date":"1151214","Code":"1101","OpeningPrice":"10","HighestPrice":"11","LowestPrice":"9",
     "ClosingPrice":"10.50","TradeVolume":"1,000","Transaction":"20"}
COMPANY={"公司代號":"1101","出表日期":"1151214","上市日期":"19620209"}

class TWSEObservationTests(unittest.TestCase):
    def test_observation_retains_exact_trade_date_and_rejects_untraded_or_bad_range(self):
        r=quote(ROW);self.assertEqual((r["trading_date"],r["close"],r["volume"]),(date(2026,12,14),Fraction(21,2),1000))
        self.assertEqual(company(COMPANY)["listed_date"],date(1962,2,9))
        for edits in [{"TradeVolume":"0"},{"Transaction":"0"},{"TradeVolume":"1,00"},{"LowestPrice":"12"},{"Date":""}]:
            with self.assertRaises(ValueError):quote({**ROW,**edits})
    def test_latest_dated_group_only_and_conflicting_duplicate_not_used(self):
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"stock.sqlite")
            rows=[ROW,{**ROW,"Code":"1102"},{**ROW,"Code":"1102","ClosingPrice":"10.25"},
                  {**ROW,"Date":"1151213"},{**ROW,"Date":"1151216"}]
            got=self.put(c,"stock",rows)
            result=evaluate(c,"s",got,record,latest,as_of=date(2026,12,15))
            self.assertEqual((result["valid_rows"],result["other_date_rows_excluded"],result["freshness"]),(1,1,"HISTORICAL"))
            self.assertEqual(result["rejections"],{"conflicting_identity":1,"future_dated":1})
            self.assertEqual(reload_solver_models(c,"s")["reloaded"],2)
    def test_incomplete_duplicate_market_row_quarantines_only_its_day_and_code(self):
        from core.twse_observations import evaluate_turnover
        row=dict(ROW,TradeValue="10,001")
        invalid=dict(row,ClosingPrice="--")
        as_of=date(2026,12,15)
        for i,dupes in enumerate(([row,invalid],[invalid,row])):
            with self.subTest(order=i), connect(":memory:") as c:
                receipt=self.put(c,"stock",[*dupes,dict(row,Code="1102"),dict(invalid,Date="1151216")])
                o=evaluate(c,"scope",receipt,record,latest,as_of=as_of)
                t=evaluate_turnover(c,"ratios",receipt,record,latest,as_of=as_of)
                self.assertEqual([x["code"] for x in o["price_movement"]],["1102"])
                self.assertEqual((o["valid_rows"],t["rows"]),(1,1))
                self.assertEqual(t["rejections"],{"invalid_or_missing":1,"future_dated":1,"quarantined_incomplete_identity":1})
                self.assertEqual(reload_solver_models(c,"ratios")["reloaded"],2)

    def test_tax_reference_requires_actual_same_date_company_identity(self):
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"stock.sqlite")
            st=self.put(c,"stock",[ROW])
            cp=self.put(c,"stock_company",[{**COMPANY,"出表日期":"1151215"}])
            source(c,"test-tax","https://example.invalid/tax","fixture")
            tx,_=document(c,"test-tax","snapshot","hypothetical","synthetic");sec=section(c,tx,"test","sample")
            ev=evidence(c,tx,"test","sample",sec)
            report={"stock":st,"stock_company":cp}
            with patch("core.cross_source.tax_rule",return_value={"rate":Fraction(3,1000),"evidence":ev}),patch("core.twse_observations.current_day",return_value=date(2026,12,15)):
                self.assertEqual(stock_tax(c,"old",report,record,latest)["status"],"FAILED")
                report["stock_company"]=self.put(c,"stock_company",[COMPANY])
                out=stock_tax(c,"now",report,record,latest)
                self.assertEqual((out["status"],out["trading_date"],out["exact_company_market_joins"]),("DIAGNOSTIC_Z3","2026-12-14",1))
                self.assertEqual(reload_solver_models(c,"now")["status"],"PASS")
    def test_historical_tax_join_bounds_each_source_without_substituting_older_day(self):
        with connect(":memory:") as c:
            st=self.put(c,"stock",[ROW,dict(ROW,Date="1151215")])
            co=self.put(c,"stock_company",[COMPANY,dict(COMPANY,出表日期="1151215")])
            source(c,"test-tax","https://example.invalid/tax","fixture")
            tx,_=document(c,"test-tax","snapshot","example","fixture")
            ev=evidence(c,tx,"test","sample",section(c,tx,"test","sample"))
            report={"stock":st,"stock_company":co}
            def capture(receipt,timestamp):
                c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(timestamp,receipt["document_id"]))
            with patch("core.cross_source.tax_rule",return_value={"rate":Fraction(3,1000),"evidence":ev}),patch("core.twse_observations.current_day",return_value=date(2026,12,17)):
                # 16:00 UTC is already the following calendar day in Taiwan.
                late="2026-12-14T16:00:00+00:00";early="2026-12-14T15:59:59+00:00"
                capture(st,late);capture(co,early)
                out=stock_tax(c,"early-company",report,record,latest)
                self.assertEqual((out["status"],out["trading_date"]),("FAILED","2026-12-15"))
                self.assertFalse(out.get("checks"))
                capture(st,early);capture(co,late)
                out=stock_tax(c,"early-market",report,record,latest)
                self.assertEqual((out["status"],out["trading_date"],out["exact_company_market_joins"]),("DIAGNOSTIC_Z3","2026-12-14",1))
                self.assertEqual(reload_solver_models(c,"early-market")["status"],"PASS")
                capture(st,late)
                for k in report:
                    with self.subTest(source=k):
                        capture(report[k],"2026-12-14T16:00:00")
                        self.assertEqual(stock_tax(c,"naive-"+k,report,record,latest)["status"],"FAILED")
                        capture(report[k],late)
                        c.execute("UPDATE documents SET metadata=json_set(metadata,'$.source_url',?) WHERE id=?",(URLS["stock_company" if k=="stock" else "stock"],report[k]["document_id"]))
                        self.assertEqual(stock_tax(c,"swapped-"+k,report,record,latest)["status"],"FAILED")
                        c.execute("UPDATE documents SET metadata=json_set(metadata,'$.source_url',?) WHERE id=?",(URLS[k],report[k]["document_id"]))

    def put(self,c,key,rows):
        source(c,key,URLS[key],"market");body=canonical(rows).encode()
        return index(c,key,body,digest(body))

    def test_turnover_ratio_outside_ohlc_remains_an_observation_not_a_repaired_price(self):
        from core.twse_observations import evaluate_turnover
        data=[dict(ROW,TradeValue="10,001"),
              dict(ROW,Code="1102",TradeValue="8,999"),
              dict(ROW,Code="1103",TradeValue="11,001"),
              dict(ROW,Code="1104",TradeValue="11,000"),
              dict(ROW,Code="1104",TradeValue="10,000"),
              dict(ROW,Code="1105",TradeValue="--"),
              dict(ROW,Code="1106",Date="1151216",TradeValue="10,000")]
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"lab.sqlite"
            with connect(p) as c:
                source(c,"stock",URLS["stock"],"stock")
                raw=json.dumps(data).encode();observed=index(c,"stock",raw,digest(raw))
                report=evaluate_turnover(c,"ratio-testing",observed,record,latest,as_of=date(2026,12,15))
                self.assertEqual(report["status"],"DIAGNOSTIC_Z3")
                self.assertEqual(report["rows"],3)
                self.assertEqual(report["range_relation"],{"WITHIN":1,"BELOW":1,"ABOVE":1})
                self.assertEqual(report["rejections"],{"conflicting_identity":1,"invalid_or_missing":1,"future_dated":1})
                self.assertEqual([(x["code"],x["ratio"]) for x in report["out_of_range"]],[("1102","8999/1000"),("1103","11001/1000")])
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in report["checks"]))
                def fail_validation(*args):
                    out=record(*args)
                    return {**out,"matched":False} if args[3].endswith(":wrong_division_or_relation") else out
                blocked=evaluate_turnover(c,"invalid-proof",observed,fail_validation,latest,as_of=date(2026,12,15))
                self.assertEqual((blocked["status"],blocked["range_relation"],blocked["out_of_range"]),
                                 ("FAILED",None,[]))
                self.assertEqual(blocked["rows"],3)
            with connect(p) as c:
                self.assertEqual(reload_solver_models(c,"ratio-testing")["reloaded"],2)

    def test_never_relabel_older_quotes_as_the_latest_usable_day(self):
        from core.twse_observations import evaluate_turnover
        with tempfile.TemporaryDirectory() as d, connect(Path(d)/"stock.sqlite") as c:
            seen=self.put(c,"stock",[dict(ROW,TradeValue="10,001"),
                dict(ROW,Date="1151215",TradeVolume="0")])
            as_of=date(2026,12,15)
            for fn in (evaluate,evaluate_turnover):
                out=fn(c,"old-fallback",seen,record,latest,as_of=as_of)
                self.assertNotEqual(out["status"],"DIAGNOSTIC_Z3")
                self.assertEqual(out["latest_observed_trade_date"],"2026-12-15")
                self.assertFalse(out.get("checks"))

class TWSERunReceiptTest(unittest.TestCase):
    def test_historical_receipt_never_picks_later_snapshot_or_partial_rows(self):
        from core.twse_observations import source_document
        from core.db import source, connect, digest
        from core.pipeline import index, URLS
        import json
        c=connect(":memory:")
        source(c,"stock",URLS["stock"],"stock")
        receipts=[]
        for n in (1,2):
            raw=json.dumps([{"test":n},{"test":n+1}]).encode()
            receipts.append(index(c,"stock",raw,digest(raw)))
        first,second=[source_document(c,x) for x in receipts]
        self.assertTrue(first and second and first!=second)
        self.assertIsNone(source_document(c,{**receipts[0],"rows":1}))
        self.assertIsNone(source_document(c,{**receipts[0],"raw_sha256":"f"*64}))
        c.execute("DELETE FROM document_sections WHERE document_id=? AND locator='0'",(first,))
        self.assertIsNone(source_document(c,receipts[0]))
        self.assertEqual(source_document(c,receipts[1]),second)

    def test_intraday_movement_is_signed_and_gated_by_proof(self):
        with tempfile.TemporaryDirectory() as d, connect(Path(d)/"stock.sqlite") as c:
            observed=TWSEObservationTests().put(c,"stock",[ROW,dict(ROW,Code="1102",ClosingPrice="9.25"),
                                       dict(ROW,Code="1103",ClosingPrice="10")])
            options=dict(as_of=date(2026,12,15))
            result=evaluate(c,"movement",observed,record,latest,**options)
            rows=result["price_movement"]
            self.assertEqual([(r["code"],r["close_minus_open"],r["high_minus_low"]) for r in rows],
                             [("1101","1/2","2"),("1102","-3/4","2"),("1103","0","2")])
            self.assertTrue(all(r["evidence"] for r in rows))
            def failed_record(*args):
                return {**record(*args),"matched":False}
            failed=evaluate(c,"movement-failed",observed,failed_record,latest,**options)
            self.assertEqual((failed["status"],failed["price_movement"]),("FAILED",[]))

    def test_tampered_price_with_same_locator_and_company_receipt_are_rejected(self):
        from core.twse_observations import source_document
        with tempfile.TemporaryDirectory() as d, connect(Path(d)/"stock.sqlite") as c:
            data=TWSEObservationTests()
            st=data.put(c,"stock",[ROW]);co=data.put(c,"stock_company",[COMPANY])
            self.assertEqual(source_document(c,st),st["document_id"])
            self.assertEqual(source_document(c,co,"stock_company"),co["document_id"])
            self.assertIsNone(source_document(c,{**st,"document_id":co["document_id"]}))
            c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator='0'",
                      (canonical({**ROW,"ClosingPrice":"10.01"}),st["document_id"]))
            self.assertIsNone(source_document(c,st))
            self.assertEqual(evaluate(c,"tampered",st,record,latest)["status"],"FAILED")

    def test_cross_source_uses_original_company_receipt_but_not_older_market_day(self):
        with tempfile.TemporaryDirectory() as d, connect(Path(d)/"stock.sqlite") as c:
            data=TWSEObservationTests()
            st=data.put(c,"stock",[ROW]);co=data.put(c,"stock_company",[COMPANY])
            data.put(c,"stock_company",[dict(COMPANY,出表日期="1151215")])
            source(c,"test-tax","https://example.invalid/tax","fixture")
            doc,_=document(c,"test-tax","snapshot","hypothetical","synthetic")
            sec=section(c,doc,"test","sample")
            ev=evidence(c,doc,"test","sample",sec)
            with patch("core.cross_source.tax_rule",return_value={"rate":Fraction(3,1000),"evidence":ev}),patch("core.twse_observations.current_day",return_value=date(2026,12,15)):
                out=stock_tax(c,"old-receipt",{"stock":st,"stock_company":co},record,latest)
                self.assertEqual(out["exact_company_market_joins"],1)
                stale=data.put(c,"stock",[ROW,dict(ROW,Date="1151215",TradeVolume="0")])
                out=stock_tax(c,"no-fallback",{"stock":stale,"stock_company":co},record,latest)
                self.assertEqual((out["status"],out["trading_date"]),("FAILED","2026-12-15"))

    def test_exact_turnover_query_rejects_nearby_date_corruption_and_conflicting_rows(self):
        from core.query import readonly
        from core.twse_observations import lookup_turnover
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"historical.sqlite"
            first={**ROW,"TradeValue":"12,000"}
            second={**first,"Code":"1102","TradeValue":"10,500"}
            with connect(p) as c:
                source(c,"stock",URLS["stock"],"market")
                raw=canonical([first,second,{**second,"TradeValue":"10,501"},
                               {**first,"Code":"1103","TradeValue":""}]).encode()
                archived=index(c,"stock",raw,digest(raw))
                # Deliberately archive a newer date before reading the previous version.
                current=canonical([{**first,"Date":"1151215"}]).encode()
                index(c,"stock",current,digest(current))
            sha=archived["raw_sha256"]
            with readonly(p) as c:
                value=lookup_turnover(c,sha,"2026-12-14","1101")
                self.assertEqual((value["status"],value["reported_amount_per_share"],value["ratio_relative_to_reported_range"]),
                                 ("OBSERVED","12","ABOVE"))
                self.assertEqual(value["provenance"]["sections"][0]["locator"],"0")
                self.assertEqual(lookup_turnover(c,sha,"2026-12-15","1101")["status"],"NOT_FOUND")
                self.assertEqual(lookup_turnover(c,sha,"2026-12-14","1102")["status"],"CONFLICTING_OBSERVATIONS")
                self.assertEqual(lookup_turnover(c,sha,"2026-12-14","1103")["status"],"UNVERIFIABLE_OBSERVATION")
                self.assertEqual(c.total_changes,0)
            with connect(p) as c:
                doc=archived["document_id"]
                c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator='0'",
                          (canonical({**first,"TradeValue":"13,000"}),doc))
                self.assertEqual(lookup_turnover(c,sha,"2026-12-14","1101")["status"],"SOURCE_UNAVAILABLE")

    def test_undated_duplicate_instrument_suppresses_bulk_result_only_for_that_code(self):
        from core.twse_observations import evaluate_turnover,lookup_turnover
        row=dict(ROW,TradeValue="10,001")
        with connect(":memory:") as c:
            receipt=TWSEObservationTests().put(c,"stock",[row,dict(row,Date=""),dict(row,Code="1102")])
            o=evaluate(c,"prices",receipt,record,latest,as_of=date(2026,12,15))
            t=evaluate_turnover(c,"turnover",receipt,record,latest,as_of=date(2026,12,15))
            self.assertEqual([x["code"] for x in o["price_movement"]],["1102"])
            self.assertEqual(t["rows"],1)
            self.assertEqual(t["rejections"]["quarantined_undated_instrument"],1)
            self.assertEqual(lookup_turnover(c,receipt["raw_sha256"],"2026-12-14","1101")["status"],"UNVERIFIABLE_OBSERVATION")

    def test_later_replay_cannot_validate_trade_after_original_capture(self):
        from core.twse_observations import evaluate_turnover,lookup_turnover
        row=dict(ROW,TradeValue="10,001")
        later=dict(row,Date="1151215",Code="1102")
        with connect(":memory:") as c:
            receipt=TWSEObservationTests().put(c,"stock",[row,later])
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",("2026-12-14T15:59:59+00:00",receipt["document_id"]))
            for fn in (evaluate,evaluate_turnover):
                result=fn(c,fn.__name__,receipt,record,latest,as_of=date(2026,12,18))
                self.assertEqual((result["status"],result["trading_date"],result["freshness"],result["effective_cutoff"]),
                                 ("DIAGNOSTIC_Z3","2026-12-14","HISTORICAL","2026-12-14"))
            self.assertEqual(lookup_turnover(c,receipt["raw_sha256"],"2026-12-15","1102")["status"],"NOT_FOUND")
            self.assertEqual(lookup_turnover(c,receipt["raw_sha256"],"2026-12-14","1101")["status"],"OBSERVED")
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",("2026-12-14T16:00:00+00:00",receipt["document_id"]))
            self.assertEqual(lookup_turnover(c,receipt["raw_sha256"],"2026-12-15","1102")["status"],"OBSERVED")
