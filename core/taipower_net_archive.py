"""Category-level integrity checks for one archived Taipower generation snapshot."""
from datetime import datetime,timezone
from decimal import Decimal
import gzip
import json
from pathlib import Path
import re
import unicodedata
import zlib
from zoneinfo import ZoneInfo

import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section

SOURCE="taipower_public_unit_net_snapshot"
URL="https://service.taipower.com.tw/data/opendata/apply/file/d006001/001.json"
VERSION="taipower_category_net_audit_v1"
MAX=1_000_000
STATUS="VERIFIED_ARCHIVED_CATEGORY"
TAIWAN=ZoneInfo("Asia/Taipei")
CATEGORY="機組類型"
NAME="機組名稱"
NET="淨發電量(MW)"
CAP="裝置容量(MW)"
RATIO="淨發電量/裝置容量比(%)"
LOAD_LABEL="儲能負載(Energy Storage System Load)</b>"
LOAD="儲能負載"
SCOPE=("Historical category-only instantaneous signed net power; exact kW from the source's MW. "
       "A publisher subtotal is reported separately and never added as another row. Unreported components "
       "stay unknown. The storage-load group is separate from generation. No current grid state, capacity/utilization "
       "estimate, energy (kWh), production trend or asset operation is inferred.")


def unique_object(items):
    if len(dict(items))!=len(items):raise ValueError("duplicate Taipower JSON field")
    return dict(items)


def power_kw(s):
    if not isinstance(s,str) or not re.fullmatch(r"-?(?:0|[1-9]\d{0,7})(?:\.\d{1,3})?",s):
        raise ValueError("unsupported Taipower MW literal")
    return int(Decimal(s)*1000)


def source_instant(text):
    if not isinstance(text,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}",text):
        raise ValueError("unverified local source timestamp")
    return datetime.fromisoformat(text).replace(tzinfo=TAIWAN)


def parse(raw):
    if len(raw)>MAX:raise ValueError("Taipower source too large")
    root=json.loads(raw.decode("utf-8-sig"),object_pairs_hook=unique_object)
    if not isinstance(root,dict) or set(root)!={"DateTime","aaData"}:raise ValueError("unexpected Taipower snapshot")
    stamp=source_instant(root["DateTime"])
    rows=root["aaData"]
    if not isinstance(rows,list) or not 1<=len(rows)<=1500:raise ValueError("unexpected row count")
    groups={}
    original_labels={}
    for i,r in enumerate(rows,1):
        if not isinstance(r,dict) or not all(isinstance(r.get(k),str) for k in (CATEGORY,NAME,NET,CAP,RATIO)):
            raise ValueError("incomplete category/source columns")
        raw_type=r[CATEGORY].strip();category=LOAD if raw_type==LOAD_LABEL else raw_type
        if not category or len(category)>80 or any(x in category for x in "<>"):
            raise ValueError("unsupported category label")
        if category in original_labels and original_labels[category]!=raw_type:
            raise ValueError("ambiguous category alias")
        original_labels[category]=raw_type
        name=unicodedata.normalize("NFKC",r[NAME].strip());value=r[NET].strip()
        group=groups.setdefault(category,{"dataset_label":raw_type,
                "measurement_scope":"storage_load" if category==LOAD else "generation",
                "details":[],"publisher_subtotal":None})
        if re.fullmatch(r"小計(?:\(註[0-9]+\))?",name):
            m=re.fullmatch(r"(-?[0-9]+(?:\.[0-9]{1,3})?)\(([0-9.]+)%\)",value)
            if category==LOAD or not m or group["publisher_subtotal"] is not None:
                raise ValueError("ambiguous publisher subtotal")
            group["publisher_subtotal"]={"source_row":i,"net_kw":power_kw(m[1]),"source_cell":value}
            continue
        if not name or group["publisher_subtotal"] is not None:
            raise ValueError("misordered category subtotal")
        number=None if value in ("N/A","-") else power_kw(value)
        group["details"].append({"source_row":i,"kw":number,"unknown_source_token":value if number is None else None})
    if any(not g["details"] for g in groups.values()):raise ValueError("subtotal without category details")
    return {"source_at_taiwan":stamp.isoformat(),"categories":groups,"source_rows":len(rows)}


def sections(data):
    header={k:v for k,v in data.items() if k!="categories"}
    return {"snapshot":header,**{"category:"+k:v for k,v in data["categories"].items()}}


def store(c,raw,h):
    if digest(raw)!=h:raise ValueError("archive digest mismatch")
    data=parse(raw)
    doc,new=document(c,SOURCE,VERSION,[VERSION,h,data],h,{"source_url":URL})
    if new:
        for loc,r in sections(data).items():section(c,doc,loc,canonical(r))
    return {"status":"OBSERVED","raw_sha256":h,"source_rows":data["source_rows"],"categories":len(data["categories"])}


