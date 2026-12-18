"""TAIFEX exchange schedules, separate from broker cost and customer collateral."""
from datetime import date,datetime
from zoneinfo import ZoneInfo
from fractions import Fraction
import json
import re
import z3

from core.db import digest,evidence

BASE="https://openapi.taifex.com.tw/v1/"
URLS={
    "taifex_index_margin":BASE+"IndexFuturesAndOptionsMargining",
    "taifex_fee_schedule":BASE+"FuturesAndOptionsFeeSchedule",
}
FIELDS={
    "taifex_index_margin":("ClearingMargin","MaintenanceMargin","InitialMargin"),
    "taifex_fee_schedule":("TransactionFee","ClearingFee","SettlementFee","FuturesTransactionTaxRate"),
}


def archive_payload(key,raw_sha,rows):
    return ["taifex-public-schedule-v2",key,raw_sha,rows]


def value(raw):
    s=str(raw).strip()
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?",s):
        raise ValueError("missing or malformed published rate")
    return Fraction(s.replace(",",""))


def parse(row,key):
    if key=="taifex_fee_schedule" and row=={"Contract":""}:
        return None   # Documented feed includes empty contract placeholders.
    label=row["Contract"]
    if not isinstance(label,str) or not label.strip():
        raise ValueError("missing contract")
    label=label.strip()
    vals=tuple(value(row[x]) for x in FIELDS[key])
    if key=="taifex_fee_schedule":
        if not re.fullmatch(r"[A-Z0-9]{1,16}",label) or vals[-1]>1:
            raise ValueError("invalid contract or tax fraction")
        return label,None,"exchange_fee_components",vals
    stamp=str(row["Date"])
    if not re.fullmatch(r"[0-9]{8}",stamp):
        raise ValueError("invalid margin reporting date")
    day=date.fromisoformat(stamp[:4]+"-"+stamp[4:6]+"-"+stamp[6:])
    category="option_risk_parameter" if re.search(r"風險保證金\([ABC]\)值",label) else "published_margin_levels"
    return label,day.isoformat(),category,vals


def option_risk_comparisons(c, run, rows, record):
    """Group complete official parameter triplets; do not infer a customer's margin."""
    key="taifex_index_margin"
    groups={}
    for row in rows:
        if row["kind"]!="option_risk_parameter":continue
        match=re.fullmatch(r"(.+?)風險保證金\(([ABC])\)值",row["contract"])
        if not match:continue
        groups.setdefault((match[1],row["report_date"]),{})[match[2]]=row
    results=[];checks=[]
    incomplete=0
    for (product,day),members in sorted(groups.items()):
        if set(members)!={"A","B","C"}:
            incomplete+=1;continue
        deps=[members[phase] for phase in "ABC"]
        references=[row["evidence_id"] for row in deps]
        solver=z3.Solver();contrasts={};mismatched=[]
        for field in FIELDS[key]:
            a,b,c_value=[Fraction(row["published"][field]) for row in deps]
            va,vb,vc=z3.Reals(" ".join(f"{field}_{phase}" for phase in "ABC"))
            solver.add(*(var==z3.RealVal(str(value)) for var,value in zip((va,vb,vc),(a,b,c_value))))
            differences=(a-b,b-c_value)
            contrasts[field]={"a_minus_b":str(differences[0]),"b_minus_c":str(differences[1])}
            mismatched.extend((va-vb!=z3.RealVal(str(differences[0])),vb-vc!=z3.RealVal(str(differences[1]))))
        solver.add(z3.Or(*mismatched))
        check=record(c,run,"futures",f"{key}:option_triplet:{product}:{day}",solver,"UNSAT",references,
                     "same-product same-date official A/B/C parameter differences only; not customer margin")
        checks.append(check)
        if check["matched"]:
            results.append({"product":product,"report_date":day,"parameter_differences":contrasts,
                            "evidence_ids":references})
    return results,incomplete,checks

