"""Typed observations from the official TAIFEX daily reports, not trade quotes."""
from collections import Counter
from datetime import date,datetime
from fractions import Fraction
import json
import re
from zoneinfo import ZoneInfo

import z3

from core.db import canonical,digest

FIELDS = {"futures_day": "Last", "options_day": "Close"}
SESSIONS = {"一般", "盤後"}
MAX_CHECKS_PER_SOURCE = 20
# Pairs that must be ordered whenever both printed values are available.
PRICE_BOUNDS = ((3,0),(0,2),(3,1),(1,2),(3,2))



def optional_price(value):
    if value is None or str(value).strip() in ("", "-", "--"):
        return None
    s = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", s):
        raise ValueError("invalid published price")
    return Fraction(s.replace(",", ""))


def parse(row, key):
    dt = str(row["Date"])
    if not re.fullmatch(r"[0-9]{8}", dt):
        raise ValueError("invalid trading date")
    trading_date = date.fromisoformat(dt[:4]+"-"+dt[4:6]+"-"+dt[6:])
    session = row["TradingSession"]
    contract = row["Contract"]
    month = row["ContractMonth(Week)"]
    if session not in SESSIONS or not isinstance(contract,str) or not contract.strip() or not isinstance(month,str) or not month.strip():
        raise ValueError("missing contract or session")
    volume = str(row["Volume"]).strip()
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", volume):
        raise ValueError("invalid contract volume")
    qty = int(volume.replace(",",""))
    prices = tuple(optional_price(row.get(k)) for k in ("Open",FIELDS[key],"High","Low"))
    return trading_date,session,qty,prices


def as_of_day(value=None):
    if value is None:return datetime.now(ZoneInfo("Asia/Taipei")).date()
    if type(value) is not date:raise ValueError("expected a Taiwan calendar date")
    return value


def archive_payload(key,raw_sha,rows):
    """Keep the raw digest and the exact persisted row order in one version."""
    return ["taifex_observation_rows_v2",key,raw_sha,rows]


def observation_snapshot(c, key, receipt, latest, *, table_rows=False, historical=False):
    """Reject a previous or incomplete observation snapshot before modeling it."""
    if receipt.get("status") != "OBSERVED":
        return None, [], "source_not_observed"
    count=receipt.get("rows")
    sha=receipt.get("raw_sha256")
    doc=receipt.get("document_id")
    if (type(count) is not int or count<=0 or not isinstance(sha,str)
            or not re.fullmatch(r"[0-9a-f]{64}",sha) or not doc or (not historical and latest(c,key)!=doc)):
        return None, [], "snapshot_receipt_mismatch"
    external="index-futures-product-codes" if table_rows else "snapshot"
    sql="SELECT sha256 FROM documents WHERE id=? AND source_id=? AND raw_sha256=? AND external_id=?"
    header=c.execute(sql+("" if historical else " AND system_to IS NULL"),(doc,key,sha,external)).fetchone()
    if not header:return None, [], "snapshot_receipt_mismatch"
    rows=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
    locators={item[1] for item in rows}
    if (len(rows)!=count or len(locators)!=count or
        (not table_rows and locators!={str(i) for i in range(count)}) or
        (table_rows and not all(re.fullmatch(r"0|[1-9][0-9]*",loc) for loc in locators))):
        return None, [], "incomplete_snapshot_sections"
    rows.sort(key=lambda r:int(r[1]))
    try:
        parsed=[]
        for _,loc,body in rows:
            obj=json.loads(body)
            if (not isinstance(obj,dict) or canonical(obj)!=body or
                (table_rows and (type(obj.get("table_row")) is not int or str(obj["table_row"])!=loc))):
                return None, [], "invalid_snapshot_section"
            parsed.append(obj)
    except (ValueError,TypeError):
        return None, [], "invalid_snapshot_section"
    if digest(archive_payload(key,sha,parsed))!=header[0]:
        return None, [], "snapshot_content_mismatch"
    return doc, rows, None


