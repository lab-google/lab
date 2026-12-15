import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from core.action_store import current_actions, init, plan_action_ids
from core.db import connect, document, evidence, section, source
from core.domain_actions import fx_actions
from core.fx_quote_time import MARKER, quote_instant
from core.rehydrate import reload_solver_models

class TemporalSnapshot(unittest.TestCase):
    def test_quote_expiry_is_atomic_across_both_actions_and_scope_is_explicit(self):
        stamp = "2026/12/16 00:43"
        boundary = quote_instant(stamp) + timedelta(minutes=10)
        with TemporaryDirectory() as tmp:
            c = connect(Path(tmp) / "fixture.db")
            self.addCleanup(c.close)
            init(c)
            source(c, "fixture", "https://example.invalid", "fx")
            doc,_ = document(c, "fixture", "USD", "quote", "synthetic",
                             {"source_time": stamp, "time_parser": MARKER})
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?", (quote_instant(stamp).isoformat(), doc))
            loc = section(c, doc, "USD", "quote")
            ids = fx_actions(c, [{"currency":"USD","kind":"cash","bid":"31","ask":"32",
                                  "source_time":stamp,"evidence_id":evidence(c,doc,"USD","quote",loc)}], at=boundary)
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
