"""Independent model certification and evidence-backed cash-flow reporting.
A verified opportunity is not an executed trade or a guarantee of future profit.
"""
from fractions import Fraction as F
from collections import defaultdict
from core.db import canonical,digest,now
from core.planner import replay,input_keys,output_keys,amount,qualification,trace_day
from core.review import validate_stored_review,current_evidence

DDL="""
CREATE TABLE IF NOT EXISTS opportunity_verifications(opportunity_id TEXT PRIMARY KEY REFERENCES opportunities(id),status TEXT NOT NULL,payload TEXT NOT NULL,verified_at TEXT NOT NULL);
"""
def cash_metrics(actions,initial,trace,cash,horizon):
    byid={a.id:a for a in actions}
    cash_now=F(initial.get(cash,0));minimum=cash_now;pending=[];events=[]
    def settle(t):
        nonlocal cash_now
        keep=[]
        for due,value in pending:
            if due<=t:
                cash_now+=value;events.append({"time":due,"kind":"credit","amount":str(value)})
            else:keep.append((due,value))
        pending[:]=keep
    for row in trace:
        a=byid[row["id"]];t=trace_day(row);x=F(row["qty"])
        settle(t)
        debit=amount(a,cash,x);credit=amount(a,cash,x,output=True)
        cash_now-=debit;minimum=min(minimum,cash_now)
        if debit:events.append({"time":t,"kind":"debit","amount":str(debit)})
        if credit:pending.append((t+a.duration,credit))
    settle(horizon)
    if pending:raise ValueError("pending cash")
    return {"starting_cash":str(F(initial.get(cash,0))),"terminal_cash":str(cash_now),"net":str(cash_now-F(initial.get(cash,0))),
            "maximum_cash_draw":str(F(initial.get(cash,0))-minimum),"last_cash_settlement":max([x["time"] for x in events]+[0]),"cash_events":events}

def classify(c,actions,initial,cash,result,horizon,facts,policies,policy_facts,proofs):
    """Strict, source-linked bounded model only; actual personal facts are separately verified."""
    if result.get("status")!="SAT" or not result.get("trace"):
        return {"status":"NOT_A_WITNESS"}
    ids={row["id"] for row in result["trace"]};byid={a.id:a for a in actions}
    chosen=[byid[x] for x in sorted(ids)]
    try:
        metrics=cash_metrics(actions,initial,result["trace"],cash,horizon)
    except ValueError:
        return {"status":"NOT_A_WITNESS","reason":"invalid cash-flow trace"}

    scope={"cash":cash,"trace":result["trace"],"metrics":metrics,"evidence":sorted({e for a in chosen for e in a.evidence}),
           "domains":sorted({a.domain for a in chosen}),"review_ids":{k:proofs[k] for k in ids if k in proofs}}
    reasons=[]
    if result.get("objective","CASH_CLOSURE")!="CASH_CLOSURE":reasons.append("not cash objective")
    if not result.get("strict"):reasons.append("conditional query")
    # Wallet balances and rewards are not external bank cash.
    if cash!="bank:TWD" and not (cash.startswith("bank_cash:") and cash.endswith(":TWD")):reasons.append("terminal resource not verified bank cash")
    if F(metrics["net"])<=0:reasons.append("nonpositive net")
    for a in chosen:
        if qualification(a,facts,policies,policy_facts)!="TRUE":reasons.append("unresolved eligibility/policy/cost: "+a.id)
        rid=proofs.get(a.id)
        if not rid:reasons.append("independent review missing: "+a.id);continue
        try:validate_stored_review(c,rid,a.id)
        except (ValueError,KeyError,TypeError):reasons.append("review expired or invalid: "+a.id)
    if not all(current_evidence(c,e)[0] for e in scope["evidence"]):reasons.append("stale evidence")
    try:
        state,ledger=replay(actions,initial,result["trace"],horizon,facts,True,policies=policies,policy_facts=policy_facts)
        if any(state.get(k,0)!=F(initial.get(k,0)) for k in set(state)|set(initial) if k!=cash):raise ValueError("noncash closure")
        if F(metrics["terminal_cash"])!=state.get(cash,F(0)):raise ValueError("cash replay")
    except ValueError:reasons.append("strict independent replay failed")
    # The current automatic workflow uses an anonymous scenario, not verified user
    # bank/eligibility facts. If personal prerequisites were asserted, keep them
    # conditional unless an independent proof of the factual context is available.
    if any(a.requires or a.prohibits for a in chosen):reasons.append("personal eligibility and live availability require independent factual verification")
    if any(p.get("applies_to") and ids.intersection(p["applies_to"]) for p in policies):reasons.append("policy factual context requires verification")
    return {**scope,"status":"CONDITIONAL" if reasons else "VERIFIED_BOUNDED_MODEL","reasons":sorted(set(reasons)),
            "executed":False,"guaranteed_future_profit":False}

def witness_diagnostics(c,run,oid,actions,initial,cash,result,horizon,facts,policies,policy_facts):
    """Persist the actual witness's guard counterexample and 100-cycle ledger."""
    from core.robustness import guard_counterexample
    from core.verify import repeat
    selected={r["id"] for r in result["trace"]}
    relevant=[a for a in actions if a.id in selected]
    guard=guard_counterexample(relevant,result["trace"],facts,policies,policy_facts)
    model=guard.pop("model","")
    if model:
        rid=digest([run,oid,"guard_counterexample"])
        c.execute("INSERT OR REPLACE INTO solver_results VALUES(?,?,?,?,?)",(rid,run,guard["status"],model,canonical(guard)))
        guard["solver_result_id"]=rid
    eligible=all(qualification(a,facts,policies,policy_facts)=="TRUE" for a in relevant)
    if not result.get("strict") or not eligible:
        cycles={"status":"BLOCKED_UNVERIFIED","completed":0,"reason":"strict eligibility, complete cost and rule review required"}
    else:
        cycles=repeat(relevant,initial,cash,result["trace"],facts,100,max(1,horizon+1),policies,policy_facts)
    return {"guard_counterexample":guard,"repeatability":cycles,"scope":"bounded explicit conditions; not a promise of repeated realized cash"}

def persist(c,oid,verification):
    status=verification["status"]
    if status not in ("VERIFIED_BOUNDED_MODEL","CONDITIONAL","NOT_A_WITNESS"):
        raise ValueError("unexpected opportunity verification")
    row=c.execute("SELECT status FROM opportunities WHERE id=?",(oid,)).fetchone()
    if row is None:raise ValueError("unknown opportunity")
    if row[0]=="STALE":return {**verification,"status":"STALE"}
    c.execute(DDL.strip().rstrip(";"))
    c.execute("INSERT OR REPLACE INTO opportunity_verifications VALUES(?,?,?,?)",(oid,status,canonical(verification),now()))
    # A newer adverse review must never leave the older verified badge active.
    c.execute("UPDATE opportunities SET status=? WHERE id=? AND status!='STALE'",(status,oid))
    return verification

def summary(c,run):
    """This pipeline verifies bounded models, never realized cash flows."""
    c.execute(DDL.strip().rstrip(";"))
    return {"verified_bounded_models":c.execute("SELECT count(*) FROM opportunities WHERE run_id=? AND status='VERIFIED_BOUNDED_MODEL'",(run,)).fetchone()[0],
            "conditional_candidates":c.execute("SELECT count(*) FROM opportunities WHERE run_id=? AND status='CONDITIONAL'",(run,)).fetchone()[0],
            "real_transactions_executed":0,"confirmed_profit_count":0}
