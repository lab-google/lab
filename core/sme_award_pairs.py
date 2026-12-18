"""Two official SME source snapshots, not a complete award or payment history."""
from collections import Counter,defaultdict
from fractions import Fraction
import json,re
import z3
from core.db import canonical,document,evidence,section
from core.official_procurement import ARCHIVE_SOURCES,decode_official_json,verified_snapshot

KEY="procurement_sme_award"
URL,ARCHIVE_VERSION=ARCHIVE_SOURCES[KEY]
CATALOG="https://data.gov.tw/dataset/16371"
BATCH=96
DETAIL_LIMIT=20
SCOPE="One published planned amount and one listed award amount, neither actual payment nor profit; no award publication date in this source"

def identity(row):
    year,case,title=(row.get(k) for k in ("計畫年度","案號","計畫名稱"))
    if not re.fullmatch(r"[1-9][0-9]{0,2}",str(year)):
        raise ValueError("bad plan year")
    if not isinstance(case,str) or not case.strip() or not isinstance(title,str) or not title.strip():
        raise ValueError("empty case key")
    return int(year),case.strip(),title.strip()

def award_value(row):
    raw=row.get("決標金額")
    if not re.fullmatch(r"[0-9]+",str(raw)) or int(raw)<=0:raise ValueError("missing positive award amount")
    return int(raw)

def store(c,raw,h):
    rows=decode_official_json(raw)
    if not isinstance(rows,list) or not rows or not any(isinstance(r,dict) and "決標金額" in r for r in rows):
        raise ValueError("unknown SME award schema")
    projected=[{**({k:r.get(k) for k in ("計畫年度","案號","計畫名稱","決標金額")} if isinstance(r,dict) else {}),
                "source_locator":f"root[{pos}]"} for pos,r in enumerate(rows)]
    doc,new=document(c,KEY,"snapshot",[ARCHIVE_VERSION,h,projected],h,{"rows":len(rows),"catalog":CATALOG,"source_url":URL})
    if new:
        for i,row in enumerate(projected):section(c,doc,str(i),canonical(row))
    return {"status":"OBSERVED","rows":len(rows),"raw_sha256":h,"document_id":doc,"semantic_rules":0}

def groups(sections,*,tender):
    found=defaultdict(list);rejected=0
    for sec,loc,raw in sections:
        row=json.loads(raw)
        try:key=identity(row["original"] if tender else row)
        except (AttributeError,ValueError,KeyError,TypeError):
            rejected+=1;continue
        found[key].append((row,sec,loc,raw))
    return found,rejected

def exact_archived_snapshot(c,key,raw_hash):
    if not isinstance(raw_hash,str) or not re.fullmatch(r"[a-f0-9]{64}",raw_hash):
        raise ValueError("explicit snapshot SHA-256 required")
    candidates=c.execute("""SELECT id,sha256,metadata FROM documents
        WHERE source_id=? AND external_id='snapshot' AND raw_sha256=?
        ORDER BY fetched_at DESC,id""",(key,raw_hash)).fetchall()
    by_version={}
    for doc,h,meta in candidates:
        try:rows=json.loads(meta)["rows"]
        except (ValueError,TypeError,KeyError):continue
        secs=verified_snapshot(c,key,{"raw_sha256":raw_hash,"rows":rows},doc,historical=True)
        if secs is not None:by_version.setdefault(h,(doc,secs))
    return next(iter(by_version.values())) if len(by_version)==1 else None


