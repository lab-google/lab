"""Official historical tender and award observations. Never turn awards into live bids."""
import csv,io,json,re,unicodedata
from collections import defaultdict
from datetime import date,datetime
from zoneinfo import ZoneInfo
from core.official_finance import date_value
from core.db import digest,evidence
from core.decision import V,N,O,C,analyze,profit_ir

URLS={
 "procurement_gpa_tender":"https://web.pcc.gov.tw/tps/tp/OpenData/downloadFile?fileName=GPAtender_20241201.json",
 "procurement_gpa_award":"https://web.pcc.gov.tw/tps/tp/OpenData/downloadFile?fileName=GPAaward_20241201.json",
 "procurement_mof_award":"https://www.mof.gov.tw/download/8543c23e10654a609410c8be25d2bb04",
}
CATALOG={"procurement_gpa_tender":"https://data.gov.tw/dataset/172020","procurement_gpa_award":"https://data.gov.tw/dataset/172023","procurement_mof_award":"https://data.gov.tw/dataset/8345"}

ARCHIVE_VERSION=4

def clean(value):return unicodedata.normalize("NFKC",str(value or "")).strip()
def money(value):
    s=clean(value)
    if not re.fullmatch(r"(?:[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.0{1,2})?",s):return None
    s=s.replace(",","")
    v=int(s.split(".")[0])
    return v if v>0 else None
def day(value):
    try:return date_value(clean(value).split("T")[0].split(" ")[0]).isoformat()
    except ValueError:return None

def unique_fields(items):
    fields={}
    for key,value in items:
        name=clean(key)
        if name in fields:
            raise ValueError("ambiguous procurement field")
        fields[name]=value
    return fields


def award_amount(row):
    fields=[row[k] for k in ("總決標金額(元)","總決標金額") if k in row and clean(row[k])]
    values=[money(value) for value in fields]
    if len(values)>1 and (None in values or len(set(values))!=1):
        raise ValueError("conflicting award amount columns")
    return values[0] if values else None


def parse(raw,key):
    for enc in ("utf-8-sig","cp950"):
        try:t=raw.decode(enc);break
        except UnicodeDecodeError:continue
    else:raise ValueError("unknown procurement encoding")
    if key=="procurement_mof_award":
        r=csv.reader(io.StringIO(t),strict=True)
        try:
            header=next(r,None)
            if not header:
                raise ValueError("missing CSV header")
            names=list(unique_fields((name,None) for name in header))
            if "" in names:
                raise ValueError("missing CSV field name")
            obj=[]
            for row in r:
                if not row:
                    continue
                # Official MOF exports may append a blank separator after
                # the last named field. Never ignore an unnamed value.
                if len(row)<len(names) or any(clean(value) for value in row[len(names):]):
                    raise ValueError("procurement CSV row does not match header")
                obj.append(dict(zip(names,row)))
        except csv.Error as exc:
            raise ValueError("invalid procurement CSV") from exc
    else:
        obj=json.loads(t,object_pairs_hook=unique_fields)
        if isinstance(obj,dict):
            lists=[obj[k] for k in ("data","Data","records","Records","result","Result") if isinstance(obj.get(k),list)]
            if len(lists)!=1:raise ValueError("unknown GPA JSON wrapper")
            obj=lists[0]
    if not isinstance(obj,list):raise ValueError("invalid GPA rows")
    rows=[]
    for r in obj:
        if not isinstance(r,dict):continue
        agency,case,title=(clean(r.get(k)) for k in ("機關名稱","標案案號","標案名稱"))
        if not all((agency,case,title)):continue
        base={"agency":agency,"case":case,"title":title,"category":clean(r.get("標的分類")),"method":clean(r.get("招標方式"))}
        if key=="procurement_gpa_tender":
            deadline=day(r.get("截標日期"))
            if deadline:rows.append({**base,"deadline":deadline,"kind":"tender"})
        else:
            award=award_amount(r)
            dt=day(r.get("決標日期"))
            if award is not None and dt:
                rows.append({**base,"award_twd":award,"award_date":dt,
                    "budget_twd":money(r.get("預算金額")),"kind":"award",
                    "award_sequence":clean(r.get("決標/無法決標序號")),
                    "publication_date":day(r.get("決標公告日期")),
                    "reserve_price_twd":money(r.get("底價金額"))})
    if not rows:raise ValueError("no recognized procurement rows")
    return rows

