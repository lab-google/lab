"""Persist source-bound semantic predicate IR, never infer legal permission."""
import json
from fractions import Fraction as F
import z3
from core.db import canonical,digest,now
from core.ir import q

KIND="semantic_predicate_v1"

def normalized(candidate,text):
    from core.semantic_queue import validate
    original={k:v for k,v in candidate.items() if k not in ("offset","status","reviewed")}
    obj=validate(original,text)
    # Exact text anchors are separate from unknown factual meaning.
    def spans(items):
        out=[]
        for phrase in sorted(set(items)):
            if text.count(phrase)!=1:
                raise ValueError("ambiguous condition span")
            start=text.index(phrase)
            out.append({"text":phrase,"start":start,"end":start+len(phrase)})
        return out
    start=obj["offset"]
    return {"schema":1,"subject":obj["subject"],"effect":obj["effect"],
            "variable":obj["variable"],"comparison":obj["comparison"],
            "value":obj["value"],"unit":obj["unit"],
            "quote":{"text":obj["quote"],"start":start,"end":start+len(obj["quote"])},
            "conditions":spans(obj["conditions"]),"exceptions":spans(obj["exceptions"]),
            "applicability":"UNKNOWN","complete_exceptions":False,"reviewed":False}

def compile_ir(ir,namespace):
    applies=z3.Bool(namespace+"_scope")
    unknown_exception=z3.Bool(namespace+"_unresolved_exception")
    conditions=[z3.Bool(namespace+"_condition_"+str(i)) for i,_ in enumerate(ir["conditions"])]
    exceptions=[z3.Bool(namespace+"_exception_"+str(i)) for i,_ in enumerate(ir["exceptions"])]
    active=z3.And(applies,*conditions,z3.Not(z3.Or(unknown_exception,*exceptions)))
    if ir["effect"]=="bound":
        x=z3.Real(namespace+"_value");v=q(F(ir["value"]))
        pred={"le":x<=v,"ge":x>=v,"lt":x<v,"gt":x>v,"eq":x==v}[ir["comparison"]]
    elif ir["effect"] in ("require","deny"):
        x=z3.Bool(namespace+"_predicate");pred=x if ir["effect"]=="require" else z3.Not(x)
    else:raise ValueError("unsupported effect")
    return z3.Implies(active,pred),active,pred

def sync(c):
    # Close only superseded document versions. A temporary outage is not repeal.
    c.execute("""UPDATE rules SET system_to=? WHERE kind=? AND system_to IS NULL
        AND evidence_id IN (SELECT e.id FROM evidence e JOIN documents d ON d.id=e.document_id
        WHERE d.system_to IS NOT NULL)""",(now(),KIND))
    rows=c.execute("""SELECT p.id,p.payload,p.evidence_id,s.text,d.source_id,x.domain
        FROM semantic_candidates p JOIN document_sections s ON s.id=p.section_id
        JOIN documents d ON d.id=s.document_id JOIN sources x ON x.id=d.source_id
        JOIN evidence e ON e.id=p.evidence_id AND e.section_id=s.id AND e.document_id=d.id
        WHERE d.system_to IS NULL AND x.status='FETCHED' AND e.verified=1
        AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l
        WHERE l.latest_document_id=d.id AND l.status='LISTED')) ORDER BY p.id""").fetchall()
    out=[];rejected=0;created=0;domains={}
    for pid,raw,ev,text,sid,domain in rows:
        try:
            ir=normalized(json.loads(raw),text)
            rid=digest([KIND,pid,ir])
            old=c.execute("SELECT ir,status,system_to,evidence_id FROM rules WHERE id=?",(rid,)).fetchone()
            if old:
                if old!=(canonical(ir),"UNKNOWN",None,ev):raise ValueError("stored IR mismatch")
            else:
                c.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,?,?)",(rid,sid,ev,KIND,canonical(ir),"UNKNOWN",now(),None,None,None))
                c.execute("INSERT INTO rule_conditions(rule_id,predicate,status) VALUES(?,?,?)",(rid,"full applicability and unresolved exceptions","UNKNOWN"))
                for span in ir["conditions"]:
                    c.execute("INSERT INTO rule_conditions(rule_id,predicate,status) VALUES(?,?,?)",(rid,canonical(span),"UNKNOWN"))
                c.execute("INSERT INTO rule_restrictions(rule_id,kind,value) VALUES(?,?,?)",(rid,ir["effect"],canonical(ir)))
                created+=1
            # Reload the saved IR, not the object directly from the extractor.
            saved=json.loads(c.execute("SELECT ir FROM rules WHERE id=?",(rid,)).fetchone()[0])
            out.append((rid,saved,ev))
            domains[domain]=domains.get(domain,0)+1
        except (ValueError,KeyError,TypeError,ZeroDivisionError):
            rejected+=1
    return out,{"status":"PARTIAL_Z3" if out and not rejected else "INCOMPLETE",
                "candidate_count":len(rows),"stored_predicates":len(out),"new_predicates":created,
                "rejected":rejected,"by_domain":domains,
                "scope":"guarded source predicates; no full legal applicability or executable action inferred"}
