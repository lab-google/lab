from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.db import canonical, connect, digest, document, section, source
from core.pipeline import URLS
from core.rehydrate import reload_solver_models
from core.taifex_observations import archive_payload,parse
from core.usability import futures


def observed_row(key, **change):
    data={"Date":"20261214","Contract":"TX","ContractMonth(Week)":"202612/202701",
          "TradingSession":"一般","Volume":"1,234","Open":"3","High":"4","Low":"2",
          "Last" if key=="futures_day" else "Close":"3.5"}
    return {**data,**change}


class TaifexObservations(unittest.TestCase):
    def test_source_schema_supports_spreads_no_trade_and_exact_price(self):
        _,_,volume,prices=parse(observed_row("futures_day"),"futures_day")
        self.assertEqual(volume,1234)
        self.assertEqual(prices,(3,Fraction(7,2),4,2))
        _,session,volume,prices=parse(observed_row("options_day",TradingSession="盤後",Volume="0",Open="-",Close="-"),"options_day")
        self.assertEqual((session,volume,prices[0],prices[1]),("盤後",0,None,None))
        for patch in ({"Volume":"12.5"},{"Volume":"-1"},{"Date":"20260230"}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                parse(observed_row("futures_day",**patch),"futures_day")

    def evaluate_rows(self, bad=False):
        with TemporaryDirectory() as tmp:
            c=connect(Path(tmp)/"lab.sqlite")
            report={}
            for key in ("futures_day","options_day"):
                source(c,key,"https://openapi.taifex.com.tw/",key)
                rows=[observed_row(key,High="3" if bad and key=="options_day" else "4"),
                      observed_row(key,Volume="0",Open="-",TradingSession="盤後")]
                doc,_=document(c,key,"snapshot",archive_payload(key,digest(rows),rows),digest(rows))
                for i,row in enumerate(rows):
                    section(c,doc,str(i),canonical(row))
                report[key]={"status":"OBSERVED","rows":len(rows),"raw_sha256":digest(rows),"document_id":doc}
            outcome=futures(c,"fixture",report)
            reloaded=reload_solver_models(c,"fixture")
            c.close()
            return outcome,reloaded

    def test_two_feeds_contribute_checks_and_an_extreme_is_not_accepted(self):
        outcome,reloaded=self.evaluate_rows()
        self.assertEqual(outcome["status"],"DIAGNOSTIC_Z3")
        self.assertEqual(outcome["sources"]["futures_day"]["checks"],2)
        self.assertEqual(outcome["sources"]["options_day"]["checks"],2)
        self.assertEqual(outcome["sources"]["options_day"]["incomplete_price_rows"],1)
        self.assertEqual(reloaded["reloaded"],4)
        bad,_=self.evaluate_rows(bad=True)
        self.assertEqual(bad["status"],"FAILED")
        self.assertEqual(bad["sources"]["options_day"]["out_of_range_rows"],1)

    def test_options_pair_only_same_session_series_strike_and_valid_traded_close(self):
        from core.taifex_observations import evaluate_option_pairs
        from core.usability import latest,record
        base={"Contract":"TXO","StrikePrice":"20,000","CallPut":"買權",
              "ContractMonth(Week)":"202612W4","TradingHalt":""}
        row=lambda **c:observed_row("options_day",**{**base,**c})
        data=[row(),row(CallPut="賣權",StrikePrice="20000.0",Close="3",Volume="1,000"),
              row(StrikePrice="21000"),row(StrikePrice="21000",CallPut="賣權",TradingSession="盤後"),
              row(StrikePrice="22000"),row(StrikePrice="22000",CallPut="賣權",**{"ContractMonth(Week)":"202612"}),
              row(StrikePrice="23000"),row(StrikePrice="23000",CallPut="賣權",TradingHalt="暫停"),
              row(StrikePrice="24000"),row(StrikePrice="24000",CallPut="賣權",Volume="0"),
              row(StrikePrice="25000"),row(StrikePrice="25000",Close="3"),row(StrikePrice="25000",CallPut="賣權")]
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"option.sqlite"
            with connect(p) as c:
                source(c,"options_day","https://openapi.taifex.com.tw/","derivatives")
                doc,_=document(c,"options_day","snapshot",archive_payload("options_day",digest(data),data),digest(data))
                for i,x in enumerate(data):section(c,doc,str(i),canonical(x))
                actual=evaluate_option_pairs(c,"options",{"options_day":{"status":"OBSERVED","rows":len(data),"raw_sha256":digest(data),"document_id":doc}},record,latest)
                self.assertEqual((actual["status"],actual["pairs"],actual["sessions"]),("DIAGNOSTIC_Z3",1,{"一般":1}))
                self.assertEqual(actual["paired_reported_volumes"],{"一般":{"call":1234,"put":1000,"call_minus_put":234}})
                def bad_total(*args):
                    out=record(*args)
                    return {**out,"matched":False} if args[3].endswith(":wrong_total") else out
                blocked=evaluate_option_pairs(c,"bad-total",{"options_day":{"status":"OBSERVED","rows":len(data),"raw_sha256":digest(data),"document_id":doc}},bad_total,latest)
                self.assertEqual((blocked["status"],blocked["paired_reported_volumes"],blocked["pairs"]),("FAILED",{},1))
                self.assertEqual(actual["counts"]["conflicting_keys"],1)
                self.assertTrue(all(x["matched"] and not x["executable_profit"] and len(x["evidence"])==2 for x in actual["checks"]))
            with connect(p) as reopened:
                self.assertEqual(reload_solver_models(reopened,"options")["reloaded"],3)

    def test_future_dated_rows_are_kept_but_not_eligible_for_models(self):
        from datetime import date
        from core.taifex_observations import evaluate,evaluate_option_pairs
        from core.usability import latest,record
        with TemporaryDirectory() as tmp,connect(Path(tmp)/"future.sqlite") as c:
            key="options_day"
            source(c,key,"https://openapi.taifex.com.tw/",key)
            rows=[observed_row(key,Date=day,Contract="TXO",StrikePrice="20000",
                               CallPut=right,TradingHalt="",**{"ContractMonth(Week)":"202612"})
                  for day in ("20261214","20261215") for right in ("買權","賣權")]
            doc,_=document(c,key,"snapshot",archive_payload(key,digest(rows),rows),digest(rows))
            for i,row in enumerate(rows):section(c,doc,str(i),canonical(row))
            report={key:{"status":"OBSERVED","rows":len(rows),"raw_sha256":digest(rows),"document_id":doc}}
            at=date(2026,12,14)
            prices=evaluate(c,"prices",report,record,latest,as_of=at)
            pairs=evaluate_option_pairs(c,"pairs",report,record,latest,as_of=at)
            self.assertEqual(prices["sources"][key]["future_dated_rows"],2)
            self.assertEqual(prices["sources"][key]["trading_dates"],["2026-12-14"])
            self.assertEqual((pairs["pairs"],pairs["counts"]["future_dated_rows"]),(1,2))
            self.assertEqual(pairs["dates"],["2026-12-14"])
            self.assertEqual(c.execute("SELECT count(*) FROM document_sections").fetchone()[0],4)
            earlier=evaluate_option_pairs(c,"early",report,record,latest,as_of=date(2026,12,13))
            self.assertEqual((earlier["status"],earlier["pairs"],earlier["checks"]),("INVENTORY_ONLY",0,[]))
            self.assertEqual(reload_solver_models(c,"pairs")["reloaded"],3)

    def test_stale_or_partial_receipt_never_creates_taifex_models(self):
        from core.taifex_observations import evaluate, evaluate_option_pairs
        from core.usability import latest, record
        with TemporaryDirectory() as root, connect(Path(root)/"receipts.sqlite") as c:
            key="options_day"
            source(c,key,URLS[key],key)
            rows=[observed_row(key,Contract="TXO",StrikePrice="20000",CallPut=side,TradingHalt="",**{"ContractMonth(Week)":"202612"})
                  for side in ("買權","賣權")]
            doc,_=document(c,key,"snapshot",archive_payload(key,digest(rows),rows),digest(rows))
            for i,row in enumerate(rows):
                section(c,doc,str(i),canonical(row))
            receipt={"status":"OBSERVED","rows":len(rows),"raw_sha256":digest(rows),"document_id":doc}
            self.assertEqual(evaluate_option_pairs(c,"valid",{key:receipt},record,latest)["pairs"],1)
            stale={key:{**receipt,"raw_sha256":"0"*64}}
            result=evaluate_option_pairs(c,"stale",stale,record,latest)
            self.assertEqual((result["status"],result["reason"],result["checks"]),
                             ("SOURCE_UNAVAILABLE","snapshot_receipt_mismatch",[]))
            self.assertEqual(evaluate(c,"stale",stale,record,latest)["checks"],[])
            c.execute("UPDATE document_sections SET locator='4' WHERE document_id=? AND locator='1'",(doc,))
            partial=evaluate_option_pairs(c,"partial",{key:receipt},record,latest)
            self.assertEqual((partial["reason"],partial["checks"]),("incomplete_snapshot_sections",[]))

    def test_equally_shaped_rows_and_old_receipts_cannot_become_evidence(self):
        import json
        from datetime import date
        from core.pipeline import index
        from core.taifex_observations import evaluate_option_pairs,observation_snapshot
        from core.usability import latest,record
        key="options_day"
        rows=[observed_row(key,Contract="TXO",StrikePrice="20000",CallPut=side,TradingHalt="",
                           **{"ContractMonth(Week)":"202612"}) for side in ("買權","賣權")]
        raw=json.dumps(rows).encode()
        with TemporaryDirectory() as root, connect(Path(root)/"integrity.sqlite") as c:
            source(c,key,URLS[key],key)
            with self.assertRaisesRegex(ValueError,"raw or record identity"):
                index(c,key,raw,"0"*64)
            receipt=index(c,key,raw,digest(raw))
            original=evaluate_option_pairs(c,"original",{key:receipt},record,latest,as_of=date(2026,12,14))
            self.assertEqual(original["pairs"],1)
            doc=receipt["document_id"]
            c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator='0'",
                      (canonical(dict(rows[0],Close="3.75")),doc))
            out=evaluate_option_pairs(c,"changed",{key:receipt},record,latest,as_of=date(2026,12,14))
            self.assertEqual((out["reason"],out["checks"]),("snapshot_content_mismatch",[]))
            new_raw=json.dumps([dict(rows[0],Close="3.75"),rows[1]]).encode()
            updated=index(c,key,new_raw,digest(new_raw))
            self.assertNotEqual(updated["document_id"],doc)
            self.assertEqual(observation_snapshot(c,key,receipt,latest)[-1],"snapshot_receipt_mismatch")
            self.assertEqual(observation_snapshot(c,key,updated,latest)[-1],None)

    def test_partial_ohlc_checks_every_published_bound(self):
        from core.pipeline import index
        from core.usability import latest, record
        from core.taifex_observations import evaluate
        from datetime import date
        import json
        for case in ({"Open":"-","Close":"5","High":"4"},
                     {"Open":"-","Close":"-","High":"2","Low":"3"},
                     {"Open":"1","Close":"-","Low":"2","High":"-"}):
            with self.subTest(case=case),connect(":memory:") as c:
                key="options_day"
                source(c,key,URLS[key],key)
                raw=json.dumps([observed_row(key,**case)],ensure_ascii=False).encode()
                r=evaluate(c,"partial",{key:index(c,key,raw,digest(raw))},record,latest,as_of=date(2026,12,14))
                self.assertEqual(r["status"],"FAILED")
                self.assertEqual(r["sources"][key]["out_of_range_rows"],1)
                self.assertFalse(r["checks"][0]["matched"])

    def test_session_totals_do_not_include_spreads_or_invent_missing_session(self):
        import json
        from core.pipeline import index
        from core.taifex_observations import archived_session_volume
        key="futures_day"
        def take(month,volume,session="一般"):
            return observed_row(key,**{"ContractMonth(Week)":month,"Volume":volume,"TradingSession":session})
        with connect(":memory:") as c:
            source(c,key,URLS[key],key)
            def put(rows):
                raw=json.dumps(rows,ensure_ascii=False).encode()
                return index(c,key,raw,digest(raw))["raw_sha256"]
            first=put([take("202612","5"),take("202701","0"),take("202612/202701","19")])
            dup=put([take("202612","1"),take("202612","2")])
            observed=archived_session_volume(c,first,"2026-12-14","TX")
            self.assertEqual(observed["sessions"]["一般"]["volume"],5)
            self.assertEqual(observed["sessions"]["盤後"],{"status":"NOT_LISTED"})
            self.assertEqual(observed["spread_rows_excluded"],{"一般":1})
            self.assertEqual(archived_session_volume(c,dup,"2026-12-14","TX")["status"],"AMBIGUOUS_CONTRACT_MONTH")

    def test_archived_option_chain_never_fills_untraded_or_ambiguous_strikes(self):
        import json
        from core.pipeline import index
        from core.taifex_option_chain import lookup
        key="options_day"
        def row(strike,right="買權",**extra):
            return observed_row(key,**{"Contract":"TXO","ContractMonth(Week)":"202612W4",
                       "StrikePrice":strike,"CallPut":right,"TradingHalt":"",**extra})
        rows=[row("20000"),row("20,000.0","賣權",Volume="20",Close="3"),row("21000"),
              row("21000","賣權",TradingSession="盤後"),
              row("22000"),row("22000","賣權",Volume="0",Close="-"),
              row("23000"),row("23000",Volume="bad"),row("23000","賣權"),
              row("24000"),row("24000",Close="3"),row("24000","賣權")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with connect(":memory:") as db:
            source(db,key,URLS[key],key)
            receipt=index(db,key,raw,digest(raw))
            def ask(day="2026-12-14",session="一般",expiry="202612W4"):
                return lookup(db,receipt["raw_sha256"],day,"TXO",expiry,session)
            last=db.total_changes
            got=ask()
            self.assertEqual(got["status"],"VERIFIED_ARCHIVED_OPTION_CHAIN")
            self.assertEqual(got["raw_strike_count"],5)
            self.assertEqual(got["excluded"],{"ONE_OR_UNTRADED_SIDE":2,"INVALID_STRIKE_ROWS":1,"CONFLICTING_STRIKE_ROWS":1})
            self.assertEqual(got["total_reported_paired_volume"],{"call":1234,"put":20})
            [pair]=got["pairs"]
            self.assertEqual((pair["strike"],pair["call"]["rows"][0]["position"],pair["put"]["rows"][0]["position"]),("20000",0,1))
            self.assertEqual(ask(expiry="202612")["status"],"NO_OBSERVATION")
            self.assertEqual(ask(session="盤後")["pairs"],[])
            self.assertEqual(db.total_changes,last)
            db.execute("UPDATE documents SET fetched_at='2026-12-13T15:59:59+00:00' WHERE id=?",(receipt["document_id"],))
            self.assertEqual(ask()["status"],"NO_OBSERVATION")
            db.execute("UPDATE documents SET fetched_at='2026-12-13T16:00:00+00:00' WHERE id=?",(receipt["document_id"],))
            self.assertEqual(ask()["status"],"VERIFIED_ARCHIVED_OPTION_CHAIN")
            db.execute("UPDATE document_sections SET text='{}' WHERE document_id=?",(receipt["document_id"],))
            self.assertEqual(ask()["status"],"SNAPSHOT_UNAVAILABLE")
