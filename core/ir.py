"""Bounded linear resource planning, exact rational arithmetic.
No assumption that absent restrictions imply legality; strict requires reviewed rules.
"""
from dataclasses import dataclass
from fractions import Fraction as F
import z3

def q(n):
    n=F(n);return z3.RealVal(f"{n.numerator}/{n.denominator}")
def exact(v):return F(v.numerator_as_long(),v.denominator_as_long())

@dataclass(frozen=True)
class Rule:
    id:str
    inputs:dict
    outputs:dict
    minimum:F
    capacity:F
    uses:int
    evidence:str
    eligibility:str="UNKNOWN"
    costs_known:bool=False
    group:str=""
    group_limit:int=1
    def __post_init__(self):
        if not self.inputs or not self.outputs or not self.evidence or self.minimum<=0 or self.capacity<self.minimum or self.uses<1 or self.group_limit<1:
            raise ValueError("invalid rule")
        if self.eligibility not in ("TRUE","FALSE","UNKNOWN") or any(F(v)<=0 for v in [*self.inputs.values(),*self.outputs.values()]):raise ValueError("invalid rule fields")

def replay(rules,initial,trace):
    state={k:F(v) for k,v in initial.items()};used={};vol={};groups={}
    for rid,amount in trace:
        r=rules[rid];x=F(amount)
        if r.eligibility=="FALSE" or x<r.minimum:raise ValueError("eligibility/minimum")
        used[rid]=used.get(rid,0)+1;vol[rid]=vol.get(rid,F(0))+x
        if used[rid]>r.uses or vol[rid]>r.capacity:raise ValueError("rule limit")
        if r.group:
            groups[r.group]=groups.get(r.group,0)+1
            if groups[r.group]>r.group_limit:raise ValueError("shared limit")
        for a,v in r.inputs.items():
            state[a]=state.get(a,F(0))-F(v)*x
            if state[a]<0:raise ValueError("insufficient funds")
        for a,v in r.outputs.items():state[a]=state.get(a,F(0))+F(v)*x
    return state

def solve(rules,initial,cash,steps=4,strict=True,timeout=5000,minimum_gain=F(1,100)):
    if steps<1 or steps>6:raise ValueError("steps outside scope")
    if len({r.id for r in rules})!=len(rules):raise ValueError("duplicate rules")
    initial={k:F(v) for k,v in initial.items()}
    if any(v<0 for v in initial.values()) or minimum_gain<=0:raise ValueError("invalid initial state")
    rules=[r for r in rules if r.eligibility!="FALSE" and (not strict or (r.eligibility=="TRUE" and r.costs_known))]
    if not rules:return {"status":"NO_MODEL","reason":"no eligible rules","strict":strict}
    assets=sorted(set(initial)|{cash}|{a for r in rules for a in (*r.inputs,*r.outputs)})
    s=z3.Solver();s.set(timeout=timeout)
    choice=[z3.Int(f"action_{t}") for t in range(steps)]
    qty=[z3.Real(f"qty_{t}") for t in range(steps)]
    bal={a:[z3.Real(f"balance_{i}_{t}") for t in range(steps+1)] for i,a in enumerate(assets)}
    for a in assets:
        s.add(bal[a][0]==q(initial.get(a,0)),*[x>=0 for x in bal[a]])
        if a!=cash:s.add(bal[a][-1]==q(initial.get(a,0)))
    s.add(bal[cash][-1]>=q(initial.get(cash,0)+minimum_gain))
    for t in range(steps):
        no_op=z3.And(choice[t]==-1,qty[t]==0,*[bal[a][t+1]==bal[a][t] for a in assets])
        options=[no_op]
        for i,r in enumerate(rules):
            options.append(z3.And(choice[t]==i,qty[t]>=q(r.minimum),qty[t]<=q(r.capacity),
              *[bal[a][t]>=q(r.inputs.get(a,0))*qty[t] for a in assets],
              *[bal[a][t+1]==bal[a][t]+q(F(r.outputs.get(a,0))-F(r.inputs.get(a,0)))*qty[t] for a in assets]))
        s.add(z3.Or(*options))
    for i,r in enumerate(rules):
        s.add(z3.Sum([z3.If(choice[t]==i,qty[t],q(0)) for t in range(steps)])<=q(r.capacity))
        s.add(z3.Sum([z3.If(choice[t]==i,1,0) for t in range(steps)])<=r.uses)
    for group in {r.group for r in rules if r.group}:
        ids=[i for i,r in enumerate(rules) if r.group==group];limit=min(rules[i].group_limit for i in ids)
        s.add(z3.Sum([z3.If(z3.Or(*[choice[t]==i for i in ids]),1,0) for t in range(steps)])<=limit)
    result=s.check()
    out={"status":str(result).upper(),"strict":strict,"steps":steps,"rules":len(rules),"model":s.sexpr()}
    if result==z3.unknown:out["reason"]=s.reason_unknown()
    if result!=z3.sat:return out
    m=s.model();trace=[]
    for t in range(steps):
        i=m.eval(choice[t]).as_long()
        if i>=0:trace.append((rules[i].id,str(exact(m.eval(qty[t])))))
    final=replay({r.id:r for r in rules},initial,trace)
    assert all(final.get(a,0)==exact(m.eval(bal[a][-1])) for a in assets)
    out.update(trace=trace,net=str(final[cash]-initial.get(cash,0)),replay="MATCH",executable=False)
    return out
