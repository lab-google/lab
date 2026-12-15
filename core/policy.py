"""Evidence-linked partial policy compiler. Unknown semantics never become approval."""
import re
import z3
from core.db import digest,canonical,now,evidence

def compile_predicate(ast, symbols):
    op=ast["op"]
    if op=="var":return symbols[ast["name"]]
    if op=="int":
        if type(ast["value"]) is not int:raise ValueError("expected integer")
        return z3.IntVal(ast["value"])
    if op=="bool":
        if type(ast["value"]) is not bool:raise ValueError("expected boolean")
        return z3.BoolVal(ast["value"])
    args=[compile_predicate(a,symbols) for a in ast["args"]]
    if op=="and":return z3.And(*args)
    if op=="or":return z3.Or(*args)
    if op=="not" and len(args)==1:return z3.Not(args[0])
    if len(args)!=2:raise ValueError("arity")
    a,b=args
    if op=="le":return a<=b
    if op=="ge":return a>=b
    if op=="eq":return a==b
    if op=="implies":return z3.Implies(a,b)
    raise ValueError("unsupported op")

def var(name):return {"op":"var","name":name}
def integer(value):return {"op":"int","value":value}
def op(name,*args):return {"op":name,"args":list(args)}

def extract_refund(text):
    # Narrow adapter. Preserve the exact original evidence spans, not guessed values.
    cap=re.search(r"每臺\s*減徵稅額\s*以\s*新臺幣\s*(二千|2,?000)\s*元為限",text)
    restriction=re.search(r"非供\s*銷售",text)
    returned=re.search(r"未\s*退貨或換貨",text)
    if not (cap and restriction and returned):return None
    # Only a necessary-condition fragment; do not assert full eligibility.
    return {
      "schema":1,"kind":"partial_necessary_conditions","status":"UNKNOWN",
      "evidence_spans":[{"start":m.start(),"end":m.end(),"text":m.group(0)} for m in (cap,restriction,returned)],
      "symbols":{"refund":"Int","resale":"Bool","returned":"Bool"},
      "predicate":op("and",op("ge",var("refund"),integer(0)),op("le",var("refund"),integer(2000)),op("not",var("resale")),op("not",var("returned"))),
      "missing":["full product eligibility","effective period and application deadline","actual amount and receipt","other applicable rules"],
      "executable":False}

def test_fragment(ir):
    symbols={k:(z3.Int(k) if v=="Int" else z3.Bool(k)) for k,v in ir["symbols"].items()}
    pred=compile_predicate(ir["predicate"],symbols)
    checks={}
    for k,bad in (("above_cap",symbols["refund"]>2000),("resale",symbols["resale"]),("returned",symbols["returned"])):
        s=z3.Solver();s.add(pred,bad);checks[k]=str(s.check()).upper()
    return checks

def extract_from_corpus(c,run):
    rows=c.execute("""SELECT l.id,l.latest_document_id,a.section_id,s.text,a.article_no
    FROM laws l JOIN law_articles a ON a.law_id=l.id AND a.document_id=l.latest_document_id
    JOIN document_sections s ON s.id=a.section_id
    WHERE l.name='貨物稅條例' AND l.status='LISTED'""").fetchall()
    count=0;results=[]
    for law_id,doc,sec,text,no in rows:
        ir=extract_refund(text)
        if ir is None:continue
        source_id=c.execute("SELECT source_id FROM documents WHERE id=?",(doc,)).fetchone()[0]
        ev=evidence(c,doc,"article:"+no,canonical(ir["evidence_spans"]),sec)
        rid=digest([doc,sec,"partial_refund"])
        if not c.execute("SELECT 1 FROM rules WHERE id=?",(rid,)).fetchone():
            c.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,?,?)",(rid,source_id,ev,"partial_policy",canonical(ir),"UNKNOWN",now(),None,None,None))
            for condition in ir["missing"]:
                c.execute("INSERT INTO rule_conditions(rule_id,predicate,status) VALUES(?,?,?)",(rid,condition,"UNKNOWN"))
            c.execute("INSERT INTO rule_restrictions(rule_id,kind,value) VALUES(?,?,?)",(rid,"partial_predicate",canonical(ir["predicate"])))
        checks=test_fragment(ir)
        c.execute("INSERT OR REPLACE INTO solver_results VALUES(?,?,?,?,?)",(digest([run,rid]),run,"PARTIAL_POLICY_TEST",canonical(ir),canonical(checks)))
        results.append({"article":no,"checks":checks,"status":"UNKNOWN","rule":rid});count+=1
    return {"status":"PARTIAL" if count else "NO_MATCH","compiled_fragments":count,"results":results,"limitation":"necessary-condition fragments only; no full statutory eligibility or cash claim"}
