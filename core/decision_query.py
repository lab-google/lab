"""Read-only persisted decision catalogue; no promotion to verified opportunity."""
import json,re
from core.db import digest
from core.review import current_evidence
from core.decision_replay import validate_receipt
from core.provenance_audit import is_http_url

LABELS={("SAT","SAT"):"INDETERMINATE",("UNSAT","SAT"):"NONPOSITIVE_WITHIN_SCOPE",
        ("SAT","UNSAT"):"POSITIVE_WITHIN_SCOPE",("UNSAT","UNSAT"):"INFEASIBLE"}

def exists(c,name):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())

def latest_run(c):
    row=c.execute("SELECT run_id FROM tasks WHERE kind='temporal_planner' ORDER BY created_at DESC,id DESC LIMIT 1").fetchone()
    return row[0] if row else None

def results(c,did,run,domain,ir):
    rows=c.execute("""SELECT dr.query,s.id,s.run_id,s.status,s.details
        FROM decision_results dr JOIN solver_results s ON s.id=dr.result_id
        WHERE dr.decision_id=? ORDER BY dr.query""",(did,)).fetchall()
    if len(rows)!=2 or {row[0] for row in rows}!={"positive","nonpositive"}:
        raise ValueError("incomplete query pair")
    ids=sorted({eid for constraint in ir["constraints"] for eid in constraint.get("evidence",[]) }|set(ir.get("objective_evidence",[])))
    out={}
    for query,rid,rr,status,details in rows:
        data=json.loads(details)
        validate_receipt(ir,ids,did,run,domain,query,rid,rr,status,data,allow_unknown=True)
        out[query]={"result_id":rid,"status":status,"witness":data.get("witness"),
                    "objective":data.get("objective"),"replay":data.get("replay")}
    return out

def decode(payload,h):
    ir=json.loads(payload)
    if digest(ir)!=h:raise ValueError("decision payload hash mismatch")
    return ir

def classification(checks):
    return LABELS.get(tuple(checks.get(k,{}).get("status") for k in ("positive","nonpositive")),"UNKNOWN")

def list_decisions(c,run=None,domain=None,limit=50,offset=0):
    if type(limit) is not int or type(offset) is not int or not 1<=limit<=100 or not 0<=offset<=100000:
        raise ValueError("decision pagination")
    run=latest_run(c) if run is None else run
    output={"run":run,"domain":domain,"total":0,"offset":offset,"decisions":[],
            "scope":"persisted bounded decisions, not verified executable profits"}
    if run is None or not exists(c,"decision_ir"):return output
    where="run_id=?";args=[run]
    if domain is not None:where+=" AND domain=?";args.append(domain)
    output["total"]=c.execute("SELECT count(*) FROM decision_ir WHERE "+where,args).fetchone()[0]
    for did,domain,payload,h,stamp in c.execute("SELECT id,domain,payload,sha256,created_at FROM decision_ir WHERE "+where+
            " ORDER BY domain,id LIMIT ? OFFSET ?",(*args,limit,offset)):
        try:
            ir=decode(payload,h);checks=results(c,did,run,domain,ir)
            item={"classification":classification(checks),"scope":ir["scope"],"missing":ir["missing"],
                  "results":{k:v["status"] for k,v in checks.items()}}
        except (ValueError,KeyError,TypeError):
            item={"classification":"INVALID_RECORD","scope":"unverified","missing":["stored model or result integrity"],"results":{}}
        output["decisions"].append({"decision_id":did,"domain":domain,"created_at":stamp,
            "executable_profit":False,**item})
    return output

def evidence_detail(c,eid):
    row=c.execute("""SELECT e.id,d.id,d.source_id,s.url,d.metadata,d.sha256,d.raw_sha256,
           d.fetched_at,e.locator,e.excerpt,ds.text FROM evidence e
           JOIN documents d ON d.id=e.document_id JOIN sources s ON s.id=d.source_id
           LEFT JOIN document_sections ds ON ds.id=e.section_id AND ds.document_id=d.id WHERE e.id=?""",(eid,)).fetchone()
    if row is None:return {"evidence_id":eid,"status":"MISSING"}
    eid,doc,sid,catalogue,metadata,h,raw,stamp,locator,excerpt,body=row
    meta=json.loads(metadata)
    url=meta.get("source_url") if isinstance(meta,dict) else None
    if is_http_url(url) and url!=catalogue:scope="document"
    elif is_http_url(catalogue):url,scope=catalogue,"catalogue"
    else:url,scope=None,"unavailable"
    current=current_evidence(c,eid)[0]
    return {"evidence_id":eid,"document_id":doc,"source_id":sid,"url":url,"url_scope":scope,
            "document_sha256":h,"raw_sha256":raw,"fetched_at":stamp,"locator":locator,
            "excerpt":excerpt,"section_text":body,"status":"CURRENT_SOURCE_RECORD" if current else "HISTORICAL_OR_UNAVAILABLE"}

def detail(c,did,evidence_limit=20,evidence_offset=0):
    if not isinstance(did,str) or not re.fullmatch(r"[0-9a-f]{64}",did) or type(evidence_limit) is not int or type(evidence_offset) is not int or not 1<=evidence_limit<=100 or not 0<=evidence_offset<=100000:
        raise ValueError("decision detail bounds")
    row=c.execute("SELECT run_id,domain,payload,sha256,created_at FROM decision_ir WHERE id=?",(did,)).fetchone() if exists(c,"decision_ir") else None
    if row is None:return {"decision_id":did,"status":"NOT_FOUND"}
    run,domain,payload,h,stamp=row
    ir=decode(payload,h)
    checks=results(c,did,run,domain,ir)
    ids=sorted({eid for constraint in ir["constraints"] for eid in constraint.get("evidence",[])}|set(ir.get("objective_evidence",[])))
    states={"current":0,"historical_or_missing":0}
    for eid in ids:
        states["current" if current_evidence(c,eid)[0] else "historical_or_missing"]+=1
    return {"decision_id":did,"run":run,"domain":domain,"created_at":stamp,"classification":classification(checks),
        "ir_sha256":h,"ir":ir,"results":checks,"evidence_count":len(ids),"evidence_states":states,
        "evidence_offset":evidence_offset,"evidence":[evidence_detail(c,eid) for eid in ids[evidence_offset:evidence_offset+evidence_limit]],
        "executable_profit":False,"scope":"stored decision and evidence versions; current source record is not live price or legal permission"}