def schedule_sections(c,doc,key,sha,count,*,historical=False):
    sql=("SELECT d.sha256,d.metadata,s.url,s.status FROM documents d JOIN sources s "
         "ON s.id=d.source_id WHERE d.id=? AND d.source_id=? "
         "AND d.external_id='snapshot' AND d.raw_sha256=?")
    entry=c.execute(sql+("" if historical else " AND d.system_to IS NULL"),(doc,key,sha)).fetchone()
    if not entry or type(count) is not int or not 0<count<=100000:
        return None,"snapshot_receipt_mismatch"
    official_url=URLS.get(key)
    try:metadata=json.loads(entry[1])
    except (TypeError,ValueError):metadata=None
    if (not official_url or entry[2]!=official_url or not isinstance(metadata,dict)
            or metadata.get("source_url")!=official_url or type(metadata.get("rows")) is not int
            or metadata["rows"]!=count or (not historical and entry[3]!="FETCHED")):
        return None,"snapshot_official_source_mismatch"
    archived=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? LIMIT ?",
                       (doc,count+1)).fetchall()
    if len(archived)!=count or {item[1] for item in archived}!={str(i) for i in range(count)}:
        return None,"incomplete_snapshot_sections"
    ordered=sorted(archived,key=lambda item:int(item[1]))
    try:
        decoded=[json.loads(raw) for _,_,raw in ordered]
        if not all(isinstance(row,dict) for row in decoded) or digest(archive_payload(key,sha,decoded))!=entry[0]:
            raise ValueError("archived rows differ")
    except (ValueError,TypeError):
        return None,"unverified_snapshot_content"
    return list(zip(ordered,decoded)),None


def capture_day(c,doc):
    row=c.execute("SELECT fetched_at FROM documents WHERE id=?",(doc,)).fetchone()
    try:
        stamp=datetime.fromisoformat(row[0])
        if stamp.utcoffset() is not None:
            return stamp.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()
    except (TypeError,ValueError,OverflowError):
        pass
    return None


