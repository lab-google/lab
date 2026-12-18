"""Independent review input, tied to immutable action/evidence versions.

An optional private manifest can certify the completeness of an explicitly scoped
rule. It cannot certify personal facts or actual market execution. Automatic
candidate discovery never depends on a review manifest and cannot self-approve.
"""
import json,re
from datetime import datetime,timezone
from pathlib import Path
from core.db import digest,canonical,now

REQUIRED=("eligibility","legal_and_contract_scope","exceptions","full_costs","validity","settlement","capacity","resource_identity")
DDL="""
CREATE TABLE IF NOT EXISTS action_reviews(id TEXT PRIMARY KEY,action_id TEXT NOT NULL REFERENCES action_ir(id),action_hash TEXT NOT NULL,payload TEXT NOT NULL,reviewed_at TEXT NOT NULL,valid_until TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS action_review_action ON action_reviews(action_id,valid_until);
CREATE TABLE IF NOT EXISTS policy_bindings(id TEXT PRIMARY KEY,action_id TEXT NOT NULL REFERENCES action_ir(id),evidence_id TEXT NOT NULL REFERENCES evidence(id),payload TEXT NOT NULL,review_id TEXT REFERENCES action_reviews(id));
CREATE TABLE IF NOT EXISTS run_action_set(run_id TEXT NOT NULL,action_id TEXT NOT NULL REFERENCES action_ir(id),PRIMARY KEY(run_id,action_id));
CREATE TABLE IF NOT EXISTS query_context(result_id TEXT PRIMARY KEY REFERENCES solver_results(id),context_hash TEXT NOT NULL,payload TEXT NOT NULL);
"""
def instant(value):
    if not isinstance(value,str):raise ValueError("timestamp")
    d=datetime.fromisoformat(value.replace("Z","+00:00"))
    if d.tzinfo is None:raise ValueError("timezone required")
    return d.astimezone(timezone.utc)

def timestamp_issue(value,at):
    """User-independent observation time, separate from legal validity."""
    try:
        observed=instant(value)
        if at.utcoffset() is None:raise ValueError("timezone required")
        return "FUTURE" if observed>at else None
    except (AttributeError,TypeError,ValueError,OverflowError):
        return "UNVERIFIED"


def current_evidence(c,eid,at=None):
    at=at or datetime.now(timezone.utc)

    row=c.execute("""SELECT e.verified,d.system_to,s.status,d.sha256,e.section_id,e.excerpt,ds.text,d.fetched_at
    FROM evidence e JOIN documents d ON d.id=e.document_id JOIN sources s ON s.id=d.source_id
    LEFT JOIN document_sections ds ON ds.id=e.section_id AND ds.document_id=d.id WHERE e.id=?""",(eid,)).fetchone()
    return bool(row and row[0]==1 and row[1] is None and row[2]=="FETCHED" and timestamp_issue(row[7],at) is None and (row[4] is None or row[6] is not None) and not c.execute("""SELECT 1 FROM evidence e JOIN documents d ON d.id=e.document_id
        WHERE e.id=? AND d.source_id IN ('law','order') AND NOT EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED')""",(eid,)).fetchone()),row

def validate_review(c,obj,at=None):
    at=at or datetime.now(timezone.utc)
    keys={"action_id","action_hash","reviewer","reviewed_at","valid_until","obligations","policy_ids"}
    if not isinstance(obj,dict) or set(obj)!=keys:raise ValueError("review schema")
    if not isinstance(obj["reviewer"],str) or not obj["reviewer"].strip():raise ValueError("reviewer")
    a=c.execute("""SELECT a.payload,a.version_hash,a.created_at,r.system_from FROM action_ir a
        JOIN rules r ON r.id=a.source_rule_id WHERE a.id=?""",(obj["action_id"],)).fetchone()
    if not a or obj["action_hash"]!=a[1] or digest(json.loads(a[0]))!=a[1]:raise ValueError("action version")
    start,end=instant(obj["reviewed_at"]),instant(obj["valid_until"])
    if not start<=at<=end:raise ValueError("review validity")
    if any(timestamp_issue(value,start) for value in a[2:]):raise ValueError("action version not yet recorded by review")
    if not isinstance(obj["obligations"],dict) or set(obj["obligations"])!=set(REQUIRED):raise ValueError("incomplete obligations")
    action=json.loads(a[0])
    all_evidence=set(action["evidence"])
    for k,proof in obj["obligations"].items():
        if not isinstance(proof,dict) or set(proof)!={"status","evidence","basis"} or proof["status"]!="VERIFIED":raise ValueError("unverified obligation")
        if not isinstance(proof["basis"],str) or not proof["basis"].strip():raise ValueError("missing review basis")
        if not isinstance(proof["evidence"],list) or not proof["evidence"]:raise ValueError("missing evidence")
        for entry in proof["evidence"]:
            if not isinstance(entry,dict) or set(entry)!={"id","document_sha256","quote"}:raise ValueError("proof shape")
            good,row=current_evidence(c,entry["id"],start)
            quote=entry["quote"]
            if not good or row[3]!=entry["document_sha256"] or not isinstance(quote,str) or not quote or row[6] is None or quote not in row[6]:raise ValueError("source version/span invalid")
            all_evidence.add(entry["id"])
    if not isinstance(obj["policy_ids"],list) or len(set(obj["policy_ids"]))!=len(obj["policy_ids"]):raise ValueError("policy IDs")
    registered={r[0] for r in c.execute("SELECT id FROM policy_bindings WHERE action_id=?",(obj["action_id"],))}
    if set(obj["policy_ids"])!=registered:raise ValueError("review must cover all registered policies")
    if not all(current_evidence(c,e,start)[0] for e in all_evidence):raise ValueError("stale evidence")
    from core.references import evidence_dependencies
    # Even an independent review cannot silently omit an identified cited provision.
    # This is a necessary review-completeness check, not legal interpretation.
    deps=evidence_dependencies(c,all_evidence)
    if deps["unresolved"] or deps["truncated"] or deps["stale_sections"]:
        raise ValueError("incomplete statutory citation context")
    if deps["required_sections"]:
        raise ValueError("review does not cover cited statutory sections")
    return True

