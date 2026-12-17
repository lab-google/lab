"""Exact official code/name links for dated index-futures diagnostics."""
from fractions import Fraction
import json
import re

from bs4 import BeautifulSoup
import z3

from core.db import canonical,digest,document,evidence,section
from core.taifex_observations import archive_payload,observation_snapshot, parse as parse_quote

KEY="taifex_index_contract_codes"
URL="https://www.taifex.com.tw/cht/4/contractName1"


def rows_from(html):
    soup=BeautifulSoup(html,"html.parser")
    matches=[]
    for table in soup.select("table"):
        heading=table.find_previous_sibling()
        if heading and "股價指數期貨類" in heading.get_text(" ",strip=True):
            matches.append(table)
    if len(matches)!=1:
        raise ValueError("missing unambiguous official index-futures table")
    pairs=[]
    for i,tr in enumerate(matches[0].select("tr")):
        cells=[td.get_text(" ",strip=True) for td in tr.find_all(["th","td"],recursive=False)]
        if len(cells)!=2:
            continue
        name,code=cells
        # Rows with a week suffix may inherit an HTML rowspan, so they do
        # not provide an explicit two-cell instrument/collateral identity.
        if not name.endswith("期貨") or not re.fullmatch(r"[A-Z0-9]{2,16}",code):
            continue
        pairs.append({"name":name,"code":code,"table_row":i})
    if not pairs or len({p["code"] for p in pairs})!=len(pairs) or len({p["name"] for p in pairs})!=len(pairs):
        raise ValueError("empty or ambiguous official index-futures map")
    return pairs


def store(c,raw,raw_sha):
    if digest(raw)!=raw_sha:raise ValueError("TAIFEX product table raw identity mismatch")
    rows=rows_from(raw)
    doc,new=document(c,KEY,"index-futures-product-codes",archive_payload(KEY,raw_sha,rows),raw_sha,{"source_url":URL,"rows":len(rows)})
    if new:
        for row in rows:section(c,doc,str(row["table_row"]),canonical(row))
    return {"status":"OBSERVED","rows":len(rows),"raw_sha256":raw_sha,"document_id":doc}


