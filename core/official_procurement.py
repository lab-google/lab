"""SME agency tender dataset 16370: published planned budgets, not awarded revenue."""
from datetime import date,datetime
from zoneinfo import ZoneInfo
from core.official_finance import date_value
from research.mvp import amount
from core.db import evidence
from core.decision import V,N,O,C,analyze,profit_ir
import json

URL="https://pms.sme.gov.tw/PMSApi/v2/ODT/OPN"
CATALOG="https://data.gov.tw/dataset/16370"
def rows_from(obj):
    if isinstance(obj,dict):
        candidates=[obj[k] for k in ("data","Data","records","Records","result","Result") if isinstance(obj.get(k),list)]
        if len(candidates)!=1:raise ValueError("unknown SME response wrapper")
        obj=candidates[0]
    if not isinstance(obj,list) or not obj:raise ValueError("no SME notices")
    rows=[]
    for r in obj:
        if not isinstance(r,dict):raise ValueError("SME row")
        # Published schema, not inferred from arbitrary numeric fields.
        if not all(k in r for k in ("案號","計畫名稱","公告日期-起","公告日期-迄","本年度預計金額")):continue
        budget=amount(r["本年度預計金額"])
        try:
            start=date_value(str(r["公告日期-起"]).split("T")[0].split(" ")[0])
            end=date_value(str(r["公告日期-迄"]).split("T")[0].split(" ")[0])
        except ValueError:continue
        if not budget or end<start or not r["案號"] or not r["計畫名稱"]:continue
        rows.append({"case":str(r["案號"]),"title":str(r["計畫名稱"]),"start":str(start),"end":str(end),"planned_amount_twd":budget,"original":r})
    if not rows:raise ValueError("unknown SME notice schema or no usable budgets")
    return rows

def evaluate(c,run,report,latest):
    if report.get("procurement_sme",{}).get("status")!="OBSERVED":
        return {"status":"FAILED","missing":"official SME notices with budget and dates"}
    doc=latest(c,"procurement_sme");today=datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
    if not doc:
        return {"status":"FAILED","missing":"current official source snapshot"}
    rows=[];historical=[];active=0;stored=0;checks=[];historical_checks=[]
    for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
        r=json.loads(raw);stored+=1
        ev=evidence(c,doc,loc,raw,sec)
        if r["start"]<=today<=r["end"]:
            active+=1;rows.append((r,ev))
        elif r["end"]<today:historical.append((r,ev))
    if not stored:
        return {"status":"FAILED","missing":"parseable official notice rows"}
    # Every active notice enters one bounded disjunctive model, not only a
    # preselected top budget. Full cost remains symbolic and unconstrained above.
    for scope,items,dest in (("CONDITIONAL",rows,checks),("HISTORICAL",historical,historical_checks)):
      for offset in range(0,len(items),128):
        batch=items[offset:offset+128];evs=[ev for _,ev in batch]
        options=[O("and",O("eq",V("selection"),N(i)),O("le",V("revenue"),N(r["planned_amount_twd"]))) for i,(r,ev) in enumerate(batch)]
        ir=profit_ir(variables={"selection":"int","revenue":"real","cost":"real"},constraints=[
          C(O("or",*options),evs,"hypothetical payment ceiling based on planned amount, not contract award"),
          C(O("ge",V("revenue"),N(0)),assumption="nonnegative hypothetical payment"),
          C(O("ge",V("cost"),N(0)),assumption="unknown delivery cost")],
          objective=O("sub",V("revenue"),V("cost")),evidence=evs,scope=scope,
          missing=["official tender documents","eligibility","award","delivery cost","payment terms"])
        dest.extend(analyze(c,run,"procurement_sme",scope+":"+str(offset//128),ir)["checks"])
    return {"status":"PARTIAL_Z3" if checks and all(x["matched"] for x in checks) else ("INVENTORY_ONLY" if not active else "FAILED"),
            "notices":stored,"active_notices":active,"checks":checks,"historical_notices":len(historical),"historical_checks":historical_checks,"historical_status":"DIAGNOSTIC_Z3" if historical_checks and all(x["matched"] for x in historical_checks) else "NO_MODEL","coverage_date":today,"scope":"SME agency only, published dates not proof of open tender or award",
            "missing":"actual open status, full tender terms, eligibility, award and delivery costs"}
