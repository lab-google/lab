"""Report the mix of H44's published categories, not verification of individual produce."""
from dataclasses import dataclass
from fractions import Fraction
import gzip
import io
import json
from pathlib import Path
import re
import zlib

import z3
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from core.agri_trace import CATALOG, FIELDS, URL, identity, numeric, read_market_snapshot
from core.db import canonical, digest, document, evidence, section, source
from core.ir import q

GROUPS={"organic":("4",),"traceability":("6","7"),"other":("X",)}
CODE_NUM={"4":4,"6":6,"7":7,"X":-1}
SCOPE=("Composition of the observed rows for this archived H44 date, crop and market only. "
       "The publisher's category is not independent certification of a lot, full market coverage, stock or a live price.")
RAW_LIMIT=30_000_000
GUIDE_URL="https://data.moa.gov.tw/open_detail.aspx?id=H44"
GUIDE_SHA="ae2c518950d5af30f82a60b517bac96d8c87735efa3dcecb61a90ca47ab9c409"
GUIDE_KEY="commodity_trace_h44_codebook"
GUIDE_LOC="pdf-page:67:printed-page:64:section:8"
GUIDE_LINES=("8. 溯源代號代碼表","溯源代號 溯源名稱","4 有機","6 產銷履歷(子母包裝)",
             "7 產銷履歷(一般包裝)","X 非(4 和 6 和 7)的合計")


@dataclass(frozen=True)
class TraceRow:
    code: str
    amount: Fraction
    kg: Fraction
    loc: str
    section_id: str
    text: str


def exact_bytes(raw_dir,snapshot,rows):
    def unique(pairs):
        values=dict(pairs)
        if len(values)!=len(pairs):raise ValueError("duplicate source field")
        return values
    def invalid_number(_):raise ValueError("invalid source JSON number")
    try:
        with gzip.open(Path(raw_dir)/(snapshot+".gz"),"rb") as f:raw=f.read(RAW_LIMIT+1)
        return (len(raw)<=RAW_LIMIT and digest(raw)==snapshot and
                canonical(json.loads(raw.decode("utf-8-sig"),object_pairs_hook=unique,parse_constant=invalid_number))
                ==canonical([r for _,r in rows]))
    except (ValueError,EOFError,OSError,zlib.error):return False


def exact_codebook(raw_dir):
    """The published mapping is edition-specific; don't guess on another PDF."""
    if raw_dir is None:return None
    try:
        with gzip.open(Path(raw_dir)/(GUIDE_SHA+".gz"),"rb") as f:raw=f.read(4_000_001)
        if len(raw)>4_000_000 or digest(raw)!=GUIDE_SHA or not raw.startswith(b"%PDF-"):return None
        pdf=PdfReader(io.BytesIO(raw))
        if pdf.is_encrypted or len(pdf.pages)!=67:return None
        lines=[" ".join(line.split()) for line in (pdf.pages[66].extract_text() or "").splitlines() if line.strip()]
        if lines.count(GUIDE_LINES[0])!=1 or tuple(lines[lines.index(GUIDE_LINES[0]):])!=GUIDE_LINES:return None
        return lines[lines.index(GUIDE_LINES[0]):]
    except (OSError,ValueError,EOFError,PdfReadError,zlib.error):return None


def guide_evidence(c,guide):
    item={"page":67,"printed_page":64,"table":guide}
    source(c,GUIDE_KEY,GUIDE_URL,"commodity")
    did,new=document(c,GUIDE_KEY,"H44-EIR769-v1.0",[GUIDE_SHA,item],GUIDE_SHA,
                     {"source_url":GUIDE_URL,"content_kind":"official API codebook","edition":"EIR769-v1.0"})
    text=canonical(item)
    sid=section(c,did,GUIDE_LOC,text) if new else digest([did,GUIDE_LOC])
    if not c.execute("SELECT 1 FROM document_sections WHERE id=? AND document_id=? AND locator=? AND text=?",
                     (sid,did,GUIDE_LOC,text)).fetchone():
        raise ValueError("unverified indexed H44 codebook section")
    return evidence(c,did,GUIDE_LOC,text,sid)