def evaluate(c,run,report,costs,record,latest,*,as_of=None):
    """No matching day/name, no numerical combination or guessed alias."""
    from core.taifex_observations import as_of_day
    cutoff=as_of_day(as_of)
    result={"status":"NO_MODEL","linked_contract_dates":[],"checks":[],
            "scope":"same report date; posted exchange collateral benchmark only",
            "unmatched_name":0,"unmatched_quote":0,"future_dated_quotes":0,
            "ambiguous_quote_identities":0}
    mapsrc,maprows,map_reason=observation_snapshot(c,KEY,report.get(KEY,{}),latest,table_rows=True)
    quotesrc,quoterows,quote_reason=observation_snapshot(c,"futures_day",report.get("futures_day",{}),latest)
    if map_reason or quote_reason:
        result["source_gaps"]={k:v for k,v in ((KEY,map_reason),("futures_day",quote_reason)) if v}
    margins=costs.get("sources",{}).get("taifex_index_margin",{})
    if not mapsrc or not quotesrc or margins.get("status")!="DIAGNOSTIC_Z3":
        return result
    # Rebind the schedule receipt before constructing a linked financial model.
    from core.taifex_public_costs import FIELDS,schedule_sections,parse as parse_margin
    margin_key="taifex_index_margin"
    receipt=report.get(margin_key,{})
    raw_hash=receipt.get("raw_sha256")
    if receipt.get("status")!="OBSERVED" or not isinstance(raw_hash,str) or not re.fullmatch(r"[0-9a-f]{64}",raw_hash):
        result.setdefault("source_gaps",{})[margin_key]="missing_margin_receipt"
        return result
    docs=c.execute("""SELECT id FROM documents WHERE source_id=? AND external_id='snapshot'
        AND raw_sha256=? AND system_to IS NULL""",(margin_key,raw_hash)).fetchall()
    if len(docs)!=1 or receipt.get("document_id",docs[0][0])!=docs[0][0]:
        result.setdefault("source_gaps",{})[margin_key]="snapshot_receipt_mismatch"
        return result
    margin_doc=docs[0][0]
    sections,reason=schedule_sections(c,margin_doc,margin_key,raw_hash,receipt.get("rows"))
    if reason:
        result.setdefault("source_gaps",{})[margin_key]=reason
        return result
    expected={}
    projection_error=False
    for (sec,loc,raw),decoded in sections:
        try:label,day,category,levels=parse_margin(decoded,margin_key)
        except (TypeError,ValueError,KeyError,ZeroDivisionError):
            projection_error=True;break
        ev_id=digest([margin_doc,loc,raw])
        normalized={"contract":label,"report_date":day,"kind":category,
                    "published":dict(zip(FIELDS[margin_key],map(str,levels))),"evidence_id":ev_id}
        # Identical repetitions use the first official position, the same as the
        # schedule evaluator. Conflicting repetitions cannot form a projection.
        first=expected.setdefault((label,day),normalized)
        if first["published"]!=normalized["published"]:
            projection_error=True;break
    allowed={row["evidence_id"]:row for row in expected.values()}
    rows=margins.get("normalized_rows")
    if (projection_error or not allowed or not isinstance(rows,list) or len(rows)!=len(allowed)
            or any(not isinstance(row,dict) or not isinstance(row.get("evidence_id"),str)
                   or allowed.get(row["evidence_id"])!=row for row in rows)
            or len({row["evidence_id"] for row in rows})!=len(allowed)):
        result.setdefault("source_gaps",{})[margin_key]="margin_normalization_or_evidence_mismatch"
        return result
    symbols={}
    for sec,loc,raw in maprows:
        row=json.loads(raw)
        symbols[row["name"]]=(row["code"],sec,loc,raw)

    identities={}
    conflicting=set()
    for sec,loc,raw in quoterows:
        row=json.loads(raw)
        code=row.get("Contract")
        expiry=row.get("ContractMonth(Week)")
        if (not isinstance(code,str) or not re.fullmatch(r"[A-Z0-9]{2,16}",code)
                or not isinstance(expiry,str) or not re.fullmatch(r"[0-9]{4}(0[1-9]|1[0-2])",expiry)):
            continue
        try:
            dt,session,qty,prices=parse_quote(row,"futures_day")
        except (ValueError,KeyError,TypeError,ZeroDivisionError):
            continue
        if dt>cutoff:
            result["future_dated_quotes"]+=1;continue
        if expiry<dt.strftime("%Y%m"):
            continue
        day=dt.isoformat()
        key=(code,day,expiry,session)
        # Treat a halt as part of the identity's evidence, not a filter before
        # conflict detection: a second row must not override a reported halt.
        halt=row.get("TradingHalt","")
        signature=(qty,prices,halt)
        prior=identities.setdefault(key,(signature,sec,loc,raw))
        if prior[0]!=signature:
            conflicting.add(key)

    result["ambiguous_quote_identities"]=len(conflicting)
    tainted_days={key[:2] for key in conflicting}
    quotes={}
    for (code,day,expiry,session),((qty,prices,halt),sec,loc,raw) in identities.items():
        key=(code,day)
        if key in tainted_days or halt not in ("","-","--") or not qty or any(p is None for p in prices):
            continue
        opening,closing,high,low=prices
        if not low<=opening<=high or not low<=closing<=high:
            continue
        # Highest volume, then nearer expiry and regular trading session.
        # Published source order should not choose which product row to cite.
        rank=(-qty,expiry,session!="一般")
        if key not in quotes or rank<quotes[key][0]:
            quotes[key]=(rank,sec,loc,raw,expiry,session,qty)

    for row in rows:
        if row["kind"]!="published_margin_levels":
            continue
        symbol=symbols.get(row["contract"])
        if not symbol:
            result["unmatched_name"]+=1;continue
        code,ms,ml,mraw=symbol
        day=row["report_date"]
        if not day or day>cutoff.isoformat():continue
        best=quotes.get((code,day))
        if not best:
            result["unmatched_quote"]+=1;continue
        _,qs,ql,qraw,expiry,session,qty=best
        init,maintenance,clearing=(Fraction(row["published"][key]) for key in
                                   ("InitialMargin","MaintenanceMargin","ClearingMargin"))
        if init<=0 or not 0<=clearing<=maintenance<=init:continue
        initial_maintenance_gap=init-maintenance
        maintenance_clearing_gap=maintenance-clearing
        ev=[evidence(c,mapsrc,ml,mraw,ms),evidence(c,quotesrc,ql,qraw,qs),row["evidence_id"]]
        capital=z3.Real("capital")
        lots=z3.Int("lots")
        initial=z3.RealVal(str(init))
        base=(lots>=1,capital>=lots*initial)
        checks=[]
        for tag,condition,expected in (
            ("below_published_initial",capital<initial,"UNSAT"),
            ("one_published_initial",z3.And(lots==1,capital==initial),"SAT"),
        ):
            solver=z3.Solver();solver.add(*base,condition)
            checks.append(record(c,run,"futures","index-margin:"+code+":"+day+":"+tag,
                                 solver,expected,ev,"published collateral threshold only; no transaction or account qualification"))
        i,m,k=z3.Reals("published_initial published_maintenance published_clearing")
        gap=z3.Solver()
        gap.add(i==z3.RealVal(str(init)),m==z3.RealVal(str(maintenance)),k==z3.RealVal(str(clearing)),
                z3.Or(i-m!=z3.RealVal(str(initial_maintenance_gap)),
                      m-k!=z3.RealVal(str(maintenance_clearing_gap)),
                      i-k!=z3.RealVal(str(initial_maintenance_gap+maintenance_clearing_gap))))
        tier_check=record(c,run,"futures","index-margin:"+code+":"+day+":inconsistent_published_tier_gap",
                          gap,"UNSAT",ev,"historical differences between exchange-posted collateral tiers only")
        checks.append(tier_check)
        result["checks"].extend(checks)
        linked={"contract":code,"reported_on":day,"evidence_ids":ev,
                "quote_observation":{"expiry_month":expiry,"session":session,"published_volume":qty}}
        if tier_check["matched"]:
            linked["historical_published_tier_differences"]={
                "initial_minus_maintenance":str(initial_maintenance_gap),
                "maintenance_minus_clearing":str(maintenance_clearing_gap),
                "initial_minus_clearing":str(initial_maintenance_gap+maintenance_clearing_gap)}
        result["linked_contract_dates"].append(linked)
    if result["checks"]:
        result["status"]="DIAGNOSTIC_Z3" if all(x["matched"] for x in result["checks"]) else "FAILED"
    return result
