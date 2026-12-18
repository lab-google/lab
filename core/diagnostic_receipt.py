"""Replay integrity for evidence-linked diagnostics, not source authority or legal applicability."""
import json
from core.db import canonical,digest
from core.decision import evidence_set

PREFIX="diag1:"
FIELD="diagnostic_receipt"

def identity(run,claim):
    return PREFIX+digest([run,claim["domain"],claim["name"]])

def envelope(c,run,claim,smt):
    ids=claim["evidence"]
    if not isinstance(ids,list) or any(not isinstance(i,str) for i in ids):
        raise ValueError("invalid_evidence_list")
    binding=evidence_set(c,sorted(set(ids)))
    # Use exact SMT bytes (not a SAT/UNSAT label), source data & the full result, including scope.
    return {"version":1,"smt_sha256":digest(smt.encode("utf-8")),
            "claim_sha256":digest([run,claim]),"evidence_binding":binding}

def verify(c,rid,run,status,smt):
    stored=c.execute("SELECT details FROM solver_results WHERE id=? AND run_id=?",(rid,run)).fetchone()
    if not stored:raise ValueError("missing_diagnostic")
    try:claim=json.loads(stored[0])
    except (TypeError,ValueError):raise ValueError("invalid_diagnostic_details") from None
    if not isinstance(claim,dict):raise ValueError("invalid_diagnostic_details")
    original=claim.pop(FIELD,None)
    if not isinstance(original,dict) or not isinstance(smt,str):
        raise ValueError("missing_diagnostic_binding")
    if (rid!=identity(run,claim) or status!=claim.get("status") or
            claim.get("matched") is not (status==claim.get("expected"))):
        raise ValueError("diagnostic_identity_mismatch")
    actual=envelope(c,run,claim,smt)
    if canonical(original)!=canonical(actual):raise ValueError("diagnostic_binding_mismatch")
    return claim["evidence"],claim["matched"]
