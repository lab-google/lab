"""Counterexample search against explicit qualification and policy predicates.

A counterexample is a logical scenario, not a claim about any actual person's
eligibility. No guarantee is inferred for an unreviewed or incomplete rule.
"""
from fractions import Fraction as F
import z3
from core.ir import q,exact
from core.planner import qualification

def guard_counterexample(actions,trace,known,policies=(),policy_facts=None):
    policy_facts=policy_facts or {}
    byid={a.id:a for a in actions}
    selected=[byid[r["id"]] for r in trace]
    if not selected:return {"status":"NO_PLAN"}
    ids={a.id for a in selected}
    relevant=[p for p in policies if ids.intersection(p["applies_to"])]
    s=z3.Solver();s.set(timeout=8000)
    flat={};typed={};kinds={}
    names=sorted({k for a in selected for k in (*a.requires,*a.prohibits)})
    for i,k in enumerate(names):
        flat[k]=z3.Bool("qualification_"+str(i))
        value=known.get(k,"UNKNOWN")
        if value not in ("TRUE","FALSE","UNKNOWN"):raise ValueError("qualification fact")
        if value!="UNKNOWN":s.add(flat[k]==(value=="TRUE"))

    def variable(name,kind):
        if name in kinds and kinds[name]!=kind:raise ValueError("inconsistent policy fact type")
        if name in typed:return typed[name]
        kinds[name]=kind;v=(z3.Bool if kind=="bool" else z3.Real)("policy_"+str(len(typed)))
        typed[name]=v
        val=policy_facts.get(name)
        if val is not None:
            if kind=="bool":
                if type(val) is not bool:raise ValueError("boolean policy fact")
                s.add(v==val)
            else:
                if isinstance(val,(bool,float)):raise ValueError("exact policy fact")
                s.add(v==q(F(val)))
        return v

    def expr(e,depth=0):
        if depth>24:raise ValueError("policy expression depth")
        op=e["op"]
        if op=="const":
            if type(e["value"]) is not bool:raise ValueError("policy constant")
            return z3.BoolVal(e["value"])
        if op=="fact":return variable(e["name"],"bool")
        if op in ("and","or"):return (z3.And if op=="and" else z3.Or)(*[expr(x,depth+1) for x in e["args"]])
        if op=="not":return z3.Not(expr(e["arg"],depth+1))
        if op in ("le","lt","ge","gt","eq"):
            x=variable(e["name"],"real");y=q(F(e["value"]))
            return {"le":x<=y,"lt":x<y,"ge":x>=y,"gt":x>y,"eq":x==y}[op]
        raise ValueError("unsupported policy expression")
    violations=[z3.Not(flat[k]) for a in selected for k in a.requires]+[flat[k] for a in selected for k in a.prohibits]
    for p in relevant:
        active=z3.And(expr(p["when"]),z3.Not(z3.Or(*[expr(x) for x in p.get("exceptions",[])])))
        if p["effect"]=="deny":violations.append(active)
        elif p["effect"]=="require":violations.append(z3.And(active,z3.Not(expr(p["predicate"]))))
        else:raise ValueError("unsupported policy effect")
    unresolved=sorted({a.id for a in selected if not all((a.reviewed,a.costs_known,a.validity_known,a.exceptions_resolved))})
    unreviewed_policies=[p["id"] for p in relevant if not p.get("reviewed")]
    s.add(z3.Or(*violations));r=s.check()
    out={"status":str(r).upper(),"model":s.sexpr(),"unreviewed_actions":unresolved,"unreviewed_policies":unreviewed_policies,
         "unbounded_numeric_facts":[k for k in kinds if kinds[k]=="real" and policy_facts.get(k) is None],
         "scope":"explicit logical guards only; unknown real-world costs, eligibility and omitted rules are not certified"}
    if r==z3.sat:
        m=s.model()
        f={k:"TRUE" if z3.is_true(m.eval(v,model_completion=True)) else "FALSE" for k,v in flat.items()}
        p={k:z3.is_true(m.eval(v,model_completion=True)) if kinds[k]=="bool" else str(exact(m.eval(v,model_completion=True))) for k,v in typed.items()}
        rejected=[a.id for a in selected if qualification(a,{**known,**f},relevant,{**policy_facts,**p})=="FALSE"]
        if not rejected:raise ValueError("counterexample failed independent policy evaluation")
        out["counterexample"]={"qualification":f,"policy_facts":p,"rejected_actions":sorted(set(rejected))}
    elif r==z3.unknown:out["reason"]=s.reason_unknown()
    out["robustness_verified"]=r==z3.unsat and not unresolved and not unreviewed_policies and not out["unbounded_numeric_facts"]
    return out