def exact_join(tenders,awards):
    t=defaultdict(list);a=defaultdict(list)
    def key(r):return (r["agency"],r["case"],r["title"])
    for r in tenders:t[key(r)].append(r)
    for r in awards:a[key(r)].append(r)
    pairs=[];ambiguous=0
    for k in sorted(t.keys()&a.keys()):
        if len(t[k])!=1 or len(a[k])!=1:
            ambiguous+=1;continue
        if t[k][0]["deadline"]<=a[k][0]["award_date"]:pairs.append((t[k][0],a[k][0]))
    return pairs,ambiguous

def evaluate(c,run,report,latest,record,*,as_of=None):
    today=as_of or datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
    cutoff=date.fromisoformat(today).toordinal()
    rows={};checks=[];unverified=[]
    for key in URLS:
        rows[key]=[]
        receipt=report.get(key,{})
        if receipt.get("status")!="OBSERVED":continue
        doc=latest(c,key)
        try:
            meta=c.execute("SELECT sha256,metadata FROM documents WHERE id=? AND source_id=? AND raw_sha256=? AND system_to IS NULL",
                           (doc,key,receipt["raw_sha256"])).fetchone()
            count=receipt["rows"]
            records=list(c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)))
            if not meta or type(count) is not int or count<=0 or len(records)!=count or json.loads(meta[1])["rows"]!=count:
                raise ValueError("unverified archive count")
            by_position={loc:(sec,raw) for sec,loc,raw in records}
            ordered=[by_position[str(i)] for i in range(count)]
            parsed=[json.loads(raw) for sec,raw in ordered]
            if digest([ARCHIVE_VERSION,receipt["raw_sha256"],parsed])!=meta[0]:
                raise ValueError("unverified archive content")
        except (TypeError,ValueError,KeyError):
            unverified.append(key)
            continue
        rows[key]=[{**r,"evidence_id":evidence(c,doc,str(i),raw,sec)}
                   for i,(r,(sec,raw)) in enumerate(zip(parsed,ordered))]
    pairs,ambiguous=exact_join(rows["procurement_gpa_tender"],rows["procurement_gpa_award"])
    from core.procurement_award_timeline import eligible_award_observations,evaluate as evaluate_timeline
    observed=[{**award,"related_evidence":[tender["evidence_id"]]} for tender,award in pairs]
    observed.extend(rows["procurement_mof_award"])
    bounded,excluded=eligible_award_observations(observed,today,require_budget=False)
    # Keep the publication boundary in the persisted IR, not only in a report
    # filter. Award amounts are neither cash receipts nor live bids.
    for offset in range(0,len(bounded),128):
        options=[];evs=[]
        for i,r in enumerate(bounded[offset:offset+128]):
            evs.extend(r["refs"])
            options.append(O("and",O("eq",V("selection"),N(i)),
                O("eq",V("publication_day"),N(r["notice"])),
                O("le",V("payment"),N(r["award"]))))
        ir=profit_ir(variables={"selection":"int","payment":"real","cost":"real","publication_day":"int"},constraints=[
            C(O("or",*options),evs,"historical publicly posted awarded amount, not payment confirmation"),
            C(O("le",V("publication_day"),N(cutoff)),assumption="as-of analysis cutoff"),
            C(O("ge",V("payment"),N(0)),assumption="nonnegative hypothetical receipts"),
            C(O("ge",V("cost"),N(0)),assumption="historical delivery costs unknown")],
            objective=O("sub",V("payment"),V("cost")),evidence=evs,scope="HISTORICAL",
            missing=["actual payment","delivery cost","contract performance and adjustments"])
        checks.extend(analyze(c,run,"procurement_history",str(offset//128),ir)["checks"])
    timeline=evaluate_timeline(c,run,rows["procurement_mof_award"],today,record)
    status=("DIAGNOSTIC_Z3" if all(x["matched"] for x in checks) else "FAILED") if checks else (
        "INVENTORY_ONLY" if any(rows.values()) else "FAILED")
    return {"status":status,"as_of":today,"historical_awards_excluded":excluded,
       "mof_publication_timeline":timeline,
       "unverified_archives":unverified,"source_rows":{k:len(v) for k,v in rows.items()},"exact_tender_award_joins":len(pairs),
       "ambiguous_joins_excluded":ambiguous,"historical_awards_modeled":len(bounded),"checks":checks,
       "tenders_with_future_deadline":sum(r["deadline"]>=today for r in rows["procurement_gpa_tender"]),
       "missing":"live national tender coverage, detailed qualification, delivery costs and actual settlement"}