def verify(c,raw_dir,h,known_at):
    cutoff=_instant(known_at)
    if not isinstance(h,str) or not re.fullmatch(r"[0-9a-f]{64}",h):raise ValueError("require exact lowercase SHA-256")
    try:
        with gzip.open(Path(raw_dir)/(h+".gz"),"rb") as f:raw=f.read(MAX+1)
        if digest(raw)!=h:raise ValueError("raw archive hash mismatch")
        data=parse(raw)
        docs=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
                          WHERE d.source_id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",(SOURCE,URL,VERSION,h)).fetchall()
        if not docs:raise ValueError("not stored")
        eligible=[(t,doc,v,m) for ts,doc,v,m in docs if (t:=_instant(ts))<=cutoff]
        if not eligible:return {"status":"NOT_KNOWN_AT_CUTOFF"}
        observed,doc,v,m=min(eligible)
        if _instant(data["source_at_taiwan"])>observed or m!=canonical({"source_url":URL}) or v!=digest([VERSION,h,data]):
            raise ValueError("clock or edition mismatch")
        actual=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
        if actual!=sorted((digest([doc,loc]),loc,canonical(val)) for loc,val in sections(data).items()):
            raise ValueError("SQLite rows mismatch")
    except (OSError,ValueError,EOFError,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    return {"status":STATUS,"source_url":URL,"raw_sha256":h,"observed_at":observed.isoformat(),
            "known_at":cutoff.isoformat(),"document_id":doc,"data":data}


def quantities(group):
    values=[r["kw"] for r in group["details"] if r["kw"] is not None]
    missing=[r["source_row"] for r in group["details"] if r["kw"] is None]
    sub=group["publisher_subtotal"];observed=sum(values) if values else None
    complete=not missing
    return {"scope":group["measurement_scope"],"detail_rows":len(group["details"]),"numeric_rows":len(values),
            "known_detail_power_kw":observed,"unknown_detail_rows":missing,
            "negative_detail_count":sum(n<0 for n in values),"publisher_subtotal":sub,
            "subtotal_reconciliation":"PARTIAL_MISSING_ROWS" if not complete else "NO_PUBLISHER_SUBTOTAL" if sub is None else
             "MATCHED" if sub["net_kw"]==observed else "PUBLISHED_SUBTOTAL_DIFFERS",
            "observed_delta_from_publisher_kw":observed-sub["net_kw"] if observed is not None and complete and sub else None}


def proof(group):
    rows=group["details"];q=quantities(group)
    as_seen=[z3.Int(f"signed_sample_kw_{i}") for i,r in enumerate(rows) if r["kw"] is not None]
    missing=[z3.Int(f"unreported_sample_kw_{i}") for i,r in enumerate(rows) if r["kw"] is None]
    actual_values=[r["kw"] for r in rows if r["kw"] is not None]
    s=z3.Solver();s.set(timeout=5000)
    for variable,value in zip(as_seen,actual_values,strict=True):s.add(variable==value)
    known=z3.Sum(as_seen);count_negative=z3.Sum([z3.If(v<0,1,0) for v in as_seen])
    pred=[]
    if as_seen:
        pred.append(("observed_signed_sum_and_count","UNSAT",z3.Or(known!=q["known_detail_power_kw"],
                                                                  count_negative!=q["negative_detail_count"])))
    if missing:
        # An unreported row is intentionally unconstrained; the disclosed subtotal is not an instruction to impute it.
        pred.append(("unreported_components_not_forced_to_zero","SAT",z3.Sum(missing)!=0))
    elif group["publisher_subtotal"] is not None:
        subtotal=z3.Int("publisher_disclosed_kw")
        s.add(subtotal==group["publisher_subtotal"]["net_kw"])
        want="UNSAT" if q["subtotal_reconciliation"]=="MATCHED" else "SAT"
        pred.append(("difference_from_publisher_subtotal",want,known!=subtotal))
    return s,pred


def lookup(c,raw_dir,h,source_at,category,known_at):
    when=_instant(source_at);p=verify(c,raw_dir,h,known_at)
    if p["status"]!=STATUS:return p
    data=p["data"]
    if when!=_instant(data["source_at_taiwan"]):return {"status":"EXACT_SNAPSHOT_TIME_MISMATCH"}
    g=data["categories"].get(category)
    if not g:return {"status":"NO_EXACT_CATEGORY"}
    s,tests=proof(g)
    if not tests or any(str(s.check(x)).upper()!=wanted for _,wanted,x in tests):
        return {"status":"PROOF_UNVERIFIED"}
    doc=p["document_id"]
    return {**{a:b for a,b in p.items() if a!="data"},"snapshot_source_time_taiwan":data["source_at_taiwan"],
            "category":category,"aggregates":quantities(g),"checks":{k:wanted for k,wanted,_ in tests},
            "section_ids":{loc:digest([doc,loc]) for loc in ("snapshot","category:"+category)},"scope":SCOPE}


def audit(c,run,report,raw_dir,record):
    if report.get("status")!="OBSERVED":return {"status":"SOURCE_UNAVAILABLE"}
    p=verify(c,raw_dir,report["raw_sha256"],datetime.now(timezone.utc).isoformat())
    if p["status"]!=STATUS:return p
    data=p["data"];doc=p["document_id"];checks=[];coverage={}
    for name,g in data["categories"].items():
        s,tests=proof(g);coverage[name]=quantities(g)
        section_rows=sections(data)
        refs=[evidence(c,doc,loc,canonical(section_rows[loc]),digest([doc,loc])) for loc in ("snapshot","category:"+name)]
        for test,want,stmt in tests:
            s.push();s.add(stmt)
            checks.append(record(c,run,VERSION,name+":"+test,s,want,refs,SCOPE));s.pop()
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "PROOF_UNVERIFIED",
            "coverage_by_category":coverage,"source_at_taiwan":data["source_at_taiwan"],"checks":checks}
