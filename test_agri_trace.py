from pathlib import Path
import tempfile,unittest,json
from core.agri_trace import KEY,URL,evaluate
from core.db import connect,source,digest
from core.pipeline import index
from core.usability import latest,record
from core.rehydrate import reload_solver_models

def row(crop,**kw):
    return {"交易日期":"2026-12-15","作物代號":crop,"市場代號":"104","溯源代號":"X",
      "交易金額_元":"14.25","交易量_公斤":"2.5",**kw}

class AgriTraceTest(unittest.TestCase):
    def test_closed_conflicting_future_and_zero_are_not_prices(self):
        rows=[row("ok"),row("closed",溯源代號="休市"),row("zero",交易量_公斤="0"),
              row("duplicate"),row("duplicate",交易金額_元="50"),row("future",交易日期="2026-12-17")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"test.sqlite"
            with connect(db) as c:
                source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw))
                p=evaluate(c,"run",{KEY:info},latest,record,as_of="2026-12-16")
                self.assertEqual(p["rows_modeled"],1)
                self.assertEqual(p["excluded"],{"market_closed":1,"invalid_or_zero_amount_weight":1,
                             "non_unique_key":2,"future_observation":1})
                self.assertEqual(p["status"],"DIAGNOSTIC_Z3")
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in p["checks"]))
            with connect(db) as c:
                self.assertEqual(reload_solver_models(c,"run")["reloaded"],2)