def cohort(rows,doc,day,crop,market):
    selected=[];closures=[];seen_codes=set();market_rows=0
    for (loc,sec,text),row in rows:
        if not isinstance(row,dict) or row.get(FIELDS[0])!=day:continue
        market_code=row.get(FIELDS[2])
        if not isinstance(market_code,str) or market_code.strip()!=market:continue
        market_rows+=1
        crop_code=row.get(FIELDS[1]);trace_code=row.get(FIELDS[3])
        if crop_code=="rest" or trace_code=="休市":
            try:
                if ((crop_code,trace_code)!=("rest","休市") or
                        any(numeric(row.get(k))!=0 for k in FIELDS[-2:]) or digest([doc,loc])!=sec):
                    raise ValueError("invalid market-wide closure marker")
            except (TypeError,ValueError):return [],[],"UNVERIFIED_MARKET_CLOSURE"
            closures.append({"section_id":sec,"locator":loc})
            continue
        if not isinstance(crop_code,str) or not crop_code.strip():return [],[],"UNVERIFIED_TRACE_MIX"
        if crop_code.strip()!=crop:continue
        try:
            code=identity(row)[-1]
            if code not in CODE_NUM or code in seen_codes or digest([doc,loc])!=sec:
                raise ValueError("unknown, duplicate, or unverified trace row")
            amount,kg=(numeric(row.get(k)) for k in FIELDS[-2:])
            if amount<=0 or kg<=0:raise ValueError("nonpositive amount or mass")
        except (TypeError,ValueError):return [],[],"UNVERIFIED_TRACE_MIX"
        seen_codes.add(code)
        selected.append(TraceRow(code,amount,kg,loc,sec,text))
    if closures:
        if len(closures)!=1 or market_rows!=1:return [],[],"UNVERIFIED_MARKET_CLOSURE"
        return [],closures,"MARKET_CLOSED_IN_ARCHIVE"
    if not selected:return [],[],"NO_CROP_OBSERVATION" if market_rows else "NO_MARKET_OBSERVATION"
    return sorted(selected,key=lambda r:list(CODE_NUM).index(r.code)),[],None


def mix_model(rows):
    """Typed exact categories, amounts, kilograms and composition of observed rows."""
    codes=[z3.Int(f"h44_code_{i}") for i in range(len(rows))]
    vals=[z3.Real(f"h44_amount_{i}") for i in range(len(rows))]
    kgs=[z3.Real(f"h44_kg_{i}") for i in range(len(rows))]
    solver=z3.Solver();solver.set(timeout=5000)
    for code,amt,kg,row in zip(codes,vals,kgs,rows):
        solver.add(code==CODE_NUM[row.code],amt==q(row.amount),kg==q(row.kg),amt>0,kg>0)
    total_a,total_w,total_p=z3.Reals("h44_total_amount h44_total_kg h44_total_unit_amount")
    weight=sum(r.kg for r in rows);amount=sum(r.amount for r in rows)
    solver.add(total_a==z3.Sum(vals),total_w==z3.Sum(kgs),total_w>0,total_p*q(weight)==total_a)
    claims=[total_a==q(amount),total_w==q(weight),total_p==q(amount/weight)]
    group_amounts=[];group_weights=[];group_counts=[];groups={}
    for name,allowed in GROUPS.items():
        t_amount,t_kg,share=z3.Reals(f"h44_{name}_amount h44_{name}_kg h44_{name}_weight_share")
        n=z3.Int(f"h44_{name}_rows")
        memberships=[z3.Or(*[identifier==CODE_NUM[c] for c in allowed]) for identifier in codes]
        solver.add(t_amount==z3.Sum([z3.If(m,a,0) for m,a in zip(memberships,vals)]),
                   t_kg==z3.Sum([z3.If(m,w,0) for m,w in zip(memberships,kgs)]),
                   n==z3.Sum([z3.If(m,1,0) for m in memberships]),share*q(weight)==t_kg)
        group_amounts.append(t_amount);group_weights.append(t_kg);group_counts.append(n)
        bucket=[r for r in rows if r.code in allowed]
        a=sum(r.amount for r in bucket);w=sum(r.kg for r in bucket)
        claims.extend((t_amount==q(a),t_kg==q(w),n==len(bucket),share==q(w/weight)))
        if not bucket:
            groups[name]={"status":"NOT_LISTED_IN_ARCHIVE","observed_codes":[]}
            continue
        rate=z3.Real(f"h44_{name}_unit_amount")
        solver.add(rate*q(w)==t_amount)
        claims.append(rate==q(a/w))
        groups[name]={"status":"OBSERVED","observed_codes":[r.code for r in bucket],
                      "amount_twd":str(a),"kilograms":str(w),"weighted_twd_per_kg":str(a/w),
                      "share_of_reported_kilograms":str(w/weight),
                      "rows":[{"code":r.code,"locator":r.loc,"section_id":r.section_id} for r in bucket]}
    claims.extend((z3.Sum(group_amounts)==total_a,z3.Sum(group_weights)==total_w,z3.Sum(group_counts)==len(rows)))
    return solver,z3.And(*claims),{
        "published_rows":len(rows),"amount_twd":str(amount),"kilograms":str(weight),
        "weighted_twd_per_kg":str(amount/weight),"groups":groups}


