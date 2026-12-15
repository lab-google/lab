"""Source-backed mappings into one action IR, with explicit scenario limits.
Cash, quoted currency and consumption goals are not interchangeable resources.
"""
import json
from fractions import Fraction as F
from datetime import datetime,timezone
from core.db import canonical,digest,now
from core.registry import register

def save(c,ev,kind,payload):
    row=c.execute("SELECT d.source_id FROM evidence e JOIN documents d ON d.id=e.document_id WHERE e.id=?",(ev,)).fetchone()
    if not row:raise ValueError("missing evidence")
    rid=digest([ev,kind,payload])
    body={"id":rid,"evidence":[ev],**payload}
    new=c.execute("INSERT OR IGNORE INTO rules VALUES(?,?,?,?,?,?,?,?,?,?)",(rid,row[0],ev,"conditional_action",canonical(body),"UNKNOWN",now(),None,None,None)).rowcount
    result=register(c,rid,body)
    if new:
        for p in body.get("requires",[]):
            c.execute("INSERT INTO rule_conditions(rule_id,predicate,status) VALUES(?,?,?)",(rid,p,"UNKNOWN"))
        for role,key in (("INPUT","inputs"),("OUTPUT","outputs"),("FIXED_INPUT","fixed_inputs"),("FIXED_OUTPUT","fixed_outputs"),("COMPUTED_INPUT","computed_inputs"),("COMPUTED_OUTPUT","computed_outputs")):
            for resource,value in body.get(key,{}).items():
                c.execute("INSERT OR IGNORE INTO resources VALUES(?,NULL,?,?)",(resource,resource.split(":")[-1],canonical({"scope":"source-specific unless separately verified"})))
                c.execute("INSERT INTO rule_effects(rule_id,resource_id,role,amount) VALUES(?,?,?,?)",(rid,resource,role,canonical(value) if isinstance(value,dict) else str(value)))
        c.execute("INSERT INTO rule_restrictions(rule_id,kind,value) VALUES(?,?,?)",(rid,"action_limit",canonical(body["limit"])))
    return result

def fx_actions(c,records,*,at=None):
    from core.fx_quote_time import live_quote_time
    at=at or datetime.now(timezone.utc)
    # Physical banknote scenario only; spot bank deposits remain institution-scoped.
    # 10,000 TWD/foreign quantity caps are research limits, not verified bank capacity.
    ids=[]
    for row in records:
        if row.get("kind")!="cash":continue
        if not live_quote_time(row.get("source_time"),at):continue
        bid,ask=F(row["bid"]),F(row["ask"])
        if not 0<bid<=ask:continue
        cash="physical_cash:TWD";foreign="physical_cash:"+row["currency"]
        for side,inp,out,rate in (("buy",cash,foreign,1/ask),("sell",foreign,cash,bid)):
            cap=F(10000)
            ev=row["evidence_id"]
            payload={"domain":"fx_cash","inputs":{inp:"1"},"outputs":{out:str(rate)},"minimum":"1","maximum":str(cap),
                "limit":{"id":digest([ev,side]),"max_uses":1,"max_volume":str(cap)},
                "opens":0,"closes":0,"requires":["physical_exchange_available","banknote_denomination_and_capacity_verified","actual_fees_known"],
                "reviewed":False,"costs_known":False,"exceptions_resolved":False,"validity_known":False}
            ids.append(save(c,ev,"fx_cash_"+side,payload))
    return ids

def campaign_action(c,ev,obj):
    # Model one actual ordinary-consumption bonus, not a free cash grant.
    rate=F(obj["rate"]);cap=F(obj["period_cap"])
    if not 0<rate<1 or cap<=0:raise ValueError("invalid source rate")
    bonus={"op":"min","args":[{"op":"const","value":str(cap)},{"op":"half_up","unit":"1","arg":{"op":"scale","factor":str(rate),"arg":{"op":"qty"}}}]}
    body={"domain":"bank_consumption","inputs":{"scenario:TWD":"1"},"outputs":{"consumption:TWD":"1"},
          "computed_outputs":{"scenario:TWD":bonus},"minimum":"1","maximum":"10000","lot":"1",
          "limit":{"id":digest([ev,"period"]),"max_uses":1,"max_volume":"10000"},
          "opens":0,"closes":0,"requires":["genuine_eligible_purchase","campaign_personal_eligibility","approval_and_quota","posting_and_payment_valid"],
          "reviewed":False,"costs_known":False,"exceptions_resolved":False,"validity_known":False}
    return save(c,ev,"ordinary_consumption",body)
