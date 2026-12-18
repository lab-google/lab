import unittest
from datetime import date

from core.action_store import init
from core.cbc_term_changes import compare_with_archive
from core.daily_report import cbc_digest
from core.db import connect,digest,source
from core.official_finance import URL
from core.pipeline import index
from core.usability import record
from test_cbc_term_deposits import make,row


class DailyCBCReport(unittest.TestCase):
    def test_only_this_runs_bound_proofs_publish_comparison(self):
        key="bank_deposit_cbc"
        with connect(":memory:") as c:
            init(c)
            source(c,key,URL,"test")
            older=make([row(rate="01200")])
            newer=make([row(quoted="1151216",rate="01300")])
            index(c,key,older,digest(older))
            receipt=index(c,key,newer,digest(newer))
            comp=compare_with_archive(c,"run-cbc",{key:receipt},record,as_of=date(2026,12,16))
            report={"z3_input_audit":{"bank_deposit":{"cbc_term_changes":comp}}}
            good=cbc_digest(c,"run-cbc",report)
            self.assertEqual((good["status"],good["proof_count"],good["paired_rows"]),("DIAGNOSTIC_Z3",3,1))
            self.assertEqual(good["changed_rows"][0]["newer_locator"],"csv:lines:2-2:fixed")
            stale=cbc_digest(c,"different-run",report)
            self.assertEqual(stale,{"status":"UNAVAILABLE","reason":"comparison_proofs_not_bound_to_run"})
            c.execute("DELETE FROM solver_results WHERE run_id=? AND json_extract(details,'$.name') LIKE '%:direction_totals'",("run-cbc",))
            self.assertEqual(cbc_digest(c,"run-cbc",report),
                             {"status":"UNAVAILABLE","reason":"comparison_proofs_not_bound_to_run"})
