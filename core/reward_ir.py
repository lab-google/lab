"""First restricted Rule IR v2 grammar. No credit is treated as available cash."""
from dataclasses import dataclass
from hashlib import sha256
import re

import z3

# Require the entire clause, including the rounding rule and exclusion.
CLAUSE = re.compile(
    r"每自然月合格消費累計滿(?P<threshold>[1-9][0-9]{0,8})元，"
    r"按當月合格消費總額回饋(?P<percent>[1-9][0-9]?|100)%，"
    r"無條件捨去至分，每月最高(?P<cap>[1-9][0-9]{0,8})元，"
    r"不含儲值。"
)


@dataclass(frozen=True)
class MonthlyReward:
    threshold_cent: int
    percent: int
    cap_cent: int
    source_sha256: str
    spans: tuple
    schema = "monthly_reward_v2"
    resource = "unsettled_reward_cent"


def extract(text):
    match = CLAUSE.fullmatch(text)
    if not match:
        raise ValueError("unsupported or incomplete monthly reward clause")
    return MonthlyReward(
        int(match["threshold"]) * 100, int(match["percent"]), int(match["cap"]) * 100,
        sha256(text.encode("utf-8")).hexdigest(),
        tuple((name, *match.span(name)) for name in match.groupdict()),
    )


def check_inputs(before, amount, topup):
    if any(type(x) is not int or x < 0 for x in (before, amount)) or type(topup) is not bool:
        raise ValueError("expected nonnegative cents and known top-up status")


def replay(rule, before, amount, topup):
    """before = eligible spend in the same calendar month, excluding this event."""
    check_inputs(before, amount, topup)

    def accrued(total):
        if total < rule.threshold_cent:
            return 0
        return min(rule.cap_cent, total * rule.percent // 100)

    return 0 if topup else accrued(before + amount) - accrued(before)


def compile_delta(rule, before, amount, topup):
    """Return the required domain constraint and marginal credit expression."""
    if not (z3.is_int(before) and z3.is_int(amount) and z3.is_bool(topup)):
        raise ValueError("expected Int, Int, Bool")

    from fractions import Fraction
    from core.decision import O, V, parse
    from core.typed_rules import infer, literal, marginal, rounded

    def cents(n):
        return literal(n, "TWD_CENT")

    def accrued(total):
        value = rounded(total, Fraction(rule.percent, 100), "floor")
        return O("if", O("ge", total, cents(rule.threshold_cent)),
                 O("min", value, cents(rule.cap_cent)), cents(0))

    expr = marginal(V("prior"), V("amount"), O("not", V("topup")), accrued)
    infer(expr, {"prior": "TWD_CENT", "amount": "TWD_CENT", "topup": "bool"})
    env = {"prior": before, "amount": amount, "topup": topup}
    return z3.And(before >= 0, amount >= 0), parse(expr, env, True)


def solve(text, before, amount, topup):
    rule = extract(text)
    check_inputs(before, amount, topup)
    x, y = z3.Ints("before amount")
    excluded = z3.Bool("topup")
    domain, delta = compile_delta(rule, x, y, excluded)
    solver = z3.Solver()
    solver.add(domain, x == before, y == amount, excluded == topup)
    if solver.check() != z3.sat:
        raise ValueError("no verified reward model")
    credit = solver.model().eval(delta).as_long()
    if credit != replay(rule, before, amount, topup):
        raise ValueError("replay mismatch")
    return {"schema": rule.schema, "source_sha256": rule.source_sha256,
            "before": before, "amount": amount, "topup": topup,
            "resource": rule.resource, "credit": credit}


def lean_example(text, witness):
    """Rebind to the original clause. Emit only checked numerals and booleans."""
    rule = extract(text)
    before, amount, topup = (witness[k] for k in ("before", "amount", "topup"))
    check_inputs(before, amount, topup)
    credit = witness["credit"]
    if (type(credit) is not int or credit < 0 or witness["schema"] != rule.schema
            or witness["source_sha256"] != rule.source_sha256
            or witness["resource"] != rule.resource):
        raise ValueError("invalid reward witness")
    return (f"example : delta {rule.threshold_cent} {rule.percent} {rule.cap_cent} "
            f"{before} {amount} {str(topup).lower()} = {credit} := by decide")
