"""Persist typed action IR, run a common planner, track rule dependencies.
Market adapters are deliberately conditional pending verified settlement and fees.
"""
import json
from collections import Counter
from fractions import Fraction as F
from datetime import datetime,timezone
from core.db import canonical,digest,now,task
from core.planner import Action,Limit,plan

DDL="""
CREATE TABLE IF NOT EXISTS action_ir(id TEXT PRIMARY KEY,source_rule_id TEXT NOT NULL REFERENCES rules(id),payload TEXT NOT NULL,version_hash TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS plan_dependencies(result_id TEXT NOT NULL REFERENCES solver_results(id),action_id TEXT NOT NULL REFERENCES action_ir(id),version_hash TEXT NOT NULL,PRIMARY KEY(result_id,action_id));
CREATE TABLE IF NOT EXISTS opportunity_result(opportunity_id TEXT PRIMARY KEY REFERENCES opportunities(id),result_id TEXT NOT NULL REFERENCES solver_results(id));
CREATE TABLE IF NOT EXISTS plan_invalidation(result_id TEXT NOT NULL REFERENCES solver_results(id),reason TEXT NOT NULL,detected_at TEXT NOT NULL,PRIMARY KEY(result_id,reason));
CREATE TABLE IF NOT EXISTS statute_references(source_section TEXT NOT NULL REFERENCES document_sections(id),target_name TEXT NOT NULL,target_article TEXT NOT NULL,target_section TEXT REFERENCES document_sections(id),span TEXT NOT NULL,status TEXT NOT NULL,PRIMARY KEY(source_section,target_name,target_article,span));
"""
def init(c):
    c.executescript(DDL)
    from core.review import DDL as REVIEW_DDL
    c.executescript(REVIEW_DDL)

def market_actions(c,allowed_ids,at=None):
    from core.review import instant
    at=at or datetime.now(timezone.utc)
    rows=c.execute("""SELECT r.id,r.ir,r.evidence_id,s.domain,d.fetched_at
    FROM rules r JOIN evidence e ON e.id=r.evidence_id JOIN documents d ON d.id=e.document_id
    JOIN sources s ON s.id=r.source_id
    WHERE r.kind IN ('buy','sell') AND r.system_to IS NULL AND d.system_to IS NULL
      AND e.verified=1 AND s.status='FETCHED'""").fetchall()
    ids=[]
    for rid,raw,ev,domain,stamp in rows:
        if rid not in allowed_ids:continue
        obj=json.loads(raw)
        # Age guard: do not import historical books into current relaxed models.
        try:age=(at-instant(stamp)).total_seconds()
        except (ValueError,TypeError,OverflowError):continue
        if not 0<=age<=600:continue
        payload={"id":rid,"domain":domain,"evidence":[ev],"inputs":obj["inputs"],"outputs":obj["outputs"],
                 "minimum":obj["minimum"],"maximum":obj["capacity"],"limit":{"id":rid,"max_uses":obj["uses"],"max_volume":obj["capacity"]},
                 "opens":0,"closes":0,"requires":["market_execution_eligible"],"costs_known":False,"reviewed":False,
                 "exceptions_resolved":False,"validity_known":False}
        from core.registry import register
        register(c,rid,payload)
        ids.append(rid)
    return ids

def load(c,ids):
    actions=[]
    for id in ids:
        row=c.execute("SELECT payload,version_hash FROM action_ir WHERE id=?",(id,)).fetchone()
        if not row:raise ValueError("missing action")
        obj=json.loads(row[0])
        if digest(obj)!=row[1]:raise ValueError("action hash mismatch")
        for k in ("minimum","maximum","lot"):
            if k in obj:obj[k]=F(obj[k])
        def lim(x):return Limit(x["id"],int(x["max_uses"]),F(x["max_volume"]),int(x.get("period",0)))
        obj["limit"]=lim(obj["limit"]);obj["shared_limits"]=tuple(lim(x) for x in obj.get("shared_limits",[]))
        for k in ("evidence","requires","prohibits","obligation_resources"):obj[k]=tuple(obj.get(k,[]))
        actions.append(Action(**obj))
    return actions

