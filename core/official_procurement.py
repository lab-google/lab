"""SME agency tender dataset 16370: published planned budgets, not awarded revenue."""
from datetime import date,datetime
from zoneinfo import ZoneInfo
from core.official_finance import date_value
from core.db import digest,evidence
from core.decision import V,N,O,C,analyze,profit_ir
import json,re
from collections import Counter
import z3

URL="https://pms.sme.gov.tw/PMSApi/v2/ODT/OPN"
CATALOG="https://data.gov.tw/dataset/16370"
ARCHIVE_VERSION=3
ARCHIVE_SOURCES={"procurement_sme":(URL,ARCHIVE_VERSION),
                 "procurement_sme_award":("https://pms.sme.gov.tw/PMSApi/v2/ODT/ATM",3)}


def decode_official_json(raw):
    def unique(pairs):
        out={}
        for key,value in pairs:
            if key in out:raise ValueError("duplicate SME JSON key")
            out[key]=value
        return out
    return json.loads(raw.decode("utf-8-sig"),object_pairs_hook=unique)


def parse(raw):
    return rows_from(decode_official_json(raw))


def official_date(value):
    if not isinstance(value,str) or not re.fullmatch(r"(?:[0-9]{7,8}|[0-9]{2,4}[-/.][0-9]{1,2}[-/.][0-9]{1,2})",value):
        raise ValueError("invalid SME notice date")
    return date_value(value)

def rows_from(obj):
    prefix="root"
    if isinstance(obj,dict):
        candidates=[k for k in ("data","Data","records","Records","result","Result") if isinstance(obj.get(k),list)]
        if len(candidates)!=1:raise ValueError("unknown SME response wrapper")
        prefix=candidates[0]
        obj=obj[prefix]
    if not isinstance(obj,list) or not obj:raise ValueError("no SME notices")
    rows=[]
    for i,r in enumerate(obj):
        if not isinstance(r,dict):raise ValueError("SME row")
        # Published schema, not inferred from arbitrary numeric fields.
        if not all(k in r for k in ("案號","計畫名稱","公告日期-起","公告日期-迄","本年度預計金額")):continue
        case,title=r["案號"],r["計畫名稱"]
        if not all(isinstance(v,str) and v and v==v.strip() for v in (case,title)):continue
        raw_budget=r["本年度預計金額"]
        if not isinstance(raw_budget,str) or not re.fullmatch(r"(?:[0-9]{1,15}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4})",raw_budget):
            continue
        budget=int(raw_budget.replace(",",""))
        try:
            start=official_date(r["公告日期-起"])
            end=official_date(r["公告日期-迄"])
        except ValueError:continue
        if budget<=0 or end<start:continue
        rows.append({"case":case,"title":title,"start":str(start),"end":str(end),"planned_amount_twd":budget,"source_locator":f"{prefix}[{i}]","original":r})
    if not rows:raise ValueError("unknown SME notice schema or no usable budgets")
    return rows

def verified_snapshot(c,key,receipt,doc,*,historical=False):
    """Return sections only if the current receipt matches all indexed rows."""
    try:
        expected_url,archive_version=ARCHIVE_SOURCES[key]
        snapshot=receipt["raw_sha256"]
        count=receipt["rows"]
        if (not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot)
                or type(count) is not int or count<=0 or receipt.get("document_id",doc)!=doc):
            return None
        sql="SELECT sha256,metadata FROM documents WHERE id=? AND source_id=? AND raw_sha256=? AND external_id='snapshot'"
        if not historical:sql+=" AND system_to IS NULL"
        entry=c.execute(sql,(doc,key,snapshot)).fetchone()
        if entry is None:return None
        metadata=json.loads(entry[1])
        if not isinstance(metadata,dict) or metadata.get("source_url")!=expected_url or type(metadata.get("rows")) is not int or metadata["rows"]!=count:
            return None
        sections=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? LIMIT ?",(doc,count+1)).fetchall()
        if len(sections)!=count:return None
        indexed={loc:(sec,raw) for sec,loc,raw in sections}
        ordered=[(indexed[str(i)][0],str(i),indexed[str(i)][1]) for i in range(count)]
        if digest([archive_version,snapshot,[json.loads(raw) for _,_,raw in ordered]])!=entry[0]:
            return None
        return ordered
    except (KeyError,TypeError,ValueError):
        return None

