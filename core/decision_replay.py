"""Independently recompile stored decision IR and replay saved exact witnesses."""
import json
from fractions import Fraction as F
import z3
from core.db import digest
from core.decision import compile_ir,evidence_ids,parse,verify_evidence_binding

def replay_witness(ir,query,data):
    witness=data.get("witness")
    if not isinstance(witness,dict) or set(witness)!=set(ir["variables"]):raise ValueError("witness variables")
    values={}
    for k,kind in ir["variables"].items():
        raw=witness[k]
        if kind=="bool":
            if type(raw) is not bool:raise ValueError("witness bool")
            values[k]=raw
        else:
            if not isinstance(raw,str) or len(raw)>256:raise ValueError("witness numeric")
            value=F(raw)
            if kind=="int" and value.denominator!=1:raise ValueError("witness integer")
            values[k]=value
    if not all(parse(row["expr"],values,False) is True for row in ir["constraints"]):raise ValueError("witness violates constraint")
    objective=parse(ir["objective"],values,False)
    if type(objective) is bool or not isinstance(data.get("objective"),str) or F(data["objective"])!=objective:raise ValueError("objective mismatch")
    if (objective>0)!=(query=="positive"):raise ValueError("objective sign mismatch")
    if data.get("replay")!="MATCH":raise ValueError("missing replay receipt")

def validate_receipt(ir,ids,did,run,domain,query,rid,rr,status,data,*,allow_unknown=False):
    if (not isinstance(data,dict) or rid!=digest([did,query]) or rr!=run or
        data.get("decision_id")!=did or data.get("domain")!=domain or
        data.get("status")!=status or data.get("scope")!=ir["scope"] or
        data.get("missing")!=ir["missing"] or data.get("evidence")!=ids or
        data.get("executable_profit") is not False):
        raise ValueError("result identity/evidence mismatch")
    if ("evidence_binding" in ir or "ir_sha256" in data) and data.get("ir_sha256")!=digest(ir):
        raise ValueError("result IR binding mismatch")
    if status=="UNKNOWN" and allow_unknown and data.get("matched") is False:
        pass
    elif status not in ("SAT","UNSAT") or data.get("matched") is not True:
        raise ValueError("unresolved query")
    if status=="SAT":
        try:
            replay_witness(ir,query,data)
        except ZeroDivisionError as exc:
            raise ValueError("witness numeric") from exc
    elif any(data.get(k) is not None for k in ("witness","objective","replay")):
        raise ValueError("unexpected non-SAT witness")

def verify_one(c,did,run,domain,payload,h):
    ir=json.loads(payload)
    if digest(ir)!=h or ir.get("schema") not in (1, 2):raise ValueError("decision hash/schema")
    ids=evidence_ids(ir)
    verify_evidence_binding(c,ir,ids)
    if domain == "bank_richart" and ir["schema"] == 2:
        from core.campaign_ir import verify_source
        verify_source(c, ir)
    if ir.get("scope") not in ("HISTORICAL","CONDITIONAL","COST_REDUCTION","RANDOM_OBSERVATION") or not isinstance(ir.get("missing"),list) or not ir["missing"]:raise ValueError("scope/missing")
    rows=c.execute("""SELECT dr.query,s.id,s.run_id,s.status,s.model,s.details
        FROM decision_results dr JOIN solver_results s ON s.id=dr.result_id
        WHERE dr.decision_id=? ORDER BY dr.query""",(did,)).fetchall()
    if len(rows)!=2 or {r[0] for r in rows}!={"positive","nonpositive"}:raise ValueError("incomplete query pair")
    _,terms,obj=compile_ir(ir)
    outcomes={}
    for query,rid,rr,status,model,raw in rows:
        data=json.loads(raw)
        validate_receipt(ir,ids,did,run,domain,query,rid,rr,status,data)
        # Prove equivalence of the stored SMT and freshly compiled IR. Rechecking
        # SAT alone is insufficient: unrelated constraints can have the same status.
        original=z3.Solver();original.from_string(model)
        if not len(original.assertions()):raise ValueError("empty stored model")
        expected=z3.And(*terms,obj>0 if query=="positive" else obj<=0)
        stored=z3.And(*original.assertions())
        s=z3.Solver();s.set(timeout=10000);s.add(z3.Xor(expected,stored))
        equivalence=s.check()
        if equivalence!=z3.unsat:raise ValueError("stored SMT equivalence not proved")
        # Existing general model reload independently checks the stored status;
        # prove it again from the IR here, without relying on the stored query.
        s=z3.Solver();s.set(timeout=10000);s.add(expected)
        if str(s.check()).upper()!=status:raise ValueError("recompiled status mismatch")
        outcomes[query]=status
    return outcomes

def audit(c,run):
    tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('decision_ir','decision_results')")}
    if tables!={"decision_ir","decision_results"}:
        return {"status":"NO_MODEL","checked":0,"passed":0,"failed":0,"details":[]}
    checked=passed=bound=legacy=0;failures=[]
    for did,domain,payload,h in c.execute("SELECT id,domain,payload,sha256 FROM decision_ir WHERE run_id=? ORDER BY id",(run,)):
        checked+=1
        try:
            verify_one(c,did,run,domain,payload,h);passed+=1
            if "evidence_binding" in json.loads(payload):bound+=1
            else:legacy+=1
        except (ValueError,KeyError,TypeError,AttributeError,ZeroDivisionError,z3.Z3Exception) as exc:
            # Only stable error categories, no raw source or private path in logs.
            failures.append({"decision_id":did,"domain":domain,"error":type(exc).__name__,
                "reason":str(exc) if type(exc) is ValueError and str(exc) in (
                    "decision hash/schema","no evidence","invalid evidence","scope/missing","incomplete query pair",
                    "result identity/evidence mismatch","result IR binding mismatch","decision evidence binding mismatch","unresolved query","empty stored model",
                    "stored SMT equivalence not proved","recompiled status mismatch","witness variables",
                    "witness bool","witness numeric","witness integer","witness violates constraint",
                    "objective mismatch","objective sign mismatch","missing replay receipt","unexpected non-SAT witness") else "invalid_record"})
    return {"status":"PASS" if checked and not failures else ("FAILED" if failures else "NO_MODEL"),
        "checked":checked,"passed":passed,"failed":len(failures),"details":failures,
        "sqlite_evidence_binding":{"matched":bound,"legacy_unbound":legacy},
        "scope":"persisted decision IR and exact witness verification; not complete economic/legal acceptance"}
