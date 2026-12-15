"""Deterministic independently enumerated synthetic worlds.
The solver receives only the initial state, rules and goal; the oracle is separate.
These are generated regression cases, not external human-annotated acceptance.
"""
import random
from fractions import Fraction as F
from itertools import product
from core.planner import Action,Limit,plan

def make(seed):
    rng=random.Random(seed)
    length=rng.choice([2,3,4])
    keys=["cash"]+["r"+str(i) for i in range(length-1)]+["cash"]
    actions=[]
    for i in range(length):
        inp=rng.choice([1,2]);out=rng.choice([1,2,3])
        actions.append(Action(str(i),"domain"+str(i%3),("fixture",),{keys[i]:F(inp)},{keys[i+1]:F(out)},F(1),F(2),Limit(str(i),1,F(2)),lot=F(1),closes=0,
          fixed_inputs={"cash":F(1)} if rng.randrange(5)==0 else {},reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True))
    actions.append(Action("junk","noise",("fixture",),{"cash":F(1)},{"junk":F(1)},F(1),F(2),Limit("junk",1,F(2)),lot=F(1),closes=0,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True))
    rng.shuffle(actions)
    return actions,{"cash":F(rng.randint(2,8))},length

def oracle(actions,initial,steps):
    # Exhaustive DFS; no calls into the solver compiler or replay.
    def dfs(state,used,depth):
        if state.get("cash",0)>initial["cash"] and all(v==0 for k,v in state.items() if k!="cash"):return True
        if depth==steps:return False
        for a in actions:
            if a.id in used:continue
            for qty in (1,2):
                new=dict(state);ok=True
                for k in set(a.inputs)|set(a.fixed_inputs):
                    new[k]=new.get(k,0)-a.inputs.get(k,0)*qty-a.fixed_inputs.get(k,0)
                    if new[k]<0:ok=False;break
                if not ok:continue
                for k,v in a.outputs.items():new[k]=new.get(k,0)+v*qty
                if dfs(new,used|{a.id},depth+1):return True
        return False
    return dfs(dict(initial),set(),0)

def run_cases(n=100):
    positives=negatives=found=false_positive=unknown=0;errors=[]
    for seed in range(n):
        actions,initial,steps=make(seed)
        answer=oracle(actions,initial,steps)
        result=plan(actions,initial,"cash",steps,0,timeout=5000)
        actual=result["status"]
        positives+=answer;negatives+=not answer
        found+=answer and actual=="SAT"
        false_positive+=(not answer) and actual=="SAT"
        unknown+=actual=="UNKNOWN"
        if actual=="UNKNOWN" or (actual=="SAT")!=answer:errors.append({"seed":seed,"expected":answer,"actual":actual})
    return {"cases":n,"positive":positives,"negative":negatives,"found":found,"false_positive":false_positive,"unknown":unknown,"errors":errors,"scope":"generated cases, independent exhaustive oracle"}