def notice_calendar_values(row):
    lower,upper=(date.fromisoformat(row[k]) for k in ("start","end"))
    fiscal=row["original"]["計畫年度"]
    if not re.fullmatch(r"[1-9][0-9]{0,2}",str(fiscal)) or upper<lower:
        raise ValueError("unusable SME calendar")
    return lower,upper,int(fiscal)


def publication_calendar(c,run,snapshot,as_of,record):
    """Separate the official ROC plan year from the announcement calendar."""
    cut=date.fromisoformat(as_of).toordinal()
    rows=[];invalid=0
    states=Counter();year_relation=Counter()
    for row,ref in snapshot:
        try:
            lower,upper,year_roc=notice_calendar_values(row)
            fiscal=year_roc+1911
        except (ValueError,TypeError,KeyError):
            invalid+=1;continue
        start,end=lower.toordinal(),upper.toordinal()
        state=0 if cut<start else 2 if cut>end else 1
        states[("BEFORE_WINDOW","WITHIN_METADATA","AFTER_WINDOW")[state]]+=1
        year_relation["same_as_start_year" if fiscal==lower.year else "different_from_start_year"]+=1
        if lower.year!=upper.year:year_relation["cross_calendar_year_window"]+=1
        rows.append((fiscal,lower.year,start,end,state,ref))
    checks=[]
    scope="Dates stated in this retrieved source snapshot, not award, live eligibility, or historical availability"
    for offset in range(0,len(rows),96):
        batch=rows[offset:offset+96]
        selected,plan_year,start_year,start,end,state=z3.Ints("notice_row planned_year announcement_year begins ends window_state")
        options=[z3.And(selected==i,plan_year==y,start_year==sy,start==lo,end==hi,state==st)
                 for i,(y,sy,lo,hi,st,_) in enumerate(batch)]
        correct_state=z3.If(cut<start,0,z3.If(cut>end,2,1))
        swapped=z3.Or(*[z3.And(selected==i,plan_year==start_year) for i,(y,sy,*_) in enumerate(batch) if y!=sy])
        for name,query,want in (("evidenced_calendar",z3.BoolVal(True),"SAT"),
           ("misclassified_calendar",z3.Or(state!=correct_state,swapped),"UNSAT")):
            solver=z3.Solver();solver.set(timeout=10000);solver.add(z3.Or(*options),query)
            checks.append(record(c,run,"procurement_sme_calendar",f"{as_of}:{offset}:{name}",solver,want,
                                 [r[-1] for r in batch],scope))
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else ("FAILED" if checks else "NO_MODEL"),
            "as_of":as_of,"modeled":len(rows),"missing_calendar_metadata":invalid,
            "window_counts":{k:states[k] for k in ("BEFORE_WINDOW","WITHIN_METADATA","AFTER_WINDOW")},
            "year_comparison":{k:year_relation[k] for k in ("same_as_start_year","different_from_start_year","cross_calendar_year_window")},
            "checks":checks,"scope":scope}

def evaluate(c,run,report,latest,*,as_of=None):
    if report.get("procurement_sme",{}).get("status")!="OBSERVED":
        return {"status":"FAILED","missing":"official SME notices with budget and dates"}
    doc=latest(c,"procurement_sme");today=as_of or datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
    if not doc:
        return {"status":"FAILED","missing":"current official source snapshot"}
    rows=[];historical=[];snapshot=[];active=0;stored=0;checks=[];historical_checks=[]
    verified=verified_snapshot(c,"procurement_sme",report["procurement_sme"],doc)
    if verified is None:
        return {"status":"FAILED","missing":"verified complete SME notice snapshot"}
    for sec,loc,raw in verified:
        r=json.loads(raw);stored+=1
        ev=evidence(c,doc,loc,raw,sec)
        snapshot.append((r,ev))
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
    from core.usability import record
    calendar=publication_calendar(c,run,snapshot,today,record)
    return {"publication_calendar":calendar,"status":"PARTIAL_Z3" if checks and all(x["matched"] for x in checks) else ("INVENTORY_ONLY" if not active else "FAILED"),
            "notices":stored,"active_notices":active,"checks":checks,"historical_notices":len(historical),"historical_checks":historical_checks,"historical_status":"DIAGNOSTIC_Z3" if historical_checks and all(x["matched"] for x in historical_checks) else "NO_MODEL","coverage_date":today,"scope":"SME agency only, published dates not proof of open tender or award",
            "missing":"actual open status, full tender terms, eligibility, award and delivery costs"}


