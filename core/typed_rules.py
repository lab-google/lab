"""Unit-checked integer subset of Decision IR. Values are never implicitly converted."""
from fractions import Fraction
from core.decision import O

UNITS = {"TWD", "TWD_CENT", "day", "count", "bool"}


def literal(n, unit):
    if unit not in UNITS - {"bool"} or type(n) is not int:
        raise ValueError("integer literal/unit")
    return {"op": "integer", "unit": unit, "value": n}


def rounded(node, rate, mode):
    if isinstance(rate, (float, bool)):
        raise ValueError("inexact rate")
    f = Fraction(rate)
    if f <= 0 or mode not in ("floor", "half_up"):
        raise ValueError("rate/rounding")
    return {"op": "rounded", "arg": node, "n": f.numerator, "d": f.denominator, "mode": mode}


def infer(node, units, depth=0):
    if depth > 16 or not isinstance(node, dict):
        raise ValueError("AST depth/type")
    op = node.get("op")
    if op == "var" and set(node) == {"op", "name"}:
        if node["name"] not in units:
            raise ValueError("undeclared variable")
        return units[node["name"]]
    if op == "integer" and set(node) == {"op", "value", "unit"}:
        return literal(node["value"], node["unit"])["unit"]
    if op == "rounded" and set(node) == {"op", "arg", "n", "d", "mode"}:
        if any(type(node[k]) is not int or node[k] <= 0 for k in ("n", "d")):
            raise ValueError("invalid rate")
        unit = infer(node["arg"], units, depth + 1)
        if unit not in ("TWD", "TWD_CENT") or node["mode"] not in ("floor", "half_up"):
            raise ValueError("rounding type")
        return unit
    args = node.get("args")
    if set(node) != {"op", "args"} or not isinstance(args, list) or not 1 <= len(args) <= 64:
        raise ValueError("invalid expression")
    kinds = [infer(arg, units, depth + 1) for arg in args]
    if op == "if" and len(kinds) == 3 and kinds[0] == "bool" and kinds[1] == kinds[2]:
        return kinds[1]
    if len(set(kinds)) != 1:
        raise ValueError("unit mismatch")
    unit = kinds[0]
    if unit == "bool":
        if op in ("and", "or") or (op == "not" and len(args) == 1):
            return unit
    elif len(args) == 2:
        if op in ("add", "sub", "min"):
            return unit
        if op in ("lt", "le", "gt", "ge", "eq"):
            return "bool"
    raise ValueError("operator/type mismatch")


def validate(ir):
    units = ir["units"]
    if not isinstance(units, dict) or set(units) != set(ir["variables"]):
        raise ValueError("unit declarations")
    for key, unit in units.items():
        expected = "bool" if unit == "bool" else "int"
        if unit not in UNITS or ir["variables"][key] != expected:
            raise ValueError("variable type")
    for row in ir["constraints"]:
        if infer(row["expr"], units) != "bool":
            raise ValueError("constraint type")
    if ir["objective_unit"] == "bool" or infer(ir["objective"], units) != ir["objective_unit"]:
        raise ValueError("objective type")


def marginal(before, amount, allowed, accrued):
    """Credit is the change in accrued value, not a fresh cap per purchase."""
    return O("sub", accrued(O("if", allowed, O("add", before, amount), before)), accrued(before))

def research_requirements(ir, fixed, budget=64):
    """Minimum sufficient boolean assumptions for a positive conditional objective.

    Fix every amount and all known facts. Each counterexample must be excluded
    by at least one chosen literal. A final UNSAT check proves sufficiency.
    """
    import z3
    from core.decision import compile_ir

    if ir.get("schema") != 2 or set(fixed) - set(ir["variables"]):
        raise ValueError("typed decision and declared facts required")
    env, constraints, objective = compile_ir(ir)
    unknown = []
    for name, kind in ir["variables"].items():
        if name not in fixed and kind == "bool":
            unknown.append(name)
        elif name not in fixed or type(fixed[name]) is not (bool if kind == "bool" else int):
            raise ValueError("fix all numeric inputs and use exact types")
    base = constraints + [env[k] == v for k, v in fixed.items()]
    choices = z3.Optimize()
    choices.set(timeout=2000)
    choices.add(*base, objective > 0)
    use = {k: z3.FreshBool("assume") for k in unknown}
    if unknown:
        choices.minimize(z3.Sum([z3.If(flag, 1, 0) for flag in use.values()]))
    against = z3.Solver()
    against.set(timeout=2000)
    against.add(*base, objective <= 0)
    for i in range(budget):
        verdict = choices.check()
        if verdict == z3.unsat:
            return {"status": "NO_POSITIVE_MODEL"}
        if verdict == z3.unknown:
            break
        model = choices.model()
        picked = {k: z3.is_true(model.eval(env[k], model_completion=True))
                  for k in unknown if z3.is_true(model.eval(use[k]))}
        # Prefer counterexamples close to the positive witness. For conjunctive
        # guards a one-bit change forces the missing literal immediately.
        against.push()
        against.add(*(env[k] == v for k, v in picked.items()))
        same = [env[k] == model.eval(env[k], model_completion=True)
                for k in unknown if k not in picked]
        result = against.check()
        if result == z3.unsat:
            return {"status": "SUFFICIENT_IN_MODEL", "assumptions": picked,
                    "counterexamples": i, "verified_facts": False}
        if result == z3.unknown:
            break
        bad = against.model()
        for literal in same:
            if against.check(literal) == z3.sat:
                bad = against.model()
                against.add(literal)
        against.pop()
        choices.add(z3.Or(*[z3.And(use[k], env[k] != bad.eval(env[k], model_completion=True))
                            for k in unknown]))
    return {"status": "UNKNOWN"}
