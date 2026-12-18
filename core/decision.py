"""Common evidence-backed decision IR with exact arithmetic and uncertainty.
SAT is a conditional witness; unknown cost is a variable, never a confirmed zero.
"""
import json,re
from fractions import Fraction as F
import z3
from core.db import canonical,digest,now
from core.ir import q,exact

DDL="""
CREATE TABLE IF NOT EXISTS decision_ir(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,domain TEXT NOT NULL,payload TEXT NOT NULL,sha256 TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decision_results(decision_id TEXT NOT NULL REFERENCES decision_ir(id),result_id TEXT NOT NULL REFERENCES solver_results(id),query TEXT NOT NULL,PRIMARY KEY(decision_id,query));
"""
def V(name):return {"op":"var","name":name}
def N(value):return {"op":"num","value":str(F(value))}
def O(op,*args):return {"op":op,"args":list(args)}
def S(factor,x):return {"op":"scale","factor":str(F(factor)),"arg":x}
def C(expr,evidence=(),assumption=None):return {"expr":expr,"evidence":list(evidence),"assumption":assumption}

def parse(node,env,symbolic,depth=0):
    if depth>16 or not isinstance(node,dict):raise ValueError("AST depth/type")
    op=node.get("op")
    if op == "integer":
        v = node["value"]
        if type(v) is not int:
            raise ValueError("integer literal")
        return z3.IntVal(v) if symbolic else F(v)
    if op == "rounded":
        n, d = node["n"], node["d"]
        if any(type(k) is not int or k <= 0 for k in (n, d)) or node["mode"] not in ("half_up", "floor"):
            raise ValueError("rounding")
        x = parse(node["arg"], env, symbolic, depth + 1)
        if symbolic:
            if not z3.is_int(x):
                raise ValueError("rounding requires integer")
            return (2 * n * x + (d if node["mode"] == "half_up" else 0)) / (2 * d)
        v = F(x) * F(n, d)
        return F((v + (F(1, 2) if node["mode"] == "half_up" else 0)) // 1)
    if op=="var":
        if set(node)!={"op","name"}:raise ValueError("variable schema")
        return env[node["name"]]
    if op=="num":
        if set(node)!={"op","value"} or not isinstance(node["value"],str):raise ValueError("numeric schema")
        v=F(node["value"])
        return q(v) if symbolic else v
    if op=="bool":
        if set(node)!={"op","value"} or type(node["value"]) is not bool:raise ValueError("bool schema")
        return z3.BoolVal(node["value"]) if symbolic else node["value"]
    if op=="scale":
        if set(node)!={"op","factor","arg"} or not isinstance(node["factor"],str):raise ValueError("scale schema")
        v=F(node["factor"]);a=parse(node["arg"],env,symbolic,depth+1)
        return (q(v) if symbolic else v)*a
    if set(node)!={"op","args"} or not isinstance(node["args"],list) or not 1<=len(node["args"])<=512:raise ValueError("arity")
    xs=[parse(x,env,symbolic,depth+1) for x in node["args"]]
    if op=="add":return z3.Sum(xs) if symbolic else sum(xs,F(0))
    if op in ("and","or"):return (z3.And(*xs) if op=="and" else z3.Or(*xs)) if symbolic else (all(xs) if op=="and" else any(xs))
    if op=="not" and len(xs)==1:return z3.Not(xs[0]) if symbolic else not xs[0]
    if op=="if" and len(xs)==3:return z3.If(*xs) if symbolic else (xs[1] if xs[0] else xs[2])
    if len(xs)!=2:raise ValueError("binary arity")
    a,b=xs
    if op=="min":return z3.If(a<=b,a,b) if symbolic else min(a,b)
    if op=="sub":return a-b
    if op=="le":return a<=b
    if op=="ge":return a>=b
    if op=="lt":return a<b
    if op=="gt":return a>b
    if op=="eq":return a==b
    if op=="implies":return z3.Implies(a,b) if symbolic else (not a or b)
    raise ValueError("unsupported op")

def compile_ir(ir):
    if not isinstance(ir.get("variables"),dict) or len(ir["variables"])>500:raise ValueError("variables")
    if ir.get("schema") == 2:
        from core.typed_rules import validate
        validate(ir)
    env={}
    for name,kind in ir["variables"].items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}",name) or kind not in ("real","int","bool"):raise ValueError("variable")
        env[name]={"real":z3.Real,"int":z3.Int,"bool":z3.Bool}[kind](name)
    terms=[]
    for row in ir["constraints"]:
        if not row.get("evidence") and not row.get("assumption"):raise ValueError("unattributed constraint")
        x=parse(row["expr"],env,True)
        if not z3.is_bool(x):raise ValueError("constraint not boolean")
        terms.append(x)
    obj=parse(ir["objective"],env,True)
    if not z3.is_arith(obj):raise ValueError("objective not numeric")
    return env,terms,obj

def evidence_ids(ir):
    return sorted({eid for row in ir["constraints"] for eid in row.get("evidence", [])}
                  | set(ir.get("objective_evidence", [])))


