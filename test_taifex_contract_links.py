from datetime import date
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.db import connect,source
from core.pipeline import URLS,index
from core.usability import futures
from core.rehydrate import reload_solver_models
from core.taifex_contract_links import rows_from

HTML="""<p>一、股價指數期貨類：</p><table>
<tr><th>中文簡稱</th><th>英文代碼</th></tr>
<tr><td>臺股期貨</td><td>TX</td></tr>
<tr><td rowspan="2">小型臺指期貨</td><td>月到期</td><td>MTX</td></tr>
<tr><td>第一週到期</td><td>MX1</td></tr>
</table>""".encode()


class TaifexContractLinks(unittest.TestCase):
    def test_compound_or_inherited_code_and_conflicting_alias_are_not_guessed(self):
        self.assertEqual([(x["name"],x["code"]) for x in rows_from(HTML)],[("臺股期貨","TX")])
        conflict=HTML.replace(b"</table>","<tr><td>臺股期貨</td><td>FX</td></tr></table>".encode())
        with self.assertRaises(ValueError):
            rows_from(conflict)

    def test_only_exact_contract_and_same_reporting_date_link(self):
        import json
        with TemporaryDirectory() as root:
            for day,margin_name,expected in (("20261214","臺股期貨",True),("20261215","臺股期貨",False),("20261214","台股期貨",False)):
                with self.subTest(day=day,margin_name=margin_name):
                    c=connect(Path(root)/(str(day)+margin_name+".sqlite"))
                    day_obs={"Contract":"TX","ContractMonth(Week)":"202612","Date":"20261214","TradingSession":"一般",
                             "Volume":"1","Open":"3","Last":"3","Low":"2","High":"4"}
                    margin={"Contract":margin_name,"Date":day,"ClearingMargin":"10","MaintenanceMargin":"20","InitialMargin":"30"}
                    inputs={"taifex_index_contract_codes":HTML,
                            "futures_day":json.dumps([day_obs]).encode(),
                            "taifex_index_margin":json.dumps([margin]).encode()}
                    report={}
                    for key,raw in inputs.items():
                        source(c,key,URLS[key],key)
                        report[key]=index(c,key,raw,hashlib.sha256(raw).hexdigest())
                    out=futures(c,"links",report)
                    link=out["dated_margin_reference"]
                    if expected:
                        self.assertEqual(link["status"],"DIAGNOSTIC_Z3")
                        self.assertEqual(len(link["linked_contract_dates"][0]["evidence_ids"]),3)
                        self.assertEqual([v["status"] for v in link["checks"]],["UNSAT","SAT","UNSAT"])
                        self.assertEqual(link["linked_contract_dates"][0]["historical_published_tier_differences"],
                                         {"initial_minus_maintenance":"10","maintenance_minus_clearing":"10","initial_minus_clearing":"20"})
                        self.assertEqual(reload_solver_models(c,"links")["reloaded"],5)
                    else:
                        self.assertEqual(link["status"],"NO_MODEL")
                        self.assertEqual(link["checks"],[])
                    c.close()

    def test_dated_quote_rejects_conflicts_halts_and_impossible_expiry(self):
        import json
        from datetime import date
        from core import taifex_contract_links as links
        from core.usability import latest,record
        margin={"Contract":"臺股期貨","Date":"20261214","ClearingMargin":"10","MaintenanceMargin":"20","InitialMargin":"30"}
        valid={"Contract":"TX","ContractMonth(Week)":"202612","Date":"20261214","TradingSession":"一般",
               "Volume":"12","Open":"3","Last":"3","Low":"2","High":"4","TradingHalt":""}
        ignored=[dict(valid,**{"ContractMonth(Week)":"202699","Volume":"99"}),
                 dict(valid,**{"ContractMonth(Week)":"202611","Volume":"99"}),
                 dict(valid,**{"TradingSession":"盤後","TradingHalt":"*","Volume":"99"})]
        equal_volume=[dict(valid,TradingSession="盤後"),dict(valid,**{"ContractMonth(Week)":"202701"})]
        cases=(("valid-with-unusable",[valid,*ignored],0,True),
               ("regular-deterministic",[*reversed(equal_volume),valid],0,True),
               ("identical",[valid,valid],0,True),
               ("conflicting-volume",[valid,dict(valid,Volume="20"),*equal_volume],1,False),
               ("conflicting-halt",[dict(valid,TradingHalt="*"),valid,*equal_volume],1,False))
        with TemporaryDirectory() as root:
            for name,quotes,conflicts,linked in cases:
                with self.subTest(name=name),connect(Path(root)/(name+".sqlite")) as c:
                    report={}
                    for key,raw in {"taifex_index_contract_codes":HTML,
                                    "futures_day":json.dumps(quotes).encode(),
                                    "taifex_index_margin":json.dumps([margin]).encode()}.items():
                        source(c,key,URLS[key],key)
                        report[key]=index(c,key,raw,hashlib.sha256(raw).hexdigest())
                    from core.taifex_public_costs import evaluate as costs
                    out=links.evaluate(c,name,report,costs(c,name,report,record,latest),record,latest,
                                       as_of=date(2026,12,14))
                    self.assertEqual(out["ambiguous_quote_identities"],conflicts)
                    self.assertEqual(bool(out["linked_contract_dates"]),linked)
                    if linked:
                        self.assertEqual(out["linked_contract_dates"][0]["quote_observation"],
                                         {"expiry_month":"202612","session":"一般","published_volume":12})
                    else:
                        self.assertEqual(out["checks"],[])

    def test_map_code_change_with_same_section_count_is_not_an_official_link(self):
        import json
        from core.db import canonical,digest
        from core.taifex_contract_links import KEY
        from core.taifex_observations import observation_snapshot
        from core.usability import latest
        with TemporaryDirectory() as tmp,connect(Path(tmp)/"codes.sqlite") as c:
            source(c,KEY,URLS[KEY],KEY)
            receipt=index(c,KEY,HTML,digest(HTML))
            doc,rows,error=observation_snapshot(c,KEY,receipt,latest,table_rows=True)
            self.assertIsNone(error)
            sec,_,text=rows[0]
            row=json.loads(text)
            c.execute("UPDATE document_sections SET text=? WHERE id=?",
                      (canonical(dict(row,code="OTHER")),sec))
            self.assertEqual(observation_snapshot(c,KEY,receipt,latest,table_rows=True)[-1],"snapshot_content_mismatch")

    def test_margin_model_refuses_normalized_value_without_matching_official_evidence(self):
        import json
        from copy import deepcopy
        from core import taifex_contract_links as links
        from core.db import digest
        from core.taifex_public_costs import evaluate as costs
        from core.usability import latest,record
        margin={"Contract":"臺股期貨","Date":"20261214","ClearingMargin":"10","MaintenanceMargin":"20","InitialMargin":"30"}
        quote={"Contract":"TX","ContractMonth(Week)":"202612","Date":"20261214","TradingSession":"一般",
               "Volume":"12","Open":"3","Last":"3","Low":"2","High":"4"}
        with connect(":memory:") as c:
            report={}
            for key,raw in {"taifex_index_contract_codes":HTML,
                            "futures_day":json.dumps([quote]).encode(),
                            "taifex_index_margin":json.dumps([margin]).encode()}.items():
                source(c,key,URLS[key],key)
                report[key]=index(c,key,raw,digest(raw))
            paid=costs(c,"source",report,record,latest)
            self.assertEqual(links.evaluate(c,"good",report,paid,record,latest,as_of=date(2026,12,14))["status"],
                             "DIAGNOSTIC_Z3")
            bad=deepcopy(paid)
            bad["sources"]["taifex_index_margin"]["normalized_rows"][0]["published"]["InitialMargin"]="300"
            result=links.evaluate(c,"forged",report,bad,record,latest,as_of=date(2026,12,14))
            self.assertEqual(result["checks"],[])
            self.assertEqual(result["source_gaps"]["taifex_index_margin"],"margin_normalization_or_evidence_mismatch")

    def test_margin_links_require_complete_projection_once_per_archived_row(self):
        import json
        from copy import deepcopy
        from core import taifex_contract_links as links
        from core.db import digest
        from core.taifex_public_costs import evaluate as costs
        from core.usability import latest,record
        margin={"Contract":"臺股期貨","Date":"20261214","ClearingMargin":"10","MaintenanceMargin":"20","InitialMargin":"30"}
        quote={"Contract":"TX","ContractMonth(Week)":"202612","Date":"20261214","TradingSession":"一般",
               "Volume":"12","Open":"3","Last":"3","Low":"2","High":"4"}
        with connect(":memory:") as c:
            report={}
            for key,raw in {"taifex_index_contract_codes":HTML,
                            "futures_day":json.dumps([quote]).encode(),
                            "taifex_index_margin":json.dumps([margin,dict(margin,Contract="另一商品")]).encode()}.items():
                source(c,key,URLS[key],key)
                report[key]=index(c,key,raw,digest(raw))
            paid=costs(c,"schedule",report,record,latest)
            for change in (lambda rows: rows[:-1], lambda rows: rows+[rows[0]], lambda rows: []):
                bad=deepcopy(paid)
                schedule=bad["sources"]["taifex_index_margin"]
                schedule["normalized_rows"]=change(schedule["normalized_rows"])
                out=links.evaluate(c,"bad",report,bad,record,latest,as_of=date(2026,12,14))
                self.assertEqual(out["source_gaps"]["taifex_index_margin"],"margin_normalization_or_evidence_mismatch")
                self.assertEqual(out["checks"],[])
                self.assertEqual(out["linked_contract_dates"],[])
            out=links.evaluate(c,"good",report,paid,record,latest,as_of=date(2026,12,14))
            self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(reload_solver_models(c,"good")["reloaded"],3)