def action_rejection(c,action,at=None):
    """Return the first cause an action cannot be used, or None when current."""
    from core.review import current_evidence,instant,timestamp_issue
    at=at or datetime.now(timezone.utc)
    row=c.execute("""SELECT r.system_to,r.valid_from,r.valid_to,r.system_from,a.created_at
      FROM action_ir a JOIN rules r ON r.id=a.source_rule_id WHERE a.id=?""",(action.id,)).fetchone()
    if not row or row[0] is not None:return "RULE_INACTIVE"
    for idx,check in ((1,lambda x:x<=at),(2,lambda x:at<=x)):
        if row[idx] is not None:
            try:
                if not check(instant(row[idx])):return "RULE_OUTSIDE_VALIDITY"
            except (ValueError,TypeError,OverflowError):return "RULE_VALIDITY_UNVERIFIED"
    for ev in action.evidence:
        good,receipt=current_evidence(c,ev,at)
        if not good:
            if receipt:
                timing=timestamp_issue(receipt[7],at)
                if timing=="FUTURE":return "EVIDENCE_NOT_KNOWN_AT_QUERY"
                if timing:return "EVIDENCE_CAPTURE_UNVERIFIED"
            return "EVIDENCE_UNVERIFIED"
        doc=c.execute("""SELECT d.fetched_at,s.id,d.metadata FROM evidence e JOIN documents d ON d.id=e.document_id
              JOIN sources s ON s.id=d.source_id WHERE e.id=?""",(ev,)).fetchone()
        if not doc:return "EVIDENCE_UNVERIFIED"
        if action.domain=="fx_cash":
            from core.fx_quote_time import current_archive_quote
            quote=current_archive_quote(c,ev,at)
            if quote is None:return "FX_QUOTE_UNVERIFIED_OR_STALE"
            twd,foreign="physical_cash:TWD","physical_cash:"+quote["currency"]
            try:bid,ask=F(quote["bid"]),F(quote["ask"])
            except (TypeError,ValueError,ZeroDivisionError):return "FX_QUOTE_INVALID"
            if not 0<bid<=ask:return "FX_QUOTE_INVALID"
            inputs={k:F(v) for k,v in action.inputs.items()}
            outputs={k:F(v) for k,v in action.outputs.items()}
            if (inputs,outputs) not in (({twd:F(1)},{foreign:1/ask}),({foreign:F(1)},{twd:bid})):
                return "FX_QUOTE_ACTION_MISMATCH"
        # Only live quote documents expire in minutes. Fee schedules are
        # independently versioned and reviewed; do not confuse them with ticks.
        if action.domain in ("market","crypto_fee_scenario","fx_cash") and not doc[1].startswith("market_terms:"):
            try:age=(at-instant(doc[0])).total_seconds()
            except (ValueError,TypeError,OverflowError):return "MARKET_CAPTURE_UNVERIFIED"
            if not 0<=age<=600:return "MARKET_CAPTURE_STALE"
    for value,label in ((row[3],"RULE"),(row[4],"ACTION")):
        timing=timestamp_issue(value,at)
        if timing=="FUTURE":return label+"_NOT_KNOWN_AT_QUERY"
        if timing:return label+"_REGISTRATION_TIME_UNVERIFIED"
    return None

def action_is_current(c,action,at=None):
    return action_rejection(c,action,at) is None

def group_context(c,actions):
    """Distinct host evidence is measurable; it does not prove source independence."""
    from urllib.parse import urlsplit
    domains={};origins={}
    for a in actions:
        d=a.domain
        if d in ("market","crypto_fee_scenario"):d="crypto"
        elif d=="fx_cash":d="fx"
        elif d=="bank_consumption":d="bank"
        elif d.startswith("semantic:"):d=d.split(":",1)[1]
        domains[a.id]=d
        origins[a.id]=[]
        for ev in a.evidence:
            row=c.execute("""SELECT s.url FROM evidence e JOIN documents d ON d.id=e.document_id
              JOIN sources s ON s.id=d.source_id WHERE e.id=?""",(ev,)).fetchone()
            host=urlsplit(row[0]).hostname if row else None
            if host and host not in origins[a.id]:origins[a.id].append(host)
    return {"domain_groups":domains,"source_groups":origins}