def lookup_notice(c,raw_sha,case,year_roc,as_of):
    """Read a dated observation, not an active bidding or award determination."""
    if not isinstance(raw_sha,str) or not re.fullmatch(r"[0-9a-f]{64}",raw_sha):
        raise ValueError("explicit raw SHA256 required")
    if not isinstance(case,str) or not case or case.strip()!=case or len(case)>80 or any(ord(ch)<32 for ch in case):
        raise ValueError("exact official case identifier required")
    if type(year_roc) is not int or not 1<=year_roc<=999:
        raise ValueError("explicit ROC plan year required")
    cut=date.fromisoformat(as_of)
    scope="Listed announcement window and planned amount only; not verified open status, eligibility, live terms, award or payment"
    key="procurement_sme"
    docs={}
    for doc,h,header in c.execute("""SELECT id,sha256,metadata FROM documents WHERE source_id=?
        AND external_id='snapshot' AND raw_sha256=? ORDER BY fetched_at DESC,id""",(key,raw_sha)):
        try:
            meta=json.loads(header)
            if meta.get("source_url")!=URL:continue
            sections=verified_snapshot(c,key,{"raw_sha256":raw_sha,"rows":meta.get("rows")},doc,historical=True)
            if sections is None:continue
            # Pre-locator archives may be kept for ordinary daily checks, not
            # reported as exact original-row observations.
            values=[(sec,loc,json.loads(raw)) for sec,loc,raw in sections]
            locs=[row.get("source_locator","") for _,_,row in values]
            if (not all(isinstance(loc,str) and re.fullmatch(r"(?:root|data|Data|records|Records|result|Result)\[(?:0|[1-9][0-9]*)\]",loc) for loc in locs)
                or len(set(locs))!=len(locs)):
                continue
            docs.setdefault(h,(doc,values))
        except (TypeError,ValueError,AttributeError):
            continue
    if len(docs)!=1:return {"status":"SOURCE_UNAVAILABLE","scope":scope}
    doc,rows=next(iter(docs.values()))
    matches=[]
    for sec,loc,row in rows:
        if row.get("case")!=case:continue
        try:
            lower,upper,plan=notice_calendar_values(row)
        except (KeyError,TypeError,ValueError):
            return {"status":"UNVERIFIABLE_NOTICE","scope":scope}
        if plan==year_roc:matches.append((sec,loc,row,lower,upper))
    if not matches:return {"status":"NOT_FOUND","scope":scope}
    if len(matches)!=1:return {"status":"AMBIGUOUS_CASE","scope":scope}
    sec,loc,row,lower,upper=matches[0]
    if cut<lower:return {"status":"BEFORE_ANNOUNCEMENT_WINDOW","scope":scope}
    state="WITHIN_LISTED_DATES" if cut<=upper else "AFTER_LISTED_DATES"
    lo,hi,asked,y=z3.Ints("sme_notice_start sme_notice_end sme_notice_query sme_plan_year")
    listed=z3.Bool("within_listed_notice_dates")
    solver=z3.Solver()
    solver.add(lo==lower.toordinal(),hi==upper.toordinal(),asked==cut.toordinal(),y==year_roc+1911,
               listed==z3.And(lo<=asked,asked<=hi))
    if solver.check()!=z3.sat:return {"status":"UNVERIFIABLE_NOTICE","scope":scope}
    solver.add(z3.Or(listed!=z3.BoolVal(cut<=upper),y!=year_roc+1911))
    if solver.check()!=z3.unsat:return {"status":"UNVERIFIABLE_NOTICE","scope":scope}
    return {"status":state,"case":case,"title":row["title"],"plan_year_roc":year_roc,
            "plan_year_gregorian":year_roc+1911,"listed_start":str(lower),"listed_end":str(upper),
            "planned_amount_twd":row["planned_amount_twd"],"as_of":cut.isoformat(),
            "provenance":{"url":URL,"raw_sha256":raw_sha,"document_id":doc,"section_id":sec,"locator":loc,
                          "original_json_location":row["source_locator"]},"scope":scope}
