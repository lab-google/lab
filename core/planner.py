"""General bounded temporal action compiler. Exact money, source-scoped resources.
No real-world authorization is inferred from a solver witness.
"""
from dataclasses import dataclass,field
from fractions import Fraction as F
from collections import defaultdict
import z3
from core.ir import q,exact
from core.formulas import validate as validate_formula,calc,smt

def amounts(d):
    return {k:F(v) for k,v in d.items()}

@dataclass(frozen=True)
class Limit:
    id:str
    max_uses:int
    max_volume:F
    period:int=0
    def __post_init__(self):
        if not self.id or self.max_uses<1 or self.max_volume<=0 or self.period<0:raise ValueError("invalid limit")

@dataclass(frozen=True)
class Action:
    id:str
    domain:str
    evidence:tuple
    inputs:dict
    outputs:dict
    minimum:F
    maximum:F
    limit:Limit
    fixed_inputs:dict=field(default_factory=dict)
    fixed_outputs:dict=field(default_factory=dict)
    lot:F=F(0)
    duration:int=0
    opens:int=0
    closes:int=0
    requires:tuple=()
    prohibits:tuple=()
    # Any exception must be resolved explicitly by the adapter before use.
    exceptions_resolved:bool=False
    costs_known:bool=False
    validity_known:bool=False
    reviewed:bool=False
    obligation_resources:tuple=()
    shared_limits:tuple=()
    computed_inputs:dict=field(default_factory=dict)
    computed_outputs:dict=field(default_factory=dict)
    def __post_init__(self):
        if not self.id or not self.domain or not self.evidence or not (self.inputs or self.fixed_inputs or self.computed_inputs) or not (self.outputs or self.fixed_outputs or self.computed_outputs):raise ValueError("incomplete action")
        if self.minimum<=0 or self.maximum<self.minimum or self.lot<0 or not 0<=self.opens<=self.closes or self.duration<0:raise ValueError("invalid bounds")
        if any(not k or F(v)<=0 for d in (self.inputs,self.outputs,self.fixed_inputs,self.fixed_outputs) for k,v in d.items()):raise ValueError("invalid resource")
        for d in (self.computed_inputs,self.computed_outputs):
            for k,v in d.items():
                if not k:raise ValueError("formula resource")
                validate_formula(v)
        if set(self.requires)&set(self.prohibits):raise ValueError("contradictory qualification")
        if not set(self.obligation_resources)<=set(self.inputs)|set(self.outputs)|set(self.fixed_inputs)|set(self.fixed_outputs)|set(self.computed_inputs)|set(self.computed_outputs):raise ValueError("unrepresented obligation")
        if len({x.id for x in (self.limit,*self.shared_limits)})!=1+len(self.shared_limits):raise ValueError("duplicate limit")

def input_keys(a):return set(a.inputs)|set(a.fixed_inputs)|set(a.computed_inputs)
def output_keys(a):return set(a.outputs)|set(a.fixed_outputs)|set(a.computed_outputs)
def amount(a,k,x,output=False,symbolic=False):
    linear,fixed,computed=(a.outputs,a.fixed_outputs,a.computed_outputs) if output else (a.inputs,a.fixed_inputs,a.computed_inputs)
    if symbolic:
        return q(linear.get(k,0))*x+q(fixed.get(k,0))+(smt(computed[k],x) if k in computed else q(0))
    return F(linear.get(k,0))*x+F(fixed.get(k,0))+(calc(computed[k],x) if k in computed else F(0))

def qualification_detail(a, facts, policies=(), policy_facts=None):
    """One decision path for planning, replay and evidence diagnostics."""
    from core.semantics import assess, conjunction, negate
    checks = []
    for role, names in (("requires", a.requires), ("prohibits", a.prohibits)):
        for name in names:
            value = facts.get(name, "UNKNOWN")
            if value not in ("TRUE", "FALSE", "UNKNOWN"):
                raise ValueError("invalid qualification fact")
            checks.append((role, name, negate(value) if role == "prohibits" else value))
    for trace in assess(policies, a.id, policy_facts or {})["traces"]:
        checks.append(("policy", trace["id"], trace["status"]))
    for gate in ("exceptions_resolved", "costs_known", "validity_known", "reviewed"):
        checks.append(("evidence", gate, "TRUE" if getattr(a, gate) is True else "UNKNOWN"))
    return {
        "status": conjunction(status for _, _, status in checks),
        "blockers": [{"kind": kind, "key": key, "status": status}
                     for kind, key, status in checks if status != "TRUE"],
    }