def latest_action_ids(c):
    row=c.execute("""SELECT run_id FROM tasks WHERE kind='temporal_planner'
      ORDER BY created_at DESC,id DESC LIMIT 1""").fetchone()
    if not row:return []
    return [r[0] for r in c.execute("SELECT action_id FROM run_action_set WHERE run_id=? ORDER BY action_id",(row[0],))]

def current_actions(c,ids,at=None):
    at=at or datetime.now(timezone.utc)
    return filter_actions(c,ids,at)[0]


def filter_actions(c,ids,at):
    unique=list(dict.fromkeys(ids))
    eligible=[];rejected=Counter()
    for action in load(c,unique):
        reason=action_rejection(c,action,at)
        if reason is None:eligible.append(action)
        else:rejected[reason]+=1
    return eligible,{"received":len(unique),"eligible":len(eligible),
        "rejected":dict(sorted(rejected.items())),
        "status":"HAS_ELIGIBLE_ACTIONS" if eligible else (
            "NO_ELIGIBLE_ACTIONS" if unique else "NO_INPUT_ACTIONS")}

def replan_after_semantics(c,run,new_ids):
    """Use the latest persisted universe, not old quote data from worker inputs."""
    return plan_action_ids(c,run,latest_action_ids(c)+list(new_ids),import_review=False)

def invalidate(c,run,current,at=None):
    from core.review import context_hash
    active_context=context_hash(c,current,at=at)
    # Full candidate universe is a dependency: newly introduced actions may
    # change a previous UNSAT, not just the SAT witness.
    current=set(current);invalidated=0
    for (res,) in c.execute("SELECT DISTINCT result_id FROM plan_dependencies").fetchall():
        old={x[0] for x in c.execute("SELECT action_id FROM plan_dependencies WHERE result_id=?",(res,))}
        ctx=c.execute("SELECT context_hash FROM query_context WHERE result_id=?",(res,)).fetchone()
        if old!=current or not ctx or ctx[0]!=active_context:
            cur=c.execute("INSERT OR IGNORE INTO plan_invalidation VALUES(?,?,?)",(res,"candidate or policy universe changed",now()))
            invalidated+=cur.rowcount
            c.execute("UPDATE opportunities SET status=\'STALE\' WHERE id IN (SELECT opportunity_id FROM opportunity_result WHERE result_id=?)",(res,))
    return invalidated

def run_planner(c,run,market_report,audit=None):
    audit=audit or {}
    init(c)
    # A failed venue may have left previously saved market rows; explicitly exclude.
    allowed={rid for item in market_report.values() for rid in item.get("current_rule_ids",[])}
    at=datetime.now(timezone.utc)
    ids=market_actions(c,allowed,at)
    fresh=[]
    for rid in ids:
        sid=c.execute("SELECT source_id FROM rules WHERE id=?",(rid,)).fetchone()[0]
        v=sid.split(":")[-1]
        if market_report.get(v,{}).get("stored_rules_loaded",0)>0:fresh.append(rid)
    fresh.extend(rid for item in market_report.values() for rid in item.get("fee_actions",{}).get("action_ids",[]))
    fresh.extend(audit.get("fx_action_ids",[]))
    fresh.extend(audit.get("semantic_action_ids",[]))
    fresh.extend(audit.get("bank_alternative",{}).get("action_ids",[]))
    # Market normalization may have registered new actions after the
    # collector's common quote cutoff; planning begins after registration.
    return plan_action_ids(c,run,fresh)

