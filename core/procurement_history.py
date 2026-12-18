"""Official historical tender and award observations. Never turn awards into live bids."""
import csv,io,json,re,unicodedata
from collections import defaultdict
from datetime import date,datetime,time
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

ARCHIVE_VERSION=6
MOF_ARCHIVE_VERSION=7

def archive_version(key):return MOF_ARCHIVE_VERSION if key=="procurement_mof_award" else ARCHIVE_VERSION

def clean(value):return unicodedata.normalize("NFKC",str(value or "")).strip()
def money(value):
    s=clean(value)
    if not re.fullmatch(r"(?:[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.0{1,2})?",s):return None
    s=s.replace(",","")
    v=int(s.split(".")[0])
    return v if v>0 else None
def day(value):
    # Keep the provider's printed date, but do not ignore a malformed time
    # suffix or silently join a fabricated date to a real procurement record.
    m=re.fullmatch(r"([0-9]{7,8}|[0-9]{2,4}([/.-])[0-9]{1,2}\2[0-9]{1,2})"
                   r"(?:[ T]([0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-5][0-9])?))?",clean(value))
    if not m:return None
    try:
        if m[3]:
            parsed_time=time.fromisoformat(m[3])
            offset=parsed_time.utcoffset()
            if offset is not None and abs(offset.total_seconds())>14*3600:return None
        return date_value(m[1]).isoformat()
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
        r=csv.reader(io.StringIO(t,newline=""),strict=True)
        try:
            header=next(r,None)
            if not header:
                raise ValueError("missing CSV header")
            names=list(unique_fields((name,None) for name in header))
            if "" in names:
                raise ValueError("missing CSV field name")
            obj=[]
            while True:
                first=r.line_num+1
                row=next(r,None)
                if row is None:break
                if not row:continue
                # Official MOF exports may append a blank separator after
                # the last named field. Never ignore an unnamed value.
                if len(row)<len(names) or any(clean(value) for value in row[len(names):]):
                    raise ValueError("procurement CSV row does not match header")
                obj.append((f"csv:lines:{first}-{r.line_num}",dict(zip(names,row))))
        except csv.Error as exc:
            raise ValueError("invalid procurement CSV") from exc
    else:
        obj=json.loads(t,object_pairs_hook=unique_fields)
        if isinstance(obj,dict):
            lists=[obj[k] for k in ("data","Data","records","Records","result","Result") if isinstance(obj.get(k),list)]
            if len(lists)!=1:raise ValueError("unknown GPA JSON wrapper")
            obj=lists[0]
    if not isinstance(obj,list):raise ValueError("invalid GPA rows")
    located=obj if key=="procurement_mof_award" else [(f"json:index:{i}",row) for i,row in enumerate(obj)]
    rows=[]
    for source_locator,r in located:
        if not isinstance(r,dict):continue
        agency,case,title=(clean(r.get(k)) for k in ("機關名稱","標案案號","標案名稱"))
        if not all((agency,case,title)):continue
        base={"source_locator":source_locator,"agency":agency,"case":case,"title":title,"category":clean(r.get("標的分類")),"method":clean(r.get("招標方式"))}
        if key=="procurement_gpa_tender":
            deadline=day(r.get("截標日期"))
            if deadline:rows.append({**base,"deadline":deadline,"kind":"tender"})
        else:
            award=award_amount(r)
            dt=day(r.get("決標日期"))
            sequence=clean(r.get("決標/無法決標序號"))
            # An identifiable MOF revision with incomplete fields still bears
            # on which value was publicly supported for this case and sequence.
            if (award is not None and dt) or (key=="procurement_mof_award" and sequence):
                rows.append({**base,"award_twd":award,"award_date":dt,
                    "budget_twd":money(r.get("預算金額")),"kind":"award",
                    "award_sequence":sequence,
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

def verified_archive(c,key,doc,sha,count=None,*,current=False):
    """Use the indexed archive only when its entire source-located row set verifies."""
    meta=c.execute("""SELECT sha256,metadata,system_to FROM documents
        WHERE id=? AND source_id=? AND external_id='snapshot' AND raw_sha256=?""",(doc,key,sha)).fetchone()
    if not meta or (current and meta[2] is not None):raise ValueError("unverified archive")
    try:
        info=json.loads(meta[1])
        rows=info["rows"]
        if type(rows) is not int or rows<=0 or (count is not None and (type(count) is not int or count!=rows)):
            raise ValueError("unverified archive count")
        stored=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
        if len(stored)!=rows:raise ValueError("unverified archive count")
        def position(item):
            loc=item[1]
            if key=="procurement_mof_award":
                check=re.fullmatch(r"csv:lines:([1-9][0-9]*)-([1-9][0-9]*)",loc)
                if not check or int(check[1])>int(check[2]):raise ValueError("not a CSV locator")
            else:
                check=re.fullmatch(r"json:index:(0|[1-9][0-9]*)",loc)
                if not check:raise ValueError("not a JSON locator")
            return int(check[1])
        ordered=sorted(stored,key=position)
        positions=[position(item) for item in ordered]
        if positions!=sorted(set(positions)):raise ValueError("ambiguous archive location")
        parsed=[(sid,loc,raw,json.loads(raw)) for sid,loc,raw in ordered]
        if any(row["source_locator"]!=loc for _,loc,_,row in parsed) or digest([archive_version(key),sha,[item[3] for item in parsed]])!=meta[0]:
            raise ValueError("unverified archive content")
        return parsed
    except (AttributeError,KeyError,TypeError,ValueError) as exc:
        raise ValueError("incomplete or altered procurement archive") from exc


def verified_mof_snapshot(c,snapshot):
    key="procurement_mof_award"
    version=c.execute("""SELECT d.id,d.fetched_at FROM documents d
        JOIN sources s ON s.id=d.source_id WHERE d.source_id=?
        AND d.external_id='snapshot' AND d.raw_sha256=? AND s.url=?
        AND CASE WHEN json_valid(d.metadata) THEN json_extract(d.metadata,'$.locator_version') END=?
        AND CASE WHEN json_valid(d.metadata) THEN json_extract(d.metadata,'$.source_url') END=?
        ORDER BY d.fetched_at DESC,d.id LIMIT 1""",(key,snapshot,URLS[key],archive_version(key),URLS[key])).fetchone()
    if version is None:return None
    doc,fetched_at=version
    try:
        archived=verified_archive(c,key,doc,snapshot)
        fetched=datetime.fromisoformat(fetched_at)
        if fetched.utcoffset() is None or any(sec!=digest([doc,loc]) for sec,loc,_,_ in archived):
            raise ValueError("unverified archive time or location")
    except (TypeError,ValueError,OverflowError):
        return None
    return doc,fetched,archived


def lookup_mof_award(c,snapshot,agency,case,sequence,as_of):
    """Read a historical announcement without treating it as a completed payment."""
    import z3
    from core.procurement_award_timeline import eligible_award_observations
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("snapshot must be a SHA-256")
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):
        raise ValueError("as-of must be YYYY-MM-DD")
    cutoff=date.fromisoformat(as_of)
    identity=tuple(clean(x) for x in (agency,case,sequence))
    if any(not x or len(x)>160 for x in identity):raise ValueError("invalid procurement case identity")
    key="procurement_mof_award"
    source=verified_mof_snapshot(c,snapshot)
    if source is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,fetched,archived=source
    if cutoff>fetched.astimezone(ZoneInfo("Asia/Taipei")).date():
        return {"status":"CUTOFF_AFTER_SNAPSHOT"}
    matches=[{**row,"evidence_id":sid} for sid,_,_,row in archived
             if (row["agency"],row["case"],row.get("award_sequence"))==identity]
    usable,excluded=eligible_award_observations(matches,as_of,require_budget=False)
    if not usable:
        return {"status":"AMBIGUOUS_OBSERVATION" if excluded.get("ambiguous") else "NO_PUBLIC_OBSERVATION"}
    [row]=usable
    award,notice,amount,lag=z3.Ints("award_day notice_day published_amount notice_lag")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(award==row["award_date"],notice==row["notice"],amount==row["award"],lag==notice-award)
    invalid=z3.Or(notice>cutoff.toordinal(),lag<0,lag!=row["notice"]-row["award_date"],amount<=0)
    if solver.check(invalid)!=z3.unsat or solver.check()!=z3.sat:
        return {"status":"UNVERIFIED_OBSERVATION"}
    refs=set(row["refs"])
    return {"status":"VERIFIED_HISTORICAL_OBSERVATION","as_of":as_of,"agency":identity[0],"case":identity[1],
            "award_sequence":identity[2],"award_date":date.fromordinal(row["award_date"]).isoformat(),
            "publication_date":date.fromordinal(row["notice"]).isoformat(),
            "notice_lag_days":row["notice"]-row["award_date"],"published_award_twd":row["award"],
            "published_budget_twd":row["budget"],"published_reserve_twd":row["reserve"],
            "provenance":{"url":URLS[key],"raw_sha256":snapshot,"document_id":doc,
                          "rows":[{"section_id":sid,"locator":loc} for sid,loc,_,_ in archived if sid in refs]},
            "scope":"historical publication recorded by the official archive; not evidence of payment, profit or a current bid"}


MOF_MONTH_SCOPE=("A sum of verified announcement amounts for unique case sequences within this archive, "
                 "grouped by publication month. Not coverage of all procurement, cash disbursement, savings or profit.")


def mof_publication_month_model(eligible,months,cutoff,record_count,amount_total):
    """Model exact publication-month membership and the amounts, including true zero selection."""
    import calendar
    import z3
    solver=z3.Solver();solver.set(timeout=5000)
    dates=[z3.Int(f"publication_day_{i}") for i in range(len(eligible))]
    amounts=[z3.Int(f"published_award_twd_{i}") for i in range(len(eligible))]
    for d,a,r in zip(dates,amounts,eligible):
        solver.add(d==r["notice"],a==r["award"])
    def total(terms):return z3.Sum(terms) if terms else z3.IntVal(0)
    bounds=[]
    wrong=[total(amounts)!=amount_total,z3.IntVal(len(eligible))!=record_count]
    for month in months:
        start=date.fromisoformat(month["month"]+"-01")
        end=start.replace(day=calendar.monthrange(start.year,start.month)[1])
        bounds.append((start.toordinal(),end.toordinal()))
        entries=[z3.And(d>=start.toordinal(),d<=end.toordinal()) for d in dates]
        wrong.extend((total([z3.If(p,1,0) for p in entries])!=month["record_count"],
                      total([z3.If(p,a,0) for p,a in zip(entries,amounts)])!=month["published_award_twd"]))
    for d,a,r in zip(dates,amounts,eligible):
        wrong.extend((d>cutoff.toordinal(),d<r["award_date"],a<=0,
                      total([z3.If(z3.And(d>=lo,d<=hi),1,0) for lo,hi in bounds])!=1))
    return solver,z3.Or(*wrong)


def lookup_mof_publication_summary(c,snapshot,agency,as_of):
    """Read a versioned, month-by-publication ledger from the exact MOF archive."""
    import z3
    from core.procurement_award_timeline import eligible_award_observations
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("snapshot must be a SHA-256")
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):
        raise ValueError("as-of must be YYYY-MM-DD")
    cutoff=date.fromisoformat(as_of)
    agency=clean(agency) if isinstance(agency,str) else ""
    if not agency or len(agency)>160:raise ValueError("exact agency name required")
    source=verified_mof_snapshot(c,snapshot)
    if source is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,fetched,archive=source
    captured=fetched.astimezone(ZoneInfo("Asia/Taipei")).date()
    if cutoff>captured:return {"status":"CUTOFF_AFTER_SNAPSHOT"}
    scope_rows=[(sid,loc,row) for sid,loc,_,row in archive if row["agency"]==agency]
    if not scope_rows:return {"status":"AGENCY_NOT_IN_ARCHIVE"}
    if len(scope_rows)>500:return {"status":"RESEARCH_BOUND_EXCEEDED"}
    source_rows={sid:(loc,row) for sid,loc,row in scope_rows}
    eligible,excluded=eligible_award_observations([{**row,"evidence_id":sid} for sid,_,row in scope_rows],
                                                   as_of,require_budget=False)
    by_month=defaultdict(list)
    for award in eligible:
        _,row=source_rows[award["refs"][0]]
        published=date.fromordinal(award["notice"]).isoformat()
        refs=set(award["refs"])
        by_month[published[:7]].append({"case":row["case"],"award_sequence":row["award_sequence"],
              "award_date":date.fromordinal(award["award_date"]).isoformat(),"publication_date":published,
              "published_award_twd":award["award"],"rows":[{"section_id":sid,"locator":loc}
                                                for sid,(loc,_) in source_rows.items() if sid in refs]})
    months=[{"month":month,"record_count":len(records),"published_award_twd":sum(r["published_award_twd"] for r in records),
             "records":sorted(records,key=lambda r:(r["publication_date"],r["case"],r["award_sequence"]))}
            for month,records in sorted(by_month.items())]
    total=sum(r["published_award_twd"] for r in months)
    solver,wrong=mof_publication_month_model(eligible,months,cutoff,len(eligible),total)
    if solver.check()!=z3.sat or solver.check(wrong)!=z3.unsat:
        return {"status":"UNVERIFIED_PUBLICATION_SUMMARY"}
    return {"status":"VERIFIED_ARCHIVED_PUBLICATION_SUMMARY","agency":agency,"as_of":as_of,
            "record_count":len(eligible),"published_award_twd":total,"months":months,"excluded":excluded,
            "provenance":{"url":URLS["procurement_mof_award"],"raw_sha256":snapshot,
                          "document_id":doc,"snapshot_capture_date_taipei":captured.isoformat()},
            "scope":MOF_MONTH_SCOPE}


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
            if type(receipt.get("rows")) is not int:raise ValueError("missing archive receipt count")
            archived=verified_archive(c,key,doc,receipt.get("raw_sha256"),receipt["rows"],current=True)
        except ValueError:
            unverified.append(key)
            continue
        rows[key]=[{**row,"evidence_id":evidence(c,doc,loc,raw,sid)} for sid,loc,raw,row in archived]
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
    # The top-level inventory can have valid amount-only models even when the
    # MOF cutoff/amount timeline proof fails. Do not report that as a full pass.
    if timeline.get("status")=="FAILED":status="FAILED"
    return {"status":status,"as_of":today,"historical_awards_excluded":excluded,
       "mof_publication_timeline":timeline,
       "unverified_archives":unverified,"source_rows":{k:len(v) for k,v in rows.items()},"exact_tender_award_joins":len(pairs),
       "ambiguous_joins_excluded":ambiguous,"historical_awards_modeled":len(bounded),"checks":checks,
       "tenders_with_future_deadline":sum(r["deadline"]>=today for r in rows["procurement_gpa_tender"]),
       "missing":"live national tender coverage, detailed qualification, delivery costs and actual settlement"}