def inspect_mix(c,snapshot,day,crop,market,*,raw_dir=None,verify_codebook=False,diagnostic=None):
    """Read only unless an internal diagnostic run and its recorder are supplied."""
    if any(not isinstance(v,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}",v) for v in (crop,market)) or crop=="rest":
        raise ValueError("exact H44 crop and market codes required")
    data,error=read_market_snapshot(c,snapshot,day)
    if error:return {"status":error}
    doc,rows=data
    if raw_dir is not None and not exact_bytes(raw_dir,snapshot,rows):
        return {"status":"RAW_ARCHIVE_UNAVAILABLE"}
    guide=exact_codebook(raw_dir) if verify_codebook else None
    if verify_codebook and guide is None:return {"status":"CODEBOOK_ARCHIVE_UNAVAILABLE"}
    cited={"url":URL,"document_id":doc,"raw_sha256":snapshot,"raw_verified":raw_dir is not None,
           "codebook":{"catalog_url":CATALOG,"guide_url":GUIDE_URL,"pdf_sha256":GUIDE_SHA,
                       "locator":GUIDE_LOC,"verified_from_pdf":guide is not None}}
    selected,closures,error=cohort(rows,doc,day,crop,market)
    if error:
        out={"status":error}
        if closures:out.update(date=day,market=market,closure_rows=closures,provenance=cited)
        return out
    model,claim,values=mix_model(selected)
    if model.check(claim)!=z3.sat or model.check(z3.Not(claim))!=z3.unsat:
        return {"status":"UNVERIFIED_TRACE_MIX"}
    result={"status":"VERIFIED_ARCHIVED_TRACE_MIX","date":day,"crop":crop,"market":market,
            **values,"provenance":cited,"scope":SCOPE}
    if diagnostic is not None:
        run,record=diagnostic
        refs=[evidence(c,doc,r.loc,r.text,r.section_id) for r in selected]
        if guide is not None:
            try:refs.append(guide_evidence(c,guide))
            except ValueError:return {"status":"CODEBOOK_ARCHIVE_UNAVAILABLE"}
        checks=[]
        for name,clause,expected in (("reported_mix",claim,"SAT"),("wrong_partition",z3.Not(claim),"UNSAT")):
            solver=z3.Solver();solver.set(timeout=5000);solver.add(*model.assertions(),clause)
            checks.append(record(c,run,"commodity_trace_mix",f"{snapshot}:{day}:{crop}:{market}:{name}",
                                 solver,expected,refs,SCOPE))
        if not all(x["matched"] for x in checks):return {"status":"UNVERIFIED_TRACE_MIX","checks":checks}
        result["checks"]=checks
    return result
