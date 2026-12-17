import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from core.action_store import current_actions, init, plan_action_ids
from core.db import connect, digest, source
from core.domain_actions import fx_actions
from core.fx_quote_time import archive_quotes, quote_instant
from core.rehydrate import reload_solver_models

class TemporalSnapshot(unittest.TestCase):
    def test_quote_expiry_is_atomic_across_both_actions_and_scope_is_explicit(self):
        stamp = "2026/12/16 00:43"
        boundary = quote_instant(stamp) + timedelta(minutes=10)
        with TemporaryDirectory() as tmp:
            c = connect(Path(tmp) / "fixture.db")
            self.addCleanup(c.close)
            init(c)
            raw=('<p>更新時間：'+stamp+'</p><table><tr><td>美元(USD)</td><td>現金</td><td>31</td><td>32</td></tr></table>').encode()
            meta={"id":"s04","source_time":stamp,"layout":"separate","sha256":digest(raw),
                  "url":"https://www.firstbank.com.tw/sites/fcb/ForexInquiry"}
            source(c,"bank:s04",meta["url"],"fx")
            doc,rows=archive_quotes(c,"bank:s04",meta,raw)
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(quote_instant(stamp).isoformat(),doc))
            ids=fx_actions(c,rows,at=boundary)
            with patch("core.action_store.datetime") as clock:
                clock.now.side_effect = [boundary, boundary + timedelta(microseconds=1)]
                self.assertEqual(len(current_actions(c, ids)), 2)
                clock.now.assert_called_once()
            r = plan_action_ids(c, "at-boundary", ids, import_review=False, _as_of=boundary)
            self.assertEqual(r["search_scope"]["outcomes"], {
                "CASH_CLOSURE_STRICT":{"NO_MODEL":1},
                "CASH_CLOSURE_CONDITIONAL":{"UNSAT":1},
                "CROSS_DOMAIN_CONDITIONAL":{"NO_MODEL":1}})
            self.assertEqual(r["status"], "PARTIAL_Z3")
            self.assertEqual(reload_solver_models(c, "at-boundary")["reloaded"], 1)
            old = plan_action_ids(c, "expired", ids, import_review=False,
                                  _as_of=boundary + timedelta(microseconds=1))
            self.assertEqual(old["expired_or_inactive_actions"], 2)
            self.assertEqual(old["search_scope"]["outcomes"], {})
            self.assertEqual(old["input_filter"],{"received":2,"eligible":0,
                "rejected":{"FX_QUOTE_UNVERIFIED_OR_STALE":2},"status":"NO_ELIGIBLE_ACTIONS"})
            empty=plan_action_ids(c,"empty",[],import_review=False,_as_of=boundary)
            self.assertEqual(empty["input_filter"],{"received":0,"eligible":0,
                 "rejected":{},"status":"NO_INPUT_ACTIONS"})
