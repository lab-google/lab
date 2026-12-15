"""Load persisted exact-rational Rule IR and SMT-LIB, rejecting invalid input."""
import json
from fractions import Fraction as F
import z3
from core.ir import Rule
from core.db import canonical

def market_rules(c,ids):
    out=[]
    for rid in ids:
        row=c.execute("""SELECT r.ir,r.status,e.id,d.system_to,r.system_to,s.status
          FROM rules r JOIN evidence e ON e.id=r.evidence_id
          JOIN documents d ON d.id=e.document_id JOIN sources s ON s.id=r.source_id
          WHERE r.id=? AND e.verified=1""",(rid,)).fetchone()
        if not row or row[3] is not None or row[4] is not None or row[5]!="FETCHED":
            raise ValueError("unusable market rule evidence/version")
        data=json.loads(row[0])
        if data["id"]!=rid or data["evidence"]!=row[2] or data["eligibility"]!=row[1]:
            raise ValueError("inconsistent rule")
        for name in ("inputs","outputs"):data[name]={k:F(v) for k,v in data[name].items()}
        for name in ("minimum","capacity"):data[name]=F(data[name])
        r=Rule(**data)
        effects={(role,res):F(amount) for role,res,amount in c.execute("SELECT role,resource_id,amount FROM rule_effects WHERE rule_id=?",(rid,))}
        expected={**{("INPUT",k):v for k,v in r.inputs.items()},**{("OUTPUT",k):v for k,v in r.outputs.items()}}
        if effects!=expected:raise ValueError("inconsistent rule effects")
        out.append(r)
    return out

def reload_solver_models(c,run):
    """Reparse stored SMT-LIB and re-check actual saved queries."""
    passed=failed=not_models=unknown=0;details=[]
    for rid,status,model,meta in c.execute("SELECT id,status,model,details FROM solver_results WHERE run_id=?",(run,)):
        if status=="NO_MODEL" or not model.strip() or status=="PARTIAL_POLICY_TEST":
            not_models+=1;continue
        try:
            if status=="UNKNOWN":
                unknown+=1;continue
            if status not in ("SAT","UNSAT"):raise ValueError("unexpected solver status")
            s=z3.Solver();s.set(timeout=10000);s.from_string(model)
            actual=str(s.check()).upper()
            if actual!=status:
                failed+=1;details.append({"id":rid,"expected":status,"actual":actual})
            else:passed+=1
        except Exception as exc:
            failed+=1;details.append({"id":rid,"error":type(exc).__name__})
    return {"status":"PASS" if passed and not failed and not unknown else "FAILED","reloaded":passed,"failed":failed,"unknown":unknown,"not_models":not_models,"details":details}