def save_opportunity(c,run,rid,cash,result,actions,horizon,policies,proofs,query_type):
    from core.opportunity_verifier import classify,persist,witness_diagnostics
    oid=digest([run,query_type,cash,bool(result.get("strict"))])
    result["query_type"]=query_type
    c.execute("INSERT OR REPLACE INTO opportunities VALUES(?,?,?,?,?,?)",(oid,run,"CONDITIONAL","10000",result["net"],canonical(result)))
    c.execute("INSERT OR REPLACE INTO opportunity_result VALUES(?,?)",(oid,rid))
    c.execute("DELETE FROM opportunity_steps WHERE opportunity_id=?",(oid,))
    for i,row in enumerate(result["trace"]):
        c.execute("INSERT INTO opportunity_steps(opportunity_id,step,rule_id,details) VALUES(?,?,?,?)",(oid,i,row["id"],canonical(row)))
    verification=classify(c,actions,{cash:10000},cash,result,horizon,{},policies,{},proofs)
    verification["diagnostics"]=witness_diagnostics(c,run,oid,actions,{cash:10000},cash,result,horizon,{},policies,{})
    result["verification"]=persist(c,oid,verification)["status"]
    result["opportunity_id"]=oid
    result["diagnostics"]=verification["diagnostics"]
    c.execute("UPDATE opportunities SET details=? WHERE id=?",(canonical(result),oid))

def persist_temporal_query(c,run,context,versions,actions,policies,*,kind,cash,
                           steps,horizon,strict,groups=None,min_domains=1,
                           min_source_hosts=0,target=None,max_spend=None):
    """Record the exact solver inputs, including deliberately bounded goals."""
    initial_cash=10000
    min_gain=F(1,100)
    timeout_ms=8000
    result=plan(actions,{cash:initial_cash},cash,steps=steps,horizon=horizon,
                strict=strict,policies=policies,min_gain=min_gain,timeout=timeout_ms,
                min_domains=min_domains,min_sources=min_source_hosts,
                target=target,max_spend=max_spend,**(groups or {}))
    model=result.pop("model","")
    keys={"temporal_planner":[cash,strict],"cross_domain":[cash],"consumption_goal":[]}
    rid=digest([run,kind,*keys[kind]])
    params={"cash":cash,"capital":str(initial_cash),"steps":steps,"horizon":horizon,
            "strict":strict,"min_domains":min_domains,"min_source_hosts":min_source_hosts,
            "solver_timeout_ms":timeout_ms}
    if target is None:
        params["min_gain"]=str(min_gain)
    else:
        params.update(target=target[0],amount=str(target[1]),max_spend=str(max_spend))
    c.execute("INSERT OR REPLACE INTO solver_results VALUES(?,?,?,?,?)",
              (rid,run,result["status"],model,canonical(result)))
    c.execute("INSERT OR REPLACE INTO query_context VALUES(?,?,?)",(rid,context,canonical(params)))
    for aid,version in versions.items():
        c.execute("INSERT OR IGNORE INTO plan_dependencies VALUES(?,?,?)",(rid,aid,version))
    return rid,result


