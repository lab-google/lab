"""Generic source-linked action IR registration, no automatically asserted review."""
import json
from datetime import datetime,timezone
from core.db import canonical,digest,now
from core.action_store import load,init

def register(c,source_rule_id,payload):
    if not isinstance(payload,dict) or payload.get("id")!=source_rule_id:raise ValueError("action id mismatch")
    row=c.execute("""SELECT r.evidence_id,r.status,r.system_to,d.system_to,e.verified,s.status
    FROM rules r JOIN evidence e ON e.id=r.evidence_id JOIN documents d ON d.id=e.document_id
    JOIN sources s ON s.id=r.source_id WHERE r.id=?""",(source_rule_id,)).fetchone()
    if not row or row[2] is not None or row[3] is not None or row[4]!=1 or row[5]!="FETCHED":
        raise ValueError("source rule is not current verified evidence")
    ids=payload.get("evidence",[])
    if row[0] not in ids:raise ValueError("missing primary evidence")
    for ev in ids:
        x=c.execute("""SELECT e.verified,d.system_to,s.status FROM evidence e JOIN documents d ON d.id=e.document_id
        JOIN sources s ON s.id=d.source_id WHERE e.id=?""",(ev,)).fetchone()
        if not x or x[0]!=1 or x[1] is not None or x[2]!="FETCHED":raise ValueError("invalid evidence dependency")
    if any(payload.get(k,False) for k in ("reviewed","costs_known","exceptions_resolved","validity_known")):
        # A collector's claim is insufficient. This project has no independently
        # signed/reviewed strict rule source yet. Fail closed.
        raise ValueError("strict review requires independent approval record")
    h=digest(payload)
    previous=c.execute("SELECT version_hash FROM action_ir WHERE id=?",(source_rule_id,)).fetchone()
    if previous and previous[0]!=h:raise ValueError("immutable action version mismatch")
    c.execute("INSERT OR IGNORE INTO action_ir VALUES(?,?,?,?,?)",(source_rule_id,source_rule_id,canonical(payload),h,now()))
    load(c,[source_rule_id]) # Validate exact types and action bounds before commit.
    return source_rule_id