def lookup_schedule(c,key,snapshot,contract,report_date=None):
    """Read one exact published row, never a live quote or client cost."""
    if key not in FIELDS or not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("a known schedule and explicit SHA-256 are required")
    if not isinstance(contract,str) or not contract or contract.strip()!=contract or len(contract)>120:
        raise ValueError("exact published contract label is required")
    if key=="taifex_fee_schedule":
        if report_date is not None or not re.fullmatch(r"[A-Z0-9]{1,16}",contract):
            raise ValueError("fee rows require an exact contract code and have no report date")
    else:
        if not isinstance(report_date,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",report_date):
            raise ValueError("margin rows require their exact report date")
        date.fromisoformat(report_date)
    docs=c.execute("""SELECT id,sha256,metadata FROM documents WHERE source_id=?
        AND external_id='snapshot' AND raw_sha256=? ORDER BY fetched_at DESC,id""",(key,snapshot)).fetchall()
    verified={};captures=[]
    for doc,version,rawmeta in docs:
        try:
            meta=json.loads(rawmeta)
            if meta.get("source_url")!=URLS[key]:continue
            sections,_=schedule_sections(c,doc,key,snapshot,meta.get("rows"),historical=True)
            if sections is not None:
                if key=="taifex_index_margin":
                    day=capture_day(c,doc)
                    if day is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
                    captures.append(day)
                verified.setdefault(version,(doc,sections))
        except (ValueError,TypeError,AttributeError):continue
    if len(verified)!=1:return {"status":"SNAPSHOT_UNAVAILABLE"}
    if captures and report_date>min(captures):return {"status":"NO_OBSERVATION"}
    doc,sections=next(iter(verified.values()))
    found=[]
    for (sec,loc,_),row in sections:
        label=row.get("Contract")
        if not isinstance(label,str) or label.strip()!=contract:continue
        if key=="taifex_index_margin" and str(row.get("Date"))!=report_date.replace("-",""):continue
        try:recorded=parse(row,key)
        except (ValueError,KeyError,TypeError,ZeroDivisionError):
            return {"status":"INVALID_OBSERVATION"}
        if recorded is not None:found.append((sec,loc,recorded))
    if len(found)!=1:
        return {"status":"AMBIGUOUS_OBSERVATION" if found else "NO_OBSERVATION"}
    sec,loc,(_,day,category,values)=found[0]
    nums=z3.Reals(" ".join(FIELDS[key]));solver=z3.Solver();solver.set(timeout=5000)
    known=[x==z3.RealVal(str(value)) for x,value in zip(nums,values)]
    constraints=[x>=0 for x in nums]
    if key=="taifex_index_margin":constraints.extend((nums[0]<=nums[1],nums[1]<=nums[2]))
    else:constraints.append(nums[-1]<=1)
    solver.add(*known)
    if solver.check(z3.And(*constraints))!=z3.sat or solver.check(z3.Not(z3.And(*constraints)))!=z3.unsat:
        return {"status":"UNVERIFIED_OBSERVATION"}
    return {"status":"VERIFIED_ARCHIVED_SCHEDULE_ROW","contract":contract,"report_date":day,"kind":category,
            "published":dict(zip(FIELDS[key],map(str,values))),
            "provenance":{"url":URLS[key],"raw_sha256":snapshot,"document_id":doc,"section_id":sec,"original_position":int(loc)},
            "scope":"Published exchange schedule row only; margin A/B/C are parameters, not account collateral; fees are not broker costs or current offers"}


def evaluate(c,run,report,record,latest):
    by_source={};all_checks=[]
    for key,fields in FIELDS.items():
        src=report.get(key,{})
        doc=latest(c,key) if src.get("status")=="OBSERVED" else None
        output={"status":"SOURCE_UNAVAILABLE","source_url":URLS[key],"normalized_rows":[],"blank_placeholders":0,"malformed_rows":0}
        by_source[key]=output
        if not doc:
            continue
        if "document_id" in src and src["document_id"]!=doc:
            output["reason"]="snapshot_receipt_mismatch"
            continue
        entries,reason=schedule_sections(c,doc,key,src.get("raw_sha256"),src.get("rows"))
        if reason:
            output["reason"]=reason
            continue
        capture=None
        if key=="taifex_index_margin":
            capture=capture_day(c,doc)
            if capture is None:
                output["reason"]="unverified_capture_date"
                continue
            output["capture_date_taipei"]=capture
            output["post_capture_rows"]=0
        candidates={};ambiguous=set();checks=[]
        for (sec,loc,raw),decoded_row in entries:
            try:
                row=parse(decoded_row,key)
                if row is None:
                    output["blank_placeholders"]+=1;continue
                label,day,category,vals=row;identity=(label,day)
                if capture and day>capture:
                    output["post_capture_rows"]+=1
                    continue
                if identity in candidates and candidates[identity][2]!=row:
                    ambiguous.add(identity)
                candidates.setdefault(identity,(sec,loc,row,raw))
            except (ValueError,KeyError,TypeError,ZeroDivisionError):
                output["malformed_rows"]+=1
        for identity,(sec,loc,(label,day,category,vals),raw) in candidates.items():
            if identity in ambiguous:continue
            # Keep the full source-specific rows. Option scenario A/B/C is not
            # a direct cash requirement. Exchange components are not summed or
            # relabelled as a broker's customer fee, nor asserted current.
            ev=evidence(c,doc,loc,raw,sec)
            output["normalized_rows"].append({
                "contract":label,"report_date":day,"kind":category,
                "published":dict(zip(fields,map(str,vals))),"evidence_id":ev,
            })
            q=z3.Reals(" ".join(fields));solver=z3.Solver()
            solver.add(*(var==z3.RealVal(str(n)) for var,n in zip(q,vals)))
            if key=="taifex_index_margin":
                solver.add(z3.Or(q[0]<0,q[1]<q[0],q[2]<q[1]))
                description="exchange margin tier ordering; option A/B/C rows are only formula parameters"
            else:
                solver.add(z3.Or(q[0]<0,q[1]<0,q[2]<0,q[3]<0,q[3]>1))
                description="separate exchange components and published tax fraction; no customer fee or tax base"
            checks.append(record(c,run,"futures",key+":"+loc,solver,"UNSAT",[ev],description))
        if key=="taifex_index_margin":
            groups,incomplete,group_checks=option_risk_comparisons(c,run,output["normalized_rows"],record)
            output["option_risk_comparisons"]=groups
            output["option_risk_incomplete_triplets"]=incomplete
            checks+=group_checks
        output["ambiguous_identities"]=len(ambiguous)
        output["checks"]=len(checks)
        output["status"]="DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) and not ambiguous and not output["malformed_rows"] and not output.get("post_capture_rows") else "FAILED"
        if output["status"]!="DIAGNOSTIC_Z3":
            output["normalized_rows"]=[]
            if key=="taifex_index_margin":output["option_risk_comparisons"]=[]
        all_checks+=checks
    if all(x["status"]=="DIAGNOSTIC_Z3" for x in by_source.values()):
        status="DIAGNOSTIC_Z3"
    elif any(x["status"]=="DIAGNOSTIC_Z3" for x in by_source.values()):
        status="PARTIAL_Z3"
    else:
        status="FAILED"
    return {"status":status,"sources":by_source,"checks":all_checks,
            "scope":"published exchange schedules only; no margin estimate, executable quote or realized cash flow",
            "missing":"broker commissions and add-ons, account eligibility, tax basis, live pricing and complete settlement"}
