"""TAIFEX exchange schedules, separate from broker cost and customer collateral."""
from datetime import date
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

def evaluate(c,run,report,record,latest):
    by_source={};all_checks=[]
    for key,fields in FIELDS.items():
        src=report.get(key,{})
        doc=latest(c,key) if src.get("status")=="OBSERVED" else None
        output={"status":"SOURCE_UNAVAILABLE","source_url":URLS[key],"normalized_rows":[],"blank_placeholders":0,"malformed_rows":0}
        by_source[key]=output
        if not doc:
            continue
        matched=c.execute("SELECT sha256 FROM documents WHERE id=? AND source_id=? AND external_id='snapshot' AND raw_sha256=? AND system_to IS NULL",
                          (doc,key,src.get("raw_sha256"))).fetchone()
        if not matched or type(src.get("rows")) is not int or src["rows"]<=0:
            output["reason"]="snapshot_receipt_mismatch"
            continue
        archived=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY locator",(doc,)).fetchall()
        # Proofs must use the complete indexed feed bound by this run's receipt,
        # including the blank placeholders that affect source completeness.
        if len(archived)!=src["rows"] or {row[1] for row in archived}!={str(i) for i in range(len(archived))}:
            output["reason"]="incomplete_snapshot_sections"
            continue
        ordered=sorted(archived,key=lambda item:int(item[1]))
        try:
            decoded=[json.loads(raw) for _,_,raw in ordered]
            if digest(archive_payload(key,src["raw_sha256"],decoded))!=matched[0]:
                raise ValueError("archived rows differ")
        except (ValueError,KeyError,TypeError):
            output["reason"]="unverified_snapshot_content"
            continue
        candidates={};ambiguous=set();checks=[]
        for (sec,loc,raw),decoded_row in zip(ordered,decoded):
            try:
                row=parse(decoded_row,key)
                if row is None:
                    output["blank_placeholders"]+=1;continue
                label,day,category,vals=row;identity=(label,day)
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
        output["status"]="DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) and not ambiguous and not output["malformed_rows"] else "FAILED"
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