def plan_action_ids(c,run,ids,import_review=True,*,_as_of=None):
    from core.review import resolve,context_hash,import_manifest
    import os
    at=_as_of or datetime.now(timezone.utc)
    active,input_filter=filter_actions(c,ids,at)
    fresh=[a.id for a in active]
    if import_review and os.environ.get("LAB_PRIVATE_REVIEW_MANIFEST"):
        import_manifest(c,os.environ["LAB_PRIVATE_REVIEW_MANIFEST"])
    invalidated=invalidate(c,run,fresh,at)
    actions,policies,proofs=resolve(c,active,at);results=[]
    ctx=context_hash(c,fresh,at=at)
    groups=group_context(c,actions)
    c.execute("DELETE FROM run_action_set WHERE run_id=?",(run,))
    for aid in fresh:c.execute("INSERT INTO run_action_set VALUES(?,?)",(run,aid))
    # Joint universe is supplied to each query; source-scoped assets cannot cross
    # without explicit documented transfers. No inferred transfer at par.
    from core.planner import input_keys,output_keys
    all_cash_assets=sorted({k for a in actions for k in input_keys(a)|output_keys(a) if k.endswith(":TWD") and k not in ("consumption:TWD","scenario:TWD")})
    cash_limit=24
    cash_assets=all_cash_assets[:cash_limit]
    requested_horizon=max([a.closes+a.duration for a in actions]+[0])
    horizon=min(366,requested_horizon)
    versions={aid:c.execute("SELECT version_hash FROM action_ir WHERE id=?",(aid,)).fetchone()[0]
              for aid in fresh}
    for cash in cash_assets:
        for strict in (True,False):
            rid,result=persist_temporal_query(c,run,ctx,versions,actions,policies,
                kind="temporal_planner",cash=cash,steps=6,horizon=horizon,strict=strict,groups=groups)
            if result["status"]=="SAT":
                save_opportunity(c,run,rid,cash,result,actions,horizon,policies,proofs,"CASH_CLOSURE")
            results.append({"cash":cash,"query_type":"CASH_CLOSURE",**result})
        # Explicit cross-domain objective, separate from ordinary cash closure.
        rid,r=persist_temporal_query(c,run,ctx,versions,actions,policies,
            kind="cross_domain",cash=cash,steps=6,horizon=horizon,strict=False,groups=groups,
            min_domains=2,min_source_hosts=3)
        if r["status"]=="SAT":save_opportunity(c,run,rid,cash,r,actions,horizon,policies,proofs,"CROSS_DOMAIN")
        results.append({"cash":cash,"query_type":"CROSS_DOMAIN",**r})
    # Consumption is a separately labelled objective; it can never become a profit opportunity.
    if any(a.domain=="bank_consumption" for a in actions):
        _,r=persist_temporal_query(c,run,ctx,versions,actions,policies,
            kind="consumption_goal",cash="scenario:TWD",steps=2,horizon=horizon,strict=False,
            target=("consumption:TWD",1000),max_spend=1000)
        results.append({"cash":"scenario:TWD","query_type":"NONCASH_GOAL",**r})
    from core.opportunity_verifier import summary as opportunity_summary
    outcomes={}
    for row in results:
        key=row["query_type"]+("_STRICT" if row["strict"] else "_CONDITIONAL")
        counts=outcomes.setdefault(key,{})
        counts[row["status"]]=counts.get(row["status"],0)+1
    from core.reachability_audit import diagnose, qualification_audit
    reachability_diagnostics=[diagnose(actions,cash,groups,policies) for cash in cash_assets]
    search_scope={"as_of_utc":at.astimezone(timezone.utc).isoformat(),
                  "cash_asset_cap":cash_limit,"cash_assets_omitted":len(all_cash_assets)-len(cash_assets),
                  "requested_horizon":requested_horizon,"horizon":horizon,
                  "max_cash_steps":6,"noncash_steps":2,"solver_timeout_ms":8000,"outcomes":outcomes}
    result={"search_scope":search_scope,"input_filter":input_filter,"reachability_diagnostics":reachability_diagnostics,"opportunity_summary":opportunity_summary(c,run),"status":"PARTIAL_Z3" if any(x["status"] in ("SAT","UNSAT") for x in results) else "FAILED",
            "action_count":len(actions),"input_action_count":len(set(ids)),"expired_or_inactive_actions":len(set(ids))-len(actions),"cash_assets_total":len(all_cash_assets),"cash_assets_searched":len(cash_assets),"horizon":horizon,"invalidated_previous_queries":invalidated,"queries":results,
            "domains":sorted({a.domain for a in actions}),"reviewed_actions":len(proofs),"policy_bindings":len(policies),"missing":"conditional market, physical FX and consumption mappings; verified transfers, legal permissions, settlement terms and other domains remain incomplete"}
    result["qualification_audit"] = qualification_audit(actions, policies)
    task(c,run,"temporal_planner",result["status"],result)
    return result