def lookup_pair(c,tender_sha,award_sha,year,case,title):
    """Read one explicit versioned pair without treating award rows as payments."""
    if type(year) is not int or not 1<=year<=999 or any(
        not isinstance(v,str) or not 1<=len(v)<=512 or v.strip()!=v for v in (case,title)):
        raise ValueError("exact ROC plan year, case number and title required")
    left=exact_archived_snapshot(c,"procurement_sme",tender_sha)
    right=exact_archived_snapshot(c,KEY,award_sha)
    if left is None or right is None:return {"status":"SNAPSHOTS_UNAVAILABLE"}
    key=(year,case,title)
    t=groups(left[1],tender=True)[0].get(key,[])
    w=groups(right[1],tender=False)[0].get(key,[])
    if len(t)>1 or len(w)>1:return {"status":"AMBIGUOUS_PAIR"}
    if not t or not w:return {"status":"NO_EXACT_PAIR"}
    trow,ts,tl,_=t[0];wrow,ws,wl,_=w[0]
    try:
        p=trow["planned_amount_twd"];a=award_value(wrow)
        if type(p) is not int or p<=0:raise ValueError("invalid planned amount")
    except (ValueError,KeyError,TypeError):return {"status":"AMOUNTS_UNAVAILABLE"}
    planned,award,gap=z3.Ints("archived_planned archived_award archived_gap")
    ratio=z3.Real("archived_award_ratio")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(planned==p,award==a,gap==award-planned,ratio*p==award)
    d=a-p;f=Fraction(a,p);asserted=z3.And(gap==d,ratio==z3.RealVal(str(f)))
    if solver.check(asserted)!=z3.sat or solver.check(z3.Not(asserted))!=z3.unsat:
        return {"status":"UNVERIFIED_PAIR"}
    return {"status":"VERIFIED_ARCHIVED_SME_PAIR","plan_year_roc":year,"case_number":case,"case_title":title,
            "planned_twd":p,"listed_award_twd":a,"difference_twd":d,"listed_award_over_planned":str(f),
            "provenance":{"planned":{"document_id":left[0],"raw_sha256":tender_sha,"section_id":ts,"locator":tl,
                                     "original_json_location":trow["source_locator"]},
                          "listed_award":{"document_id":right[0],"raw_sha256":award_sha,"section_id":ws,"locator":wl,
                                           "original_json_location":wrow["source_locator"]}},
            "scope":SCOPE,"publication_date_verified":False}