def qualification(a, facts, policies=(), policy_facts=None):
    return qualification_detail(a, facts, policies, policy_facts)["status"]


def reachability(actions,initial):
    # Conservative hypergraph closure. Fixed inputs matter; never drops policies
    # or compares distinct accounts by currency name.
    available={k for k,v in initial.items() if F(v)>0};chosen={}
    changed=True
    while changed:
        changed=False
        for a in actions:
            if a.id in chosen:continue
            # Nonnegative monotone computed inputs may be zero at the minimum.
            # Keeping them in the mandatory resource set would wrongly prune feasible actions.
            if {k for k in input_keys(a) if amount(a,k,a.minimum)>0}<=available:
                chosen[a.id]=a;available.update(output_keys(a));changed=True
    return list(chosen.values())

def _limits(actions):
    limits={}
    for a in actions:
        for lim in (a.limit,*a.shared_limits):
            if lim.id in limits and limits[lim.id]!=lim:raise ValueError("inconsistent shared limit")
            limits[lim.id]=lim
    return limits

def trace_day(row):
    """Decode a solver/JSON witness day without rounding or coercion."""
    value = row.get("time")
    if type(value) is not int or value < 0:
        raise ValueError("invalid trace day")
    return value

def replay(actions,initial,trace,horizon,facts,strict=True,prior=None,policies=(),policy_facts=None):
    """Independent event ledger (no solver constraints reused)."""
    byid={a.id:a for a in actions};limits=_limits(actions)
    state=defaultdict(F,amounts(initial));pending=[];uses=defaultdict(int);vol=defaultdict(F);last=0
    for key,pair in (prior or {}).items():uses[key]=pair[0];vol[key]=F(pair[1])
    def settle(t):
        keep=[]
        for due,outputs in pending:
            if due<=t:
                for k,v in outputs.items():state[k]+=v
            else:keep.append((due,outputs))
        pending[:]=keep
    for row in trace:
        a=byid[row["id"]];t=trace_day(row);x=F(row["qty"])
        status=qualification(a,facts,policies,policy_facts)
        if status=="FALSE" or (strict and status!="TRUE"):raise ValueError("qualification")
        if not (last<=t<=horizon and a.opens<=t<=a.closes and t+a.duration<=horizon):raise ValueError("time")
        if not a.minimum<=x<=a.maximum or (a.lot and (x/a.lot).denominator!=1):raise ValueError("quantity")
        settle(t)
        for lim in (a.limit,*a.shared_limits):
            key=(lim.id,t//lim.period if lim.period else 0)
            uses[key]+=1;vol[key]+=x
            if uses[key]>lim.max_uses or vol[key]>lim.max_volume:raise ValueError("limit")
        for k in input_keys(a):
            state[k]-=amount(a,k,x)
            if state[k]<0:raise ValueError("insufficient balance")
        outputs={k:amount(a,k,x,output=True) for k in output_keys(a)}
        pending.append((t+a.duration,outputs));last=t
    settle(horizon)
    if pending:raise ValueError("unsettled balance")
    return dict(state),{k:(uses[k],str(vol[k])) for k in uses}

def plan(actions,initial,cash,steps=6,horizon=30,facts=None,strict=True,min_gain=F(1,100),timeout=8000,prior=None,policies=(),policy_facts=None,target=None,max_spend=None,min_domains=1,min_sources=0,domain_groups=None,source_groups=None):
    facts=facts or {};prior=prior or {};initial=amounts(initial);min_gain=F(min_gain)
    domain_groups=domain_groups or {};source_groups=source_groups or {}
    if not 1<=min_domains<=6 or not 0<=min_sources<=32:raise ValueError("cross-source bounds")
    if not 1<=steps<=6 or not 0<=horizon<=366 or min_gain<=0 or any(v<0 for v in initial.values()):raise ValueError("query bounds")
    if target is not None:
        target=(str(target[0]),F(target[1]))
        if target[0]==cash or target[1]<=0 or max_spend is None or F(max_spend)<0 or target[0] in {k for a in actions for k in a.obligation_resources}:raise ValueError("noncash goal")
    if len({a.id for a in actions})!=len(actions):raise ValueError("duplicate action")
    if any(v not in ("TRUE","FALSE","UNKNOWN") for v in facts.values()):raise ValueError("fact status")
    eligible=[a for a in actions if qualification(a,facts,policies,policy_facts)!="FALSE" and (not strict or qualification(a,facts,policies,policy_facts)=="TRUE")]
    eligible=reachability(eligible,initial)
    if not eligible:return {"status":"NO_MODEL","strict":strict,"eligible":0,"scope":"no eligible reachable action"}
    domains={domain_groups.get(a.id,a.domain) for a in eligible}
    origins={g for a in eligible for g in source_groups.get(a.id,())}
    if len(domains)<min_domains or len(origins)<min_sources:
        return {"status":"NO_MODEL","strict":strict,"eligible":len(eligible),"reachable_domains":len(domains),"reachable_source_hosts":len(origins),"scope":"insufficient reachable distinct domain/source groups; no actual cross-source witness"}
    limits=_limits(eligible)
    for (lid,period),pair in prior.items():
        if lid not in limits or period<0 or pair[0]<0 or F(pair[1])<0:raise ValueError("invalid historical limit state")
        if pair[0]>limits[lid].max_uses or F(pair[1])>limits[lid].max_volume:raise ValueError("prior exceeds limit")
    from core.relaxation import prove_infeasible
    relaxed=prove_infeasible(eligible,initial,cash,steps,horizon,min_gain,target,max_spend,timeout=min(2000,timeout))
    if relaxed is not None:
        return {**relaxed,"strict":strict,"steps":steps,"horizon":horizon,"eligible":len(eligible),"input_actions":len(actions),"minimum_domains":min_domains,"minimum_source_hosts":min_sources,"objective":"NONCASH_GOAL" if target else "CASH_CLOSURE"}
    assets=sorted(set(initial)|{cash}|{k for a in eligible for k in input_keys(a)|output_keys(a)}|({target[0]} if target else set()))
    s=z3.Solver();s.set(timeout=timeout)
    action=[z3.Int("act_"+str(i)) for i in range(steps)]
    at=[z3.Int("time_"+str(i)) for i in range(steps)]
    qty=[z3.Real("quantity_"+str(i)) for i in range(steps)]
    due=[z3.Int("due_"+str(i)) for i in range(steps)]
    lots=[z3.Int("lots_"+str(i)) for i in range(steps)]
    inp={k:[z3.Real("input_"+str(j)+"_"+str(i)) for i in range(steps)] for j,k in enumerate(assets)}
    out={k:[z3.Real("output_"+str(j)+"_"+str(i)) for i in range(steps)] for j,k in enumerate(assets)}
    for i in range(steps):
        s.add(at[i]>=0,at[i]<=horizon,due[i]>=at[i],due[i]<=horizon)
        if i:s.add(at[i]>=at[i-1],z3.Implies(action[i-1]==-1,action[i]==-1))
        opts=[z3.And(action[i]==-1,qty[i]==0,due[i]==at[i],*[inp[k][i]==0 for k in assets],*[out[k][i]==0 for k in assets])]
        for j,a in enumerate(eligible):
            terms=[action[i]==j,qty[i]>=q(a.minimum),qty[i]<=q(a.maximum),at[i]>=a.opens,at[i]<=a.closes,due[i]==at[i]+a.duration]
            if a.lot:terms.extend([lots[i]>=1,qty[i]==q(a.lot)*lots[i]])
            for k in assets:
                terms.extend([inp[k][i]==amount(a,k,qty[i],symbolic=True),
                              out[k][i]==amount(a,k,qty[i],output=True,symbolic=True)])
            opts.append(z3.And(*terms))
        s.add(z3.Or(*opts))
        for k in assets:
            if horizon==0:
                available=q(initial.get(k,0))+z3.Sum([out[k][j]-inp[k][j] for j in range(i)])
            else:
                available=q(initial.get(k,0))+z3.Sum([z3.If(due[j]<=at[i],out[k][j],q(0))-inp[k][j] for j in range(i)])
            s.add(available>=inp[k][i])
    for lid,lim in limits.items():
        indices=[j for j,a in enumerate(eligible) if lid in {x.id for x in (a.limit,*a.shared_limits)}]
        for period in range(horizon//lim.period+1 if lim.period else 1):
            matches=[z3.And(z3.Or(*[action[i]==j for j in indices]),at[i]/lim.period==period if lim.period else z3.BoolVal(True)) for i in range(steps)]
            used,volume=prior.get((lid,period),(0,0))
            s.add(z3.Sum([z3.If(x,1,0) for x in matches])+used<=lim.max_uses,
                  z3.Sum([z3.If(x,qty[i],q(0)) for i,x in enumerate(matches)])+q(volume)<=q(lim.max_volume))
    # Count groups touched by actual selected actions, not merely imported data.
    for threshold,groups,belongs in (
        (min_domains,domains,lambda a,g:domain_groups.get(a.id,a.domain)==g),
        (min_sources,origins,lambda a,g:g in source_groups.get(a.id,())),
    ):
        if threshold<=0:continue
        used=[]
        for group in sorted(groups):
            idx=[i for i,a in enumerate(eligible) if belongs(a,group)]
            used.append(z3.If(z3.Or(*[action[t]==j for t in range(steps) for j in idx]),1,0))
        s.add(z3.Sum(used)>=threshold)
    final={k:q(initial.get(k,0))+z3.Sum(out[k])-z3.Sum(inp[k]) for k in assets}
    for k in assets:
        if k!=cash and (not target or k!=target[0]):s.add(final[k]==q(initial.get(k,0)))
    if target:
        s.add(final[target[0]]>=q(initial.get(target[0],0)+target[1]),final[cash]>=q(initial.get(cash,0)-F(max_spend)))
    else:s.add(final[cash]>=q(initial.get(cash,0)+min_gain))
    result=s.check()
    report={"status":str(result).upper(),"strict":strict,"steps":steps,"horizon":horizon,"eligible":len(eligible),"input_actions":len(actions),"model":s.sexpr(),"optimality":"NOT_CLAIMED","minimum_domains":min_domains,"minimum_source_hosts":min_sources,"objective":"NONCASH_GOAL" if target else "CASH_CLOSURE"}
    if result==z3.unknown:report["reason"]=s.reason_unknown()
    if result!=z3.sat:return report
    m=s.model();trace=[]
    for i in range(steps):
        j=m.eval(action[i]).as_long()
        if j>=0:trace.append({"id":eligible[j].id,"time":m.eval(at[i]).as_long(),"qty":str(exact(m.eval(qty[i])))})
    balance,ledger=replay(eligible,initial,trace,horizon,facts,strict,prior,policies,policy_facts)
    assert all(balance.get(k,0)==exact(m.eval(final[k])) for k in assets)
    report.update(trace=trace,net=str(balance.get(cash,0)-initial.get(cash,0)),replay="MATCH",executable=False,
                  assumptions=sorted({r["id"] for r in trace if qualification(next(a for a in eligible if a.id==r["id"]),facts,policies,policy_facts)!="TRUE"}))
    selected={r["id"] for r in trace}
    report["selected_domains"]=sorted({domain_groups.get(a.id,a.domain) for a in eligible if a.id in selected})
    report["selected_source_hosts"]=sorted({g for a in eligible if a.id in selected for g in source_groups.get(a.id,())})
    assert len(report["selected_domains"])>=min_domains and len(report["selected_source_hosts"])>=min_sources
    if target:report["goal_delta"]=str(balance.get(target[0],0)-initial.get(target[0],0))
    return report

def stress(actions,initial,cash,trace,horizon,facts,scenarios):
    # Re-check same witness under explicitly enumerated alternate facts.
    # Not a universal guarantee; report exact counterexamples.
    findings=[]
    for name,alternate in scenarios.items():
        try:
            state,_=replay(actions,initial,trace,horizon,{**facts,**alternate},True)
            if state.get(cash,0)<=F(initial.get(cash,0)) or any(state.get(k,0)!=F(initial.get(k,0)) for k in set(state)|set(initial) if k!=cash):raise ValueError("cash closure")
            findings.append({"scenario":name,"status":"SURVIVES"})
        except ValueError as e:findings.append({"scenario":name,"status":"COUNTEREXAMPLE","reason":str(e)})
    return findings
