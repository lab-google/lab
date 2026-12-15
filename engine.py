"""Bounded resource-transition research. Exact rationals; no order execution."""
from dataclasses import dataclass
from fractions import Fraction as F
from collections import defaultdict
from itertools import product
import z3

def rational(x):
    return F(str(x))

def q(x):
    x=F(x)
    return z3.RealVal(f"{x.numerator}/{x.denominator}")

def value(m,x):
    v=m.eval(x,model_completion=True)
    return F(v.numerator_as_long(),v.denominator_as_long())

@dataclass(frozen=True)
class Edge:
    id: str
    src: str
    dst: str
    rate: F
    capacity: F
    evidence: str
    fee: F | None = None
    minimum: F = F(0)
    max_uses: int | None = None
    eligible: bool | None = None
    fixed_out: F = F(0)
    lot_in: F | None = None
    lot_out: F | None = None

    def __post_init__(self):
        if not self.id or self.src==self.dst or self.rate<=0 or self.capacity<=0 or self.minimum<0 or self.fixed_out<0:
            raise ValueError("invalid transition")
        if self.fee is not None and not 0<=self.fee<1:
            raise ValueError("invalid fee")
        if any(lot is not None and lot<=0 for lot in (self.lot_in,self.lot_out)):
            raise ValueError("invalid lot")
        if self.max_uses is not None and self.max_uses<0:
            raise ValueError("invalid use limit")

    def factor(self, mode):
        return self.rate if mode=="gross" else self.rate*(1-self.fee)

def enumerate_paths(edges,start,depth,limit=200000):
    """Complete simple cycles in the stated depth unless budget reached."""
    adj=defaultdict(list)
    for e in edges:
        adj[e.src].append(e)
    paths=[]; expanded=0; truncated=False
    def visit(node,seen,path,factor):
        nonlocal expanded,truncated
        if truncated or len(path)==depth:
            return
        for e in adj[node]:
            expanded+=1
            if expanded>limit:
                truncated=True; return
            if e.dst==start:
                if path:
                    paths.append((factor*e.rate,tuple(path+[e])))
            elif e.dst not in seen and len(path)+1<depth:
                visit(e.dst,seen|{e.dst},path+[e],factor*e.rate)
            if truncated:
                return
    visit(start,{start},[],F(1))
    return paths,expanded,truncated

def simulate(edges,initial,rounds,mode):
    """Independent replay; same snapshot capacities consumed across rounds."""
    x=F(initial); totals=defaultdict(F); uses=defaultdict(int); rows=[]
    start=edges[0].src
    for r in range(rounds):
        node=start; a=x
        for e in edges:
            if e.src!=node or e.eligible is False or (mode=="strict" and (e.eligible is not True or e.fee is None)):
                raise ValueError("eligibility or disconnected path")
            totals[e.id]+=a; uses[e.id]+=1
            if a<e.minimum or totals[e.id]>e.capacity or (e.max_uses is not None and uses[e.id]>e.max_uses):
                raise ValueError("capacity, minimum or use count")
            if mode!="gross" and ((e.lot_in and (a/e.lot_in).denominator!=1) or
                                   (e.lot_out and (a*e.rate/e.lot_out).denominator!=1)):
                raise ValueError("lot precision")
            b=a*e.factor(mode)- (F(0) if mode=="gross" else e.fixed_out)
            if b<=0:
                raise ValueError("negative output")
            rows.append(dict(round=r+1,edge=e.id,input=str(a),output=str(b),evidence=e.evidence))
            node,a=e.dst,b
        if node!=start or a<=x:
            raise ValueError("cycle not positive")
        # Withdraw the increment; restore the same starting principal for next round.
    return rows,a-x

