from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.db import canonical, connect, digest, document, section, source
from core.rehydrate import reload_solver_models
from core.taifex_observations import parse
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
                doc,_=document(c,key,"snapshot",rows,digest(rows))
                for i,row in enumerate(rows):
                    section(c,doc,str(i),canonical(row))
                report[key]={"status":"OBSERVED"}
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
