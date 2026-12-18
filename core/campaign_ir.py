"""Source-backed incremental bonus for a single confirmed billing period."""
from datetime import date
from fractions import Fraction
import json
from core.db import digest, canonical
import z3

from core.decision import C, O, V, analyze, compile_ir, parse
from core.typed_rules import literal, marginal, rounded, research_requirements

REQUIRED = ("eligible", "genuine_purchase", "card_active", "valid_payment",
            "quota_available", "posted_on_time", "approved", "same_period")


def build(terms, evidence):
    if terms.get("status") != "PARTIAL" or not terms.get("aggregate_span"):
        raise ValueError("missing aggregate terms")
    rate = Fraction(terms["rate"])
    cap, total = terms["period_cap"], terms["total_reported_cap"]
    if not 0 < rate < 1 or not 0 < cap <= total:
        raise ValueError("invalid campaign")
    units = {key: "bool" for key in (*REQUIRED, "excluded")}
    units.update(prior="TWD", spend="TWD", previous_periods_paid="TWD")

    def money(value):
        return literal(value, "TWD")

    def accrued(value):
        return O("min", money(cap), rounded(value, rate, "half_up"))

    # Previous periods exclude the current period, whose entitlement is recomputed.
    prior, spend, paid = map(V, ("prior", "spend", "previous_periods_paid"))
    allowed = O("and", *(V(k) for k in REQUIRED), O("not", V("excluded")))
    delta = marginal(prior, spend, allowed, accrued)
    remaining = O("sub", money(total), O("add", paid, accrued(prior)))
    constraints = [O("ge", v, money(0)) for v in (prior, spend, paid, remaining)]
    return {
        "schema": 2, "scope": "COST_REDUCTION", "units": units, "objective_unit": "TWD",
        "variables": {k: "bool" if u == "bool" else "int" for k, u in units.items()},
        "constraints": [C(x, [evidence]) for x in constraints],
        "objective": O("min", delta, remaining), "objective_evidence": [evidence],
        "missing": [*REQUIRED, "exclusions", "actual prior spend and prior awards",
                    "refunds, tax, settlement and base reward are outside this model"],
    }


def conditional_inputs(prior, spend, paid):
    return {**dict.fromkeys(REQUIRED, True), "excluded": False, "prior": prior,
            "spend": spend, "previous_periods_paid": paid}


def evaluate(ir, inputs):
    if set(inputs) != set(ir["variables"]):
        raise ValueError("missing or unexpected facts")
    for key, kind in ir["variables"].items():
        if type(inputs[key]) is not (int if kind == "int" else bool):
            raise ValueError("invalid input type")
    env, constraints, objective = compile_ir(ir)
    solver = z3.Solver()
    solver.set(timeout=3000)
    solver.add(*constraints, *(env[k] == v for k, v in inputs.items()))
    if solver.check() != z3.sat:
        raise ValueError("inconsistent or unresolved inputs")
    result = solver.model().eval(objective).as_long()
    if result != parse(ir["objective"], inputs, False):
        raise ValueError("campaign replay mismatch")
    return result


def verify_source(c, ir):
    """Re-extract the archived clause; never rely on a verified flag alone."""
    from core.campaign import parse_richart
    ev, = ir["objective_evidence"]
    row = c.execute("""SELECT e.document_id, e.locator, e.excerpt, s.text
        FROM evidence e JOIN documents d ON e.document_id=d.id
        JOIN document_sections s ON e.section_id=s.id AND s.document_id=d.id
        WHERE e.id=? AND e.verified=1 AND d.source_id='bank_richart'
        AND s.locator=e.locator AND e.locator='body'""", (ev,)).fetchone()
    if not row or digest(list(row[:3])) != ev:
        raise ValueError("campaign evidence mismatch")
    terms = json.loads(row[2])
    extracted = parse_richart(row[3], date.fromisoformat(terms["start"]))
    # The generic decision layer separately validates its persistence envelope.
    semantic_ir = {k: v for k, v in ir.items() if k != "evidence_binding"}
    if canonical(extracted) != row[2] or canonical(build(extracted, ev)) != canonical(semantic_ir):
        raise ValueError("campaign rule mismatch")


def inspect(c, run, terms, evidence):
    ir = build(terms, evidence)
    verify_source(c, ir)
    env, constraints, objective = compile_ir(ir)
    cap = terms["period_cap"]
    rate = Fraction(terms["rate"])
    # First whole TWD reaching the cap under half-up rounding. Prove minimality.
    target = Fraction(2 * cap - 1, 2) / rate
    threshold = -(-target.numerator // target.denominator)
    bounds = z3.Solver()
    bounds.set(timeout=3000)
    bounds.add(*constraints, z3.Or(objective < 0, objective > cap,
        objective + env["previous_periods_paid"] > terms["total_reported_cap"],
        z3.And(env["excluded"], objective > 0),
        z3.And(env["prior"] == 0, env["spend"] < threshold, objective >= cap)))
    if bounds.check() != z3.unsat:
        raise ValueError("campaign bounds not proved")
    if evaluate(ir, conditional_inputs(0, threshold, 0)) != cap:
        raise ValueError("unreachable cap")
    scenario = {"prior": 0, "spend": threshold, "previous_periods_paid": 0}
    research = research_requirements(ir, scenario)
    result = analyze(c, run, "bank_richart", "aggregate_bonus", ir)
    return {"decision_id": result["decision_id"], "classification": result["classification"],
            "scope": "COST_REDUCTION", "period_cap_twd": cap,
            "total_cap_twd": terms["total_reported_cap"],
            "threshold_twd": threshold, "scenario": scenario, "research": research, "rate": str(rate), "missing": ir["missing"],
            "start": terms["start"], "end": terms["end"], "evidence": evidence}