def evidence_set(c, ids):
    """Bind immutable SQLite evidence and document identity, not mutable live status."""
    rows = []
    # Never return source excerpts or URLs in the cryptographic receipt.
    for eid in ids:
        row = c.execute("""SELECT e.id,e.verified,e.locator,e.excerpt,e.section_id,d.id,
            d.source_id,d.external_id,d.sha256,d.raw_sha256,d.fetched_at,d.metadata,
            ds.locator,ds.text
            FROM evidence e JOIN documents d ON d.id=e.document_id
            LEFT JOIN document_sections ds ON ds.id=e.section_id AND ds.document_id=d.id
            WHERE e.id=? AND (e.section_id IS NULL OR ds.id IS NOT NULL)""", (eid,)).fetchone()
        if not row or row[1] != 1:
            raise ValueError("invalid evidence")
        rows.append(digest(row))
    return {"schema": 1, "count": len(rows), "sha256": digest(rows)}


def verify_evidence_binding(c, ir, ids):
    if not ids:
        raise ValueError("no evidence")
    actual = evidence_set(c, ids)
    if "evidence_binding" not in ir:
        return "LEGACY_UNBOUND"
    # Canonical equality rejects booleans substituted for numeric fields.
    if canonical(ir["evidence_binding"]) != canonical(actual):
        raise ValueError("decision evidence binding mismatch")
    return "MATCH"


def analyze(c,run,domain,key,ir):
    c.execute(DDL.split(";")[0]) # idempotent; avoids implicit transaction commit
    c.execute(DDL.split(";")[1])
    if ir.get("scope") not in ("HISTORICAL","CONDITIONAL","COST_REDUCTION","RANDOM_OBSERVATION"):raise ValueError("scope")
    if not isinstance(ir.get("missing"),list) or not ir["missing"]:raise ValueError("unverified model needs explicit missing fields")
    ids=evidence_ids(ir)
    if not ids:raise ValueError("no evidence")
    if "evidence_binding" in ir:raise ValueError("evidence binding is generated from source records")
    ir={**ir,"evidence_binding":evidence_set(c,ids)}
    payload=canonical(ir);did=digest([run,domain,key,payload])
    c.execute("INSERT OR IGNORE INTO decision_ir VALUES(?,?,?,?,?,?)",(did,run,domain,payload,digest(ir),now()))
    # Re-load persisted data before compiling, checking the exact hash.
    saved,h=c.execute("SELECT payload,sha256 FROM decision_ir WHERE id=?",(did,)).fetchone()
    ir=json.loads(saved)
    if digest(ir)!=h:raise ValueError("decision hash")
    env,terms,obj=compile_ir(ir);checks=[]
    for label,predicate in (("positive",obj>0),("nonpositive",obj<=0)):
        s=z3.Solver();s.set(timeout=10000);s.add(*terms,predicate)
        r=s.check();status=str(r).upper()
        out={"domain":domain,"name":str(key)+":"+label,"status":status,"scope":ir["scope"],"evidence":ids,
             "missing":ir["missing"],"decision_id":did,"ir_sha256":h,"executable_profit":False,"matched":status in ("SAT","UNSAT")}
        if r==z3.sat:
            m=s.model();values={}
            for name,v in env.items():
                x=m.eval(v,model_completion=True)
                values[name]=z3.is_true(x) if z3.is_bool(x) else F(x.as_long()) if z3.is_int_value(x) else exact(x)
            if not all(parse(row["expr"],values,False) is True for row in ir["constraints"]):raise ValueError("independent constraint replay failed")
            val=parse(ir["objective"],values,False)
            if (val>0)!=(label=="positive"):raise ValueError("independent objective replay failed")
            out.update(witness={k:v if type(v) is bool else str(v) for k,v in values.items()},objective=str(val),replay="MATCH")
        elif r==z3.unknown:out["reason"]=s.reason_unknown()
        rid=digest([did,label])
        c.execute("INSERT OR REPLACE INTO solver_results VALUES(?,?,?,?,?)",(rid,run,status,s.sexpr(),canonical(out)))
        c.execute("INSERT OR REPLACE INTO decision_results VALUES(?,?,?)",(did,rid,label));checks.append(out)
    statuses=[x["status"] for x in checks]
    classification={("SAT","SAT"):"INDETERMINATE",("UNSAT","SAT"):"NONPOSITIVE_WITHIN_SCOPE",("SAT","UNSAT"):"POSITIVE_WITHIN_SCOPE",("UNSAT","UNSAT"):"INFEASIBLE"}.get(tuple(statuses),"UNKNOWN")
    return {"decision_id":did,"classification":classification,"checks":checks,"confirmed":False}

def profit_ir(*,variables,constraints,objective,evidence,scope,missing):
    return {"schema":1,"variables":variables,"constraints":constraints,"objective":objective,"objective_evidence":list(evidence),"scope":scope,"missing":list(missing)}
