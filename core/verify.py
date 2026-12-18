"""Bounded optimization, explicit counterexamples and repeated-cycle validation."""
from fractions import Fraction as F
import z3
from core.ir import q
from core.planner import plan,replay,qualification,amount,trace_day

def maximize_cents(actions,initial,cash,steps=6,horizon=30,facts=None,strict=True,timeout=8000,policies=(),policy_facts=None,**group_options):
    # At most steps actions. Ignoring all inputs yields a valid gross upper bound.
    largest=max([amount(a,cash,a.maximum,output=True) for a in actions]+[F(0)])
    upper=int(largest*steps*100);lo=0;hi=upper+1;best=None;queries=0;unknown=False
    while hi-lo>1:
        mid=(lo+hi)//2;queries+=1
        r=plan(actions,initial,cash,steps,horizon,facts,strict,F(mid,100),timeout,policies=policies,policy_facts=policy_facts,**group_options)
        if r["status"]=="SAT":best=r;lo=mid
        elif r["status"] in ("UNSAT","NO_MODEL"):hi=mid
        else:unknown=True;break
    return {"lower_gain":str(F(lo,100)),"upper_gain":str(F(hi-1,100)),"cent_optimal":not unknown and hi-lo==1,
            "queries":queries,"best":best,"scope":"bounded action/horizon model, nonnegative gain measured in whole cents"}

def qualification_counterexample(actions,trace,known,uncertain):
    """Can a fixed plan violate a required factual predicate?
    Uncertain names must be explicitly enumerated; other unknown facts block proof.
    """
    byid={a.id:a for a in actions};selected=[byid[r["id"]] for r in trace]
    if any(not all((a.reviewed,a.costs_known,a.validity_known,a.exceptions_resolved)) for a in selected):
        return {"status":"UNKNOWN","missing":"unreviewed action, unknown cost, validity or exception"}
    names={k for a in selected for k in (*a.requires,*a.prohibits)}
    if any(known.get(k,"UNKNOWN")=="UNKNOWN" and k not in uncertain for k in names):
        return {"status":"UNKNOWN","missing":"unbounded factual context"}
    s=z3.Solver();facts={k:z3.Bool("fact_"+str(i)) for i,k in enumerate(sorted(names))}
    for k in names:
        if k not in uncertain and known.get(k) in ("TRUE","FALSE"):s.add(facts[k]==(known[k]=="TRUE"))
    violations=[z3.Not(facts[k]) for a in selected for k in a.requires]+[facts[k] for a in selected for k in a.prohibits]
    s.add(z3.Or(*violations))
    r=s.check();out={"status":str(r).upper(),"model":s.sexpr(),"scope":"qualification robustness only"}
    if r==z3.sat:out["counterexample"]={k:z3.is_true(s.model().eval(v,model_completion=True)) for k,v in facts.items()}
    return out

def repeat(actions,initial,cash,trace,facts,cycles,cycle_period,policies=(),policy_facts=None):
    if not 1<=cycles<=100 or cycle_period<1:raise ValueError("cycle bounds")
    state={k:F(v) for k,v in initial.items()};ledger={};gains=[]
    if not trace:return {"status":"NO_PLAN","completed":0}
    byid={a.id:a for a in actions}
    try:
        days = [trace_day(row) for row in trace]
    except ValueError as exc:
        return {"status":"INVALID_CYCLE_WINDOW","completed":0,"reason":str(exc)}
    if any(day+byid[row["id"]].duration>cycle_period for row,day in zip(trace,days)):
        return {"status":"INVALID_CYCLE_WINDOW","completed":0,"reason":"trace settlement outside cycle window"}
    for i in range(cycles):
        offset=i*cycle_period
        moved=[{**row,"time":day+offset} for row,day in zip(trace,days)]
        try:
            # Do not reset lifetime limits or validity. Period buckets are absolute.
            new,ledger=replay(actions,state,moved,(i+1)*cycle_period,facts,True,ledger,policies,policy_facts)
            if any(new.get(k,0)!=state.get(k,0) for k in set(new)|set(state) if k!=cash):raise ValueError("noncash closure")
            gain=new.get(cash,0)-state.get(cash,0)
            if gain<=0:raise ValueError("nonpositive gain")
        except ValueError as e:
            return {"status":"FINITE_STOP","completed":i,"reason":str(e),"gains":gains}
        gains.append(str(gain));state=new
    return {"status":"FINITE_VERIFIED","completed":cycles,"gains":gains,"net":str(state[cash]-F(initial.get(cash,0))),
            "scope":"fixed quantities, explicit finite cycles; no proof of unlimited market capacity"}

def classify(*,cash_closed,random_outcome,ordinary_consumption,reset_period,lifetime_limit,verified_cycles):
    if random_outcome:return "RANDOM"
    if ordinary_consumption:return "COST_REDUCTION"
    if not cash_closed:return "UNVERIFIED"
    if lifetime_limit==1:return "ONE_TIME"
    if lifetime_limit is not None:return "FINITE"
    if reset_period and verified_cycles>1:return "PERIODIC_MODEL"
    return "UNVERIFIED"


def minimize_capital(actions,cash,ceiling,steps=6,horizon=30,facts=None,strict=True,min_gain=F(1,100),timeout=8000,policies=(),policy_facts=None,**group_options):
    """Whole-cent principal search. UNKNOWN never proves a lower bound."""
    ceiling=F(ceiling)
    if ceiling<0 or (ceiling*100).denominator!=1:raise ValueError("whole-cent capital ceiling required")
    hi=int(ceiling*100);lo=-1;queries=1
    def run(x):
        return plan(actions,{cash:F(x,100)},cash,steps,horizon,facts,strict,min_gain,timeout,policies=policies,policy_facts=policy_facts,**group_options)
    best=run(hi)
    if best["status"]!="SAT":
        return {"status":best["status"],"ceiling":str(ceiling),"queries":queries,"best":None}
    while hi-lo>1:
        mid=(lo+hi)//2;trial=run(mid);queries+=1
        if trial["status"]=="SAT":hi=mid;best=trial
        elif trial["status"] in ("UNSAT","NO_MODEL"):lo=mid
        else:break
    return {"status":"SAT","lower_capital":str(F(lo+1,100)),"upper_capital":str(F(hi,100)),
            "cent_optimal":hi-lo==1,"queries":queries,"best":best,"scope":"minimum capital in the bounded model only"}