def archived_session_volume(c,snapshot,day,contract):
    """Compare reported rows and volume by session for one futures contract family."""
    from core.pipeline import URLS
    key="futures_day"
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("explicit futures snapshot SHA-256 expected")
    if not isinstance(day,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day):
        raise ValueError("date must be YYYY-MM-DD")
    selected_date=date.fromisoformat(day)
    if not isinstance(contract,str) or not re.fullmatch(r"[A-Z0-9]{2,16}",contract):
        raise ValueError("exact futures contract code expected")
    candidates=c.execute("""SELECT id,sha256,metadata,fetched_at FROM documents WHERE source_id=?
        AND external_id='snapshot' AND raw_sha256=? ORDER BY fetched_at DESC,id""",(key,snapshot))
    verified={};captures=[]
    for doc,version,rawmeta,stamp in candidates:
        try:
            meta=json.loads(rawmeta)
            if meta.get("source_url")!=URLS[key] or not 1<=meta["rows"]<=20000:continue
            hit,rows,_=observation_snapshot(c,key,{"status":"OBSERVED","rows":meta["rows"],
                "document_id":doc,"raw_sha256":snapshot},None,historical=True)
            if not hit:continue
            captured=datetime.fromisoformat(stamp)
            if captured.utcoffset() is None:raise ValueError("unverified capture time")
            captures.append(captured.astimezone(ZoneInfo("Asia/Taipei")).date())
            verified.setdefault(version,(doc,rows))
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            return {"status":"SNAPSHOT_UNAVAILABLE"}
    if len(verified)!=1:return {"status":"SNAPSHOT_UNAVAILABLE"}
    if selected_date>min(captures):return {"status":"NO_OBSERVATION"}
    doc,rows=next(iter(verified.values()))
    batches={s:[] for s in sorted(SESSIONS)}
    keys=set();spreads=Counter()
    month=r"[0-9]{4}(?:0[1-9]|1[0-2])(?:[WF][1-5])?"
    for sec,loc,text in rows:
        row=json.loads(text)
        if row.get("Contract")!=contract:continue
        try:observed,session,volume,_=parse(row,key)
        except (KeyError,TypeError,ValueError):
            if str(row.get("Date"))==day.replace("-",""):return {"status":"UNVERIFIABLE_SESSION"}
            continue
        if observed!=selected_date:continue
        expiry=row["ContractMonth(Week)"].strip()
        if re.fullmatch(month+"/"+month,expiry):
            spreads[session]+=1
            continue
        if not re.fullmatch(month,expiry):return {"status":"UNVERIFIABLE_SESSION"}
        if (session,expiry) in keys:return {"status":"AMBIGUOUS_CONTRACT_MONTH"}
        keys.add((session,expiry))
        batches[session].append((volume,sec,loc))
    if not keys:return {"status":"NO_OBSERVATION"}
    result={}
    for session,entries in batches.items():
        if not entries:
            result[session]={"status":"NOT_LISTED"}
            continue
        total=sum(n for n,*_ in entries)
        volumes=[z3.Int(f"source_volume_{i}") for i in range(len(entries))]
        solver=z3.Solver()
        solver.set(timeout=5000)
        solver.add(*(v==n for v,(n,_,_) in zip(volumes,entries)))
        claim=z3.Sum(volumes)==total
        if solver.check(claim)!=z3.sat or solver.check(z3.Not(claim))!=z3.unsat:
            return {"status":"UNVERIFIABLE_SESSION"}
        result[session]={"status":"OBSERVED","contracts":len(entries),"volume":total,
            "rows":[{"section_id":sec,"position":int(loc)} for _,sec,loc in entries]}
    return {"status":"VERIFIED_ARCHIVED_SESSION_VOLUME","date":day,"contract":contract,"sessions":result,"spread_rows_excluded":dict(spreads),
            "provenance":{"url":URLS[key],"raw_sha256":snapshot,"document_id":doc},
            "scope":"Sum of archived published volume for listed outright contract-month rows, not an order book or a cross-contract economic total."}


