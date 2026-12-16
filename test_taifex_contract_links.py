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
