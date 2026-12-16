import random
import unittest
from dataclasses import replace

import z3

from core.planner import Action, Limit, qualification
from core.reachability_audit import qualification_audit
from core.reward_ir import compile_delta, extract, lean_example, replay, solve


TEXT = "每自然月合格消費累計滿1000元，按當月合格消費總額回饋5%，無條件捨去至分，每月最高200元，不含儲值。"


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.action = Action("a", "test", ("ref",), {"a": 1}, {"b": 1},
                             1, 1, Limit("one", 1, 1), requires=("adult",),
                             prohibits=("blocked",))

    def test_unknown_and_overlapping_causes(self):
        audit = qualification_audit([self.action, replace(self.action, id="b")])
        self.assertEqual(audit["counts"], {"UNKNOWN": 2})
        self.assertEqual(len(audit["reasons"]), 6)
        self.assertTrue(all(r["actions"] == 2 for r in audit["reasons"]))
        self.assertEqual(qualification(self.action, {"blocked": "TRUE"}), "FALSE")

    def test_review_and_policy(self):
        action = replace(self.action, reviewed=True, costs_known=True,
                         validity_known=True, exceptions_resolved=True)
        facts = {"adult": "TRUE", "blocked": "FALSE"}
        self.assertEqual(qualification(action, facts), "TRUE")
        policy = {"id": "deny", "applies_to": ["a"], "effect": "deny",
                  "when": {"op": "const", "value": True}, "evidence": ["ref"]}
        audit = qualification_audit([action], [policy], facts)
        self.assertEqual(audit["actions"][0]["blockers"],
                         [{"kind": "policy", "key": "deny", "status": "FALSE"}])
        self.assertEqual(audit["counts"], {"FALSE": 1})


class RewardTests(unittest.TestCase):
    def test_boundaries(self):
        for prior, amount, topup, credit in [
                (0, 99999, False, 0), (99999, 1, False, 5000),
                (100000, 19, False, 0), (399999, 1000, False, 1),
                (400000, 999, False, 0), (0, 100000, True, 0)]:
            result = solve(TEXT, prior, amount, topup)
            self.assertEqual(result["credit"], credit)
            self.assertEqual(result["resource"], "unsettled_reward_cent")

    def test_reject_unsupported_or_unbound(self):
        for text in (TEXT + "新戶限定。", TEXT.replace("無條件捨去至分，", ""), ""):
            with self.assertRaises(ValueError):
                extract(text)
        for args in [(-1, 0, False), (0, 1.5, True), (0, 1, None)]:
            with self.assertRaises(ValueError):
                solve(TEXT, *args)
        result = solve(TEXT, 0, 100000, False)
        with self.assertRaises(ValueError):
            lean_example(TEXT.replace("5%", "6%"), result)
        with self.assertRaises(ValueError):
            lean_example(TEXT, dict(result, credit="0 := by sorry"))

    def test_differential(self):
        rng = random.Random(20261216)
        x, y = z3.Ints("prior amount")
        b = z3.Bool("excluded")
        for rate in (1, 5, 17, 33, 100):
            rule = extract(TEXT.replace("5%", f"{rate}%"))
            domain, expr = compile_delta(rule, x, y, b)
            s = z3.Solver()
            s.add(domain, z3.Or(expr < 0, expr > rule.cap_cent))
            self.assertEqual(s.check(), z3.unsat)
            for _ in range(2000):
                prior = rng.randrange(0, 500000)
                amount = rng.randrange(0, 400000)
                excluded = rng.randrange(5) == 0
                actual = z3.simplify(z3.substitute(
                    expr, (x, z3.IntVal(prior)), (y, z3.IntVal(amount)),
                    (b, z3.BoolVal(excluded))))
                self.assertEqual(actual.as_long(), replay(rule, prior, amount, excluded))