def evaluate(c, run, report, record, latest, *, as_of=None):
    cutoff=as_of_day(as_of)
    checks=[];sources={};problems=False;observed=False
    for key in FIELDS:
        counts=Counter();dates=set();samples={}
        src=report.get(key,{})
        doc,rows,reason=observation_snapshot(c,key,src,latest)
        if not doc:
            sources[key]={"status":"SOURCE_UNAVAILABLE","source_status":src.get("status","MISSING"),"reason":reason}
            continue
        for sec,loc,raw in rows:
            try:
                dt,session,qty,prices=parse(json.loads(raw),key)
            except (ValueError, KeyError, TypeError, ZeroDivisionError):
                counts["rejected_rows"]+=1;continue
            if dt>cutoff:
                counts["future_dated_rows"]+=1;continue
            dates.add(dt.isoformat());counts["parsed_rows"]+=1
            complete=all(p is not None for p in prices)
            counts["complete_price_rows" if complete else "incomplete_price_rows"]+=1
            counts["traded_rows" if qty else "zero_volume_rows"]+=1
            if any(prices[lo] is not None and prices[hi] is not None and prices[lo]>prices[hi]
                   for lo,hi in PRICE_BOUNDS):
                counts["out_of_range_rows"]+=1
            # Sample both trading sessions and both kinds of published price row;
            # no first-feed bias, no replacement with invented missing prices.
            group=samples.setdefault((session,complete),[])
            if len(group)<MAX_CHECKS_PER_SOURCE//4:group.append((sec,loc,raw,qty,prices))
        from core.db import evidence
        for group in samples.values():
            for sec,loc,raw,qty,prices in group:
                ev=evidence(c,doc,loc,raw,sec)
                volume=z3.Int("taifex_volume")
                s=z3.Solver();s.add(volume==qty);invalid=[volume<0]
                numeric=z3.Reals("opening closing high low")
                s.add(*(v==z3.RealVal(str(value)) for v,value in zip(numeric,prices) if value is not None))
                invalid.extend(numeric[lo]>numeric[hi] for lo,hi in PRICE_BOUNDS
                               if prices[lo] is not None and prices[hi] is not None)
                s.add(z3.Or(*invalid))
                checks.append(record(c,run,"futures",key+":"+loc,s,"UNSAT",[ev],
                                    "TAIFEX published daily volume and available OHLC consistency only"))
                counts["checks"]+=1
        status="DIAGNOSTIC_Z3" if counts["checks"] and not counts["out_of_range_rows"] and not counts["rejected_rows"] else "FAILED"
        observed|=status=="DIAGNOSTIC_Z3"
        problems|=status=="FAILED"
        sources[key]={"status":status,"trading_dates":sorted(dates),**dict(counts)}
    return {"status":"DIAGNOSTIC_Z3" if observed and not problems and all(x["matched"] for x in checks) else "FAILED",
            "parsed_rows":sum(x.get("parsed_rows",0) for x in sources.values()),
            "rejected_rows":sum(x.get("rejected_rows",0) for x in sources.values()),
            "sources":sources,"checks":checks,"as_of_taipei_date":cutoff.isoformat(),
            "missing":"contract specs, live executable quotes, margin, fees, expiry and settlement"}


def option_identity(row):
    dt,session,volume,prices=parse(row,"options_day")
    code=row["Contract"]
    expiry=row["ContractMonth(Week)"]
    match=re.fullmatch(r"([0-9]{4})(0[1-9]|1[0-2])(?:[WF][1-5])?",expiry)
    strike=optional_price(row["StrikePrice"])
    right={"買權":"CALL","賣權":"PUT"}.get(row["CallPut"])
    if not match or not re.fullmatch(r"[A-Z0-9]{2,16}",code) or strike is None or strike<=0 or not right:
        raise ValueError("unrecognized option identity")
    halt=row.get("TradingHalt")
    tradable=halt in ("","-","--") and volume>0 and all(p is not None for p in prices)
    if tradable:
        opening,closing,high,low=prices
        tradable=low<=opening<=high and low<=closing<=high and low>=0
    return (dt.isoformat(),session,code,expiry,str(strike)),right,(volume,prices,tradable)


