"""Official transaction amount divided by weight: a historical observation, never a quote."""
from collections import Counter,defaultdict
from datetime import date,datetime
from fractions import Fraction
from zoneinfo import ZoneInfo
import json,re
import z3
from core.db import canonical,document,evidence,section
from core.ir import q

KEY="commodity_trace"
URL="https://data.moa.gov.tw/Service/OpenData/FromM/TAPData.aspx?IsTransData=1&UnitId=H44"
CATALOG="https://data.gov.tw/dataset/126472"
FIELDS=("交易日期","作物代號","市場代號","溯源代號","交易金額_元","交易量_公斤")
SCOPE="Observed source amount per kilogram by date, crop, market and source trace code; not available inventory or executable price"

def store(c,rows,h):
    if not isinstance(rows,list) or not rows or not any(isinstance(x,dict) and all(k in x for k in FIELDS) for x in rows):
        raise ValueError("unknown agriculture trace schema")
    doc,new=document(c,KEY,"snapshot",h,h,{"catalog":CATALOG,"source_url":URL,"rows":len(rows)})
    if new:
        for i,row in enumerate(rows):
            section(c,doc,str(i),canonical(row))
    return {"status":"OBSERVED","rows":len(rows),"raw_sha256":h,"semantic_rules":0}

def identity(row):
    day=row.get("交易日期")
    if not isinstance(day,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",day):raise ValueError("date")
    observed=date.fromisoformat(day)
    codes=tuple(row.get(k) for k in FIELDS[1:4])
    if any(not isinstance(k,str) or not k.strip() for k in codes):raise ValueError("identity")
    return observed,*(k.strip() for k in codes)

def numeric(v):
    if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?",str(v)):raise ValueError("decimal amount")
    return Fraction(str(v))

def evaluate(c,run,report,latest,record,*,as_of=None):
    if report.get(KEY,{}).get("status")!="OBSERVED":return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    doc=latest(c,KEY)
    if not doc:return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    cutoff=date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo("Asia/Taipei")).date()
    groups=defaultdict(list);excluded=Counter();inventory=Counter()
    for sec,loc,text in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
        row=json.loads(text)
        try:k=identity(row)
        except (AttributeError,ValueError,TypeError):excluded["invalid_identity"]+=1;continue
        inventory[k[0].isoformat()]+=1
        if k[0]>cutoff:excluded["future_observation"]+=1;continue
        if k[-1]=="休市":excluded["market_closed"]+=1;continue
        groups[k].append((row,sec,loc,text))
    ready=[];dates=Counter()
    for k,items in sorted(groups.items()):
        if len(items)!=1:excluded["non_unique_key"]+=len(items);continue
        row,sec,loc,text=items[0]
        try:
            total=numeric(row.get(FIELDS[-2]));kg=numeric(row.get(FIELDS[-1]))
            if not total or not kg:raise ValueError("nonpositive")
        except (ValueError,OverflowError):excluded["invalid_or_zero_amount_weight"]+=1;continue
        ready.append((k,total,kg,evidence(c,doc,loc,text,sec)))
        dates[k[0].isoformat()]+=1
    checks=[]
    for start in range(0,len(ready),96):
        batch=ready[start:start+96]
        entry,obs=z3.Ints("trace_row observation_day")
        price,kg,total=z3.Reals("observed_price_per_kg kilograms currency_amount")
        terms=[obs<=cutoff.toordinal(),kg>0,z3.Or(*[z3.And(entry==i,obs==k[0].toordinal(),
             kg==q(w),total==q(a),price==q(a/w)) for i,(k,a,w,_) in enumerate(batch)])]
        wrong=z3.Or(*[z3.And(entry==i,price*q(w)!=total) for i,(_,_,w,_) in enumerate(batch)])
        for tag,clause,want in (("evidenced_ratio",z3.BoolVal(True),"SAT"),("incorrect_ratio",wrong,"UNSAT")):
            s=z3.Solver();s.set(timeout=10000);s.add(*terms,clause)
            checks.append(record(c,run,KEY,f"{cutoff}:{start}:{tag}",s,want,[x[-1] for x in batch],SCOPE))
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else ("FAILED" if checks else "NO_MODEL"),
        "rows_modeled":len(ready),"markets_modeled":len({r[0][2] for r in ready}),"snapshot_rows_by_date":dict(inventory),
        "modeled_by_date":dict(dates),"excluded":dict(excluded),"checks":checks,"scope":SCOPE}