def validate_stored_review(c,review_id,action_id,at=None):
    """Validate the same review receipt at import, resolution and certification boundaries."""
    row=c.execute("""SELECT action_id,action_hash,payload,reviewed_at,valid_until
        FROM action_reviews WHERE id=? AND action_id=?""",(review_id,action_id)).fetchone()
    if row is None:raise ValueError("review not bound to action")
    obj=json.loads(row[2])
    if (not isinstance(obj,dict) or digest(obj)!=review_id or
        any(obj.get(key)!=value for key,value in zip(("action_id","action_hash","reviewed_at","valid_until"),
            (row[0],row[1],row[3],row[4])))):
        raise ValueError("review receipt integrity")
    return validate_review(c,obj,at)

def bind(c,action_id,eid,p):
    from core.semantics import evaluate
    if not isinstance(p,dict) or p.get("effect") not in ("deny","require") or not p.get("id"):raise ValueError("policy")
    if not c.execute("SELECT 1 FROM action_ir WHERE id=?",(action_id,)).fetchone() or not current_evidence(c,eid)[0]:raise ValueError("unknown action/evidence")
    # Validation of tree structure with all facts absent. Scope is explicit.
    evaluate(p["when"],{})
    for x in p.get("exceptions",[]):evaluate(x,{})
    if p["effect"]=="require":evaluate(p["predicate"],{})
    body={**p,"applies_to":[action_id],"evidence":[eid],"reviewed":False}
    rid=digest([action_id,eid,body]);body["id"]=rid
    c.execute("INSERT OR IGNORE INTO policy_bindings VALUES(?,?,?,?,NULL)",(rid,action_id,eid,canonical(body)))
    return rid

def import_manifest(c,path):
    # Private, explicit operator input only; never fetch review files from a public URL.
    data=json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data,dict) or set(data)!={"policies","reviews"}:raise ValueError("manifest")
    for x in data["policies"]:bind(c,x["action_id"],x["evidence_id"],x["policy"])
    n=0
    for obj in data["reviews"]:
        validate_review(c,obj);rid=digest(obj)
        c.execute("INSERT OR IGNORE INTO action_reviews VALUES(?,?,?,?,?,?)",(rid,obj["action_id"],obj["action_hash"],canonical(obj),obj["reviewed_at"],obj["valid_until"]))
        for pid in obj["policy_ids"]:c.execute("UPDATE policy_bindings SET review_id=? WHERE id=?",(rid,pid))
        n+=1
    return n

def resolve(c,actions,at=None):
    from dataclasses import replace
    at=at or datetime.now(timezone.utc)
    result=[];policies=[];proofs={}
    for a in actions:
        valid=None
        for rid, in c.execute("SELECT id FROM action_reviews WHERE action_id=? ORDER BY reviewed_at DESC,id",(a.id,)):
            try:
                validate_stored_review(c,rid,a.id,at)
                valid=rid;break
            except (ValueError,KeyError,TypeError):continue
        if valid:
            a=replace(a,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True)
            proofs[a.id]=valid
        for pid,eid,raw,rid in c.execute("SELECT id,evidence_id,payload,review_id FROM policy_bindings WHERE action_id=?",(a.id,)):
            p=json.loads(raw)
            evidenced=current_evidence(c,eid,at)[0]
            p["reviewed"]=bool(valid and rid==valid and evidenced)
            if not evidenced:
                p={"id":pid,"applies_to":[a.id],"effect":"require","when":{"op":"const","value":True},"predicate":{"op":"fact","name":"current_policy_"+pid[:12]},"exceptions":[],"evidence":[eid],"reviewed":False}
            policies.append(p)
        result.append(a)
    return result,policies,proofs

def context_hash(c,ids,at=None):
    at=at or datetime.now(timezone.utc)
    values=[]
    for aid in sorted(ids):
        a=c.execute("SELECT version_hash FROM action_ir WHERE id=?",(aid,)).fetchone()
        rows=c.execute("SELECT id,review_id,payload FROM policy_bindings WHERE action_id=? ORDER BY id",(aid,)).fetchall()
        reviews=c.execute("SELECT id,valid_until FROM action_reviews WHERE action_id=? ORDER BY id",(aid,)).fetchall()
        valid=[]
        for rid, in c.execute("SELECT id FROM action_reviews WHERE action_id=?",(aid,)):
            try:validate_stored_review(c,rid,aid,at);valid.append(rid)
            except (ValueError,KeyError,TypeError):pass
        from core.references import evidence_dependencies
        payload=c.execute("SELECT payload FROM action_ir WHERE id=?",(aid,)).fetchone()
        ids=set(json.loads(payload[0]).get("evidence",[])) if payload else set()
        ids.update(r[0] for r in c.execute("SELECT evidence_id FROM policy_bindings WHERE action_id=?",(aid,)))
        for raw, in c.execute("SELECT payload FROM action_reviews WHERE action_id=? ORDER BY id",(aid,)):
            obj=json.loads(raw)
            ids.update(e["id"] for proof in obj.get("obligations",{}).values() for e in proof.get("evidence",[]) if isinstance(e,dict) and "id" in e)
        dependency_hash=evidence_dependencies(c,ids)["hash"]
        values.append([aid,a[0] if a else None,rows,reviews,sorted(valid),dependency_hash])
    return digest(values)