def evaluate_option_pairs(c,run,report,record,latest,*,as_of=None):
    """Pair historical close observations, never a synchronous executable quote."""
    cutoff=as_of_day(as_of).isoformat()
    doc,rows,reason=observation_snapshot(c,"options_day",report.get("options_day",{}),latest)
    if doc is None:return {"status":"SOURCE_UNAVAILABLE","reason":reason,"pairs":0,"checks":[]}
    grouped={};counts=Counter()
    for sec,loc,raw in rows:
        try:
            key,right,observed=option_identity(json.loads(raw))
        except (ValueError,KeyError,TypeError,ZeroDivisionError):
            counts["rejected_identity_rows"]+=1
            continue
        if key[0]>cutoff:
            counts["future_dated_rows"]+=1
            continue
        counts["typed_rows"]+=1
        grouped.setdefault(key,{}).setdefault(right,[]).append((observed,sec,loc,raw))
    from core.db import evidence
    pairs=[]
    for key,sides in sorted(grouped.items()):
        if any(len({x[0] for x in bucket})>1 for bucket in sides.values()):
            counts["conflicting_keys"]+=1
            continue
        if set(sides)!={"CALL","PUT"} or not all(bucket[0][0][2] for bucket in sides.values()):
            counts["one_or_no_traded_side"]+=1
            continue
        call,put=(sides[x][0] for x in ("CALL","PUT"))
        pairs.append((key,call[0][1][1],put[0][1][1],call[0][0],put[0][0],
                      [evidence(c,doc,x[2],x[3],x[1]) for x in (call,put)]))
    checks=[]
    for offset in range(0,len(pairs),64):
        batch=pairs[offset:offset+64]
        selected=z3.Int("selected_pair")
        key=z3.String("observed_contract_date_session_expiry_strike")
        call,put,diff=z3.Reals("call_close put_close close_difference")
        cv,pv,vd=z3.Ints("call_reported_volume put_reported_volume reported_volume_difference")
        predicates=[];refs=[]
        for i,(identity,cprice,pprice,cvolume,pvolume,ev) in enumerate(batch):
            refs.extend(ev)
            predicates.append(z3.And(selected==i,key==z3.StringVal("|".join(identity)),
                                      call==z3.RealVal(str(cprice)),put==z3.RealVal(str(pprice)),cv==cvolume,pv==pvolume))
        for label,condition,expected in (
            ("observed_pair",z3.BoolVal(True),"SAT"),
            ("wrong_close_or_volume_difference",z3.Or(*[z3.And(selected==i,z3.Or(diff!=z3.RealVal(str(a-b)),vd!=u-v, cv<=0, pv<=0))
                                                     for i,(_,a,b,u,v,_) in enumerate(batch)]),"UNSAT")):
            s=z3.Solver();s.set(timeout=10000);s.add(z3.Or(*predicates),diff==call-put,vd==cv-pv,condition)
            checks.append(record(c,run,"taifex_option_pairs",f"{offset}:{label}",s,expected,refs,
                "Historical same identity and session, two traded closes; no synchronized quote or net return"))
    session_volumes={}
    if checks and all(x["matched"] for x in checks):
        for session in sorted({identity[1] for identity,*_ in pairs}):
            volume_rows=[(cv,pv,refs) for identity,_,_,cv,pv,refs in pairs if identity[1]==session]
            cv=sum(c for c,_,_ in volume_rows)
            pv=sum(p for _,p,_ in volume_rows)
            call,put,diff=z3.Ints("session_call_volume session_put_volume session_volume_difference")
            solver=z3.Solver();solver.set(timeout=10000)
            solver.add(call==z3.Sum([z3.IntVal(c) for c,_,_ in volume_rows]),
                       put==z3.Sum([z3.IntVal(p) for _,p,_ in volume_rows]),diff==call-put)
            solver.add(z3.Or(call!=cv,put!=pv,diff!=cv-pv))
            check=record(c,run,"taifex_option_pairs",f"session:{session}:wrong_total",solver,"UNSAT",
                         [ref for _,_,refs in volume_rows for ref in refs],
                         "Sums only matched archived option legs in one session, not market-wide volume")
            checks.append(check)
            session_volumes[session]={"call":cv,"put":pv,"call_minus_put":cv-pv}
    if any(not x["matched"] for x in checks):
        session_volumes={}
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else
            "FAILED" if checks else "INVENTORY_ONLY",
            "pairs":len(pairs),"as_of_taipei_date":cutoff,"counts":dict(counts),"sessions":dict(Counter(k[1] for k,*_ in pairs)),
            "paired_reported_volumes":session_volumes,
            "paired_volume_scope":"Published volume of paired rows only; not market-wide volume or executable liquidity.",
            "dates":sorted({k[0] for k,*_ in pairs}),"checks":checks}
