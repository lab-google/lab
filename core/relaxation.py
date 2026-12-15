"""Sound linear aggregate relaxation for bounded cash/asset closure.

Every feasible temporal witness maps to aggregate action counts and quantities.
Dropping ordering, integer lots, intermediate balances and distinct-source
constraints can only enlarge the feasible set. Only UNSAT is conclusive here.
"""
from fractions import Fraction as F
import z3
from core.ir import q

def prove_infeasible(actions,initial,cash,steps,horizon,min_gain,target=None,max_spend=None,timeout=2000):
    if not actions or any(a.computed_inputs or a.computed_outputs for a in actions):
        return None
    s=z3.SolverFor("QF_LRA");s.set(timeout=timeout)
    count=[z3.Real("aggregate_count_"+str(i)) for i in range(len(actions))]
    quantity=[z3.Real("aggregate_quantity_"+str(i)) for i in range(len(actions))]
    assets=set(initial)|{cash}|{k for a in actions for d in (a.inputs,a.outputs,a.fixed_inputs,a.fixed_outputs) for k in d}
    if target:assets.add(target[0])
    for i,a in enumerate(actions):
        s.add(count[i]>=0,quantity[i]>=0,quantity[i]>=q(a.minimum)*count[i],quantity[i]<=q(a.maximum)*count[i])
        if a.opens+a.duration>horizon:s.add(count[i]==0)
    s.add(z3.Sum(count)<=steps)
    # Sum each shared/lifetime capacity across all possible periods. We ignore
    # prior consumption and the actual window, a conservative upper relaxation.
    limits={}
    for i,a in enumerate(actions):
        for lim in (a.limit,*a.shared_limits):
            if lim.id in limits and limits[lim.id][0]!=lim:raise ValueError("shared limit conflict")
            limits.setdefault(lim.id,(lim,[]))[1].append(i)
    for lim,idx in limits.values():
        buckets=horizon//lim.period+1 if lim.period else 1
        s.add(z3.Sum([count[i] for i in idx])<=lim.max_uses*buckets,
              z3.Sum([quantity[i] for i in idx])<=q(lim.max_volume)*buckets)
    final={}
    for k in sorted(assets):
        terms=[]
        for i,a in enumerate(actions):
            slope=F(a.outputs.get(k,0))-F(a.inputs.get(k,0))
            fixed=F(a.fixed_outputs.get(k,0))-F(a.fixed_inputs.get(k,0))
            if slope:terms.append(q(slope)*quantity[i])
            if fixed:terms.append(q(fixed)*count[i])
        final[k]=q(initial.get(k,0))+z3.Sum(terms)
        if k!=cash and (not target or k!=target[0]):s.add(final[k]==q(initial.get(k,0)))
    if target:
        s.add(final[target[0]]>=q(initial.get(target[0],0)+target[1]),
              final[cash]>=q(initial.get(cash,0)-F(max_spend)))
    else:s.add(final[cash]>=q(initial.get(cash,0)+F(min_gain)))
    status=s.check()
    if status!=z3.unsat:return None
    return {"status":"UNSAT","model":s.sexpr(),"proof_method":"AGGREGATE_LINEAR_RELAXATION",
            "scope":"UNSAT in a superset of temporal plans; no positive closed plan under the supplied action universe and bounds"}