def solve(edges,start,steps,rounds=2,budget=F(10000),minimum=F(1),mode="gross",timeout=5000,cash_cost=F(0)):
    """Z3 jointly chooses actions, asset states and amount, not a precomputed payout list."""
    if mode not in ("gross","fee","strict"):
        raise ValueError("bad mode")
    edges=[e for e in edges if e.eligible is not False and
           (mode=="gross" or e.fee is not None) and
           (mode!="strict" or e.eligible is True)]
    if not edges:
        return {"status":"NO_MODEL","mode":mode}
    if len({e.id for e in edges})!=len(edges):
        raise ValueError("duplicate rule IDs")
    assets=sorted({e.src for e in edges}|{e.dst for e in edges}|{start})
    ids={a:i for i,a in enumerate(assets)}
    s=z3.Solver(); s.set(timeout=timeout)
    a=[z3.Int(f"action_{t}") for t in range(steps)]
    v=[z3.Int(f"resource_{t}") for t in range(steps+1)]
    x=[z3.Real(f"amount_{t}") for t in range(steps+1)]
    s.add(v[0]==ids[start],v[-1]==ids[start],x[0]>=q(minimum),x[0]<=q(budget))
    s.add(rounds*(x[-1]-x[0])>q(cash_cost))
    s.add(*[u>0 for u in x])
    s.add(z3.Distinct(*v[:-1]))
    for t in range(steps):
        s.add(z3.Or(*[
            z3.And(a[t]==i,v[t]==ids[e.src],v[t+1]==ids[e.dst],
                   x[t]>=q(e.minimum),x[t+1]==x[t]*q(e.factor(mode))-
                   q(0 if mode=="gross" else e.fixed_out),
                   z3.IsInt(x[t]/q(e.lot_in)) if mode!="gross" and e.lot_in else z3.BoolVal(True),
                   z3.IsInt(x[t]*q(e.rate)/q(e.lot_out)) if mode!="gross" and e.lot_out else z3.BoolVal(True))
            for i,e in enumerate(edges)]))
    for i,e in enumerate(edges):
        s.add(rounds*z3.Sum(*[z3.If(a[t]==i,x[t],q(0)) for t in range(steps)])<=q(e.capacity))
        if e.max_uses is not None:
            s.add(rounds*z3.Sum(*[z3.If(a[t]==i,1,0) for t in range(steps)])<=e.max_uses)
    r=s.check()
    if r!=z3.sat:
        return {"status":str(r).upper(),"mode":mode,
                "reason":s.reason_unknown() if r==z3.unknown else None}
    m=s.model(); route=[edges[m.eval(t).as_long()] for t in a]
    principal=value(m,x[0]); gain=value(m,x[-1])-principal
    rows,verified=simulate(route,principal,rounds,mode)
    if verified!=gain:
        raise AssertionError("independent replay mismatch")
    return dict(status="SAT",mode=mode,principal=str(principal),gain_per_round=str(gain),
                total_snapshot_gain=str(gain*rounds),cash_cost=str(cash_cost),
                after_specified_cash_cost=str(gain*rounds-cash_cost),rounds=rounds,steps=steps,
                route=[e.id for e in route],trace=rows,replay="MATCH",
                executable=False,scope="finite snapshot; fee mode uses known lots, exact conversion without dust; external facts not verified")

def assess(edges,start,depth=4):
    paths,expanded,truncated=enumerate_paths(edges,start,depth)
    ordered=sorted(paths,key=lambda p:p[0],reverse=True)
    positives=[p for p in ordered if p[0]>1]
    out=dict(start=start,edges=len(edges),simple_cycles=len(paths),expanded=expanded,
             truncated=truncated,gross_positive_cycles=len(positives),
             best_gross_factor=str(ordered[0][0]) if ordered else None,
             best_gross_percent=float((ordered[0][0]-1)*100) if ordered else None,
             checked=[],confirmed=0)
    if not ordered:
        return out
    # Safe gross screen for nonnegative costs. For diagnostic negative cases,
    # still invoke Z3 on the best observed bounded subset.
    for k in range(2,depth+1):
        group=[p for p in positives if len(p[1])==k]
        if not group:
            group=[p for p in ordered if len(p[1])==k][:3]
        if not group:
            continue
        subset={e.id:e for _,path in group for e in path}
        # Bound symbolic complexity; if cut, never report complete SMT coverage.
        limited=len(subset)>100
        if limited:
            subset={e.id:e for _,path in group[:12] for e in path}
        for mode in ("gross","fee","strict"):
            if mode=="fee" and not any(e.fee is not None for e in subset.values()):
                continue
            result=solve(list(subset.values()),start,k,mode=mode)
            result.update(steps=k,rule_count=len(subset),subset_limited=limited,
                          candidate_paths=len(group))
            out["checked"].append(result)
    out["status"]="UNKNOWN" if positives or truncated else "NO_POSITIVE_SIMPLE_CYCLE_IN_OBSERVED_SCOPE"
    return out