def evaluate(c,run,report,latest,record):
    tender_key="procurement_sme"
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in (KEY,tender_key)):
        return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    td,ad=(report[k].get("document_id") for k in (tender_key,KEY))
    if any(not isinstance(d,str) or not re.fullmatch(r"[0-9a-f]{64}",d) for d in (td,ad)):
        return {"status":"SOURCE_INCOMPLETE","reason":"unbound_snapshot_receipts","checks":[]}
    ts=verified_snapshot(c,tender_key,report[tender_key],td,historical=True)
    ars=verified_snapshot(c,KEY,report[KEY],ad,historical=True)
    if ts is None or ars is None:return {"status":"SOURCE_INCOMPLETE","checks":[]}
    tender,tr=groups(ts,tender=True);award,ar=groups(ars,tender=False)
    counts=Counter();pairs=[];details=[]
    for key,ts in sorted(tender.items()):
        ws=award.get(key,())
        if not ws:counts["tender_without_exact_award_key"]+=1;continue
        if len(ts)!=1 or len(ws)!=1:
            counts["non_unique_exact_key"]+=1;continue
        t,ident,loc,raw=ts[0];w,wid,wloc,wraw=ws[0]
        try:
            planned=t["planned_amount_twd"]
            if type(planned) is not int or planned<=0:raise ValueError("missing planned amount")
            awarded=award_value(w)
        except (KeyError,ValueError):
            counts["missing_amount"]+=1;continue
        refs=[evidence(c,td,loc,raw,ident),evidence(c,ad,wloc,wraw,wid)]
        details.append({"plan_year_roc":key[0],"case_number":key[1],"case_title":key[2],
                        "planned_twd":planned,"listed_award_twd":awarded,
                        "difference_twd":awarded-planned,
                        "listed_award_over_planned":str(Fraction(awarded,planned)),
                        "proof_batch_offset":len(pairs)//BATCH*BATCH,
                        "evidence":{"planned":refs[0],"listed_award":refs[1]}})
        pairs.append((planned,awarded,refs))
    checks=[]
    for offset in range(0,len(pairs),BATCH):
        batch=pairs[offset:offset+BATCH]
        item,planned,awarded,diff=z3.Ints("sme_pair planned_twd listed_award_twd difference")
        ratio=z3.Real("sme_listed_award_over_plan")
        terms=[z3.Or(*[z3.And(item==i,planned==p,awarded==a,ratio==z3.RealVal(str(Fraction(a,p))))
                          for i,(p,a,_) in enumerate(batch)]),diff==awarded-planned]
        wrong=z3.Or(*[z3.And(item==i,z3.Or(diff!=a-p,ratio*p!=a))
                      for i,(p,a,_) in enumerate(batch)])
        refs=[ref for _,_,evs in batch for ref in evs]
        for tag,q,want in (("evidenced_pair",z3.BoolVal(True),"SAT"),("cross_row_amount",wrong,"UNSAT")):
            solver=z3.Solver();solver.set(timeout=10000);solver.add(*terms,q)
            checks.append(record(c,run,"procurement_sme_award_pair",f"{offset}:{tag}",solver,want,refs,SCOPE))
    annual=defaultdict(Counter)
    for d in details:
        year=d["plan_year_roc"]
        delta=d["difference_twd"]
        annual[year]["below" if delta<0 else "above" if delta>0 else "equal"]+=1
    for year, histogram in sorted(annual.items()):
        rows=[d for d in details if d["plan_year_roc"]==year]
        values=[z3.IntVal(d["listed_award_twd"])-z3.IntVal(d["planned_twd"]) for d in rows]
        total=z3.Ints(f"sme_{year}_below sme_{year}_equal sme_{year}_above")
        counted=[sum(z3.If(op(v,0),1,0) for v in values)
                 for op in (lambda a,b:a<b, lambda a,b:a==b, lambda a,b:a>b)]
        refs=[e for d in rows for e in d["evidence"].values()]
        solver=z3.Solver();solver.set(timeout=10000)
        solver.add(*[n==expr for n,expr in zip(total,counted)])
        solver.add(z3.Or(*[n!=histogram[label] for n,label in zip(total,("below","equal","above"))]))
        checks.append(record(c,run,"procurement_sme_award_pair",f"plan_year:{year}:wrong_count",solver,"UNSAT",refs,SCOPE))
    status="DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else ("FAILED" if checks else "NO_MODEL")
    ranked=sorted(details,key=lambda x:(-abs(x["difference_twd"]),x["plan_year_roc"],x["case_number"],x["case_title"]))
    relative=sorted(details,key=lambda x:(-abs(Fraction(x["listed_award_over_planned"])-1),x["plan_year_roc"],x["case_number"],x["case_title"]))
    amount_comparison=({label:sum(h[label] for h in annual.values())
                        for label in ("below","equal","above")} if status=="DIAGNOSTIC_Z3" else None)
    return {"status":status,"snapshot_receipts":{
                "tender":{"document_id":td,"raw_sha256":report[tender_key]["raw_sha256"]},
                "award":{"document_id":ad,"raw_sha256":report[KEY]["raw_sha256"]}},
            "largest_amount_differences":ranked[:DETAIL_LIMIT] if status=="DIAGNOSTIC_Z3" else [],
            "largest_relative_amount_differences":relative[:DETAIL_LIMIT] if status=="DIAGNOSTIC_Z3" else [],
            "amount_comparison_by_plan_year_roc":{str(y):dict(h) for y,h in sorted(annual.items())} if status=="DIAGNOSTIC_Z3" else {},
            "paired":len(pairs),"withheld":dict(counts),"unmatched_award_keys":len(set(award)-set(tender)),
            "identity_rejections":{"tender":tr,"award":ar},
            "amount_comparison":amount_comparison,
            "checks":checks,"scope":SCOPE,"publication_date_verified":False}
