"""One precisely selected historical option chain, never an execution quote."""
from collections import Counter,defaultdict
from datetime import date,datetime
from fractions import Fraction
import json
import re
from zoneinfo import ZoneInfo

import z3

from core.db import digest
from core.ir import q
from core.taifex_observations import SESSIONS,observation_snapshot,option_identity,optional_price

KEY="options_day"
URL="https://openapi.taifex.com.tw/v1/DailyMarketReportOpt"
SCOPE=("TAIFEX archived call/put closes and reported volume for matched strikes in one exact session and expiry. "
       "Not synchronized quotes, full market volume, executable liquidity or returns.")


def archived_chain_source(c,snapshot):
    headers=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d
        JOIN sources s ON s.id=d.source_id WHERE d.source_id=? AND s.url=?
        AND d.external_id='snapshot' AND d.raw_sha256=? ORDER BY d.fetched_at DESC,d.id LIMIT 33""",
        (KEY,URL,snapshot)).fetchall()
    if not 1<=len(headers)<=32:return None
    versions={};captures=[]
    for doc,version,text,stamp in headers:
        try:
            meta=json.loads(text)
            if meta.get("source_url")!=URL or type(meta["rows"]) is not int or not 1<=meta["rows"]<=30000:continue
            valid,rows,_=observation_snapshot(c,KEY,{"status":"OBSERVED","rows":meta["rows"],"raw_sha256":snapshot,
                                         "document_id":doc},None,historical=True)
            if not valid or any(sec!=digest([doc,loc]) for sec,loc,_ in rows):continue
            fetched=datetime.fromisoformat(stamp)
            if fetched.utcoffset() is None:return None
            captures.append(fetched.astimezone(ZoneInfo("Asia/Taipei")).date())
            versions.setdefault(version,(doc,rows))
        except (KeyError,AttributeError,TypeError,ValueError,OverflowError):
            return None
    if len(versions)!=1:return None
    doc,rows=next(iter(versions.values()))
    return doc,rows,min(captures)


def option_chain_model(observed,pairs,total):
    """Check each printed close and reported volume, then check paired-only sums."""
    solver=z3.Solver();solver.set(timeout=5000)
    listed={Fraction(row["strike"]):row for row in pairs}
    fields=[z3.Real(f"option_close_{i}_{right}") for i in range(len(observed)) for right in ("call","put")]
    volumes=[z3.Int(f"option_volume_{i}_{right}") for i in range(len(observed)) for right in ("call","put")]
    wrong=[z3.BoolVal(len(pairs)!=len(listed) or set(listed)!={p[0] for p in observed})]
    for i,(strike,call,put) in enumerate(observed):
        if strike not in listed:continue
        for j,(right,(n,close)) in enumerate(zip(("call","put"),(call,put))):
            point,volume=fields[2*i+j],volumes[2*i+j]
            solver.add(point==q(close),volume==n)
            reported=listed[strike][right]
            wrong.extend((point!=q(Fraction(reported["published_close"])),volume!=reported["reported_volume"],volume<=0))
    def summed(terms):return z3.Sum(terms) if terms else z3.IntVal(0)
    wrong.extend((summed(volumes[0::2])!=total["call"],summed(volumes[1::2])!=total["put"]))
    return solver,z3.Or(*wrong)


def lookup(c,snapshot,day,product,expiry,session):
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("explicit options snapshot SHA-256 required")
    if not isinstance(day,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day):
        raise ValueError("date must be YYYY-MM-DD")
    selected_date=date.fromisoformat(day)
    if not isinstance(product,str) or not re.fullmatch(r"[A-Z0-9]{2,16}",product):
        raise ValueError("exact product code required")
    if not isinstance(expiry,str) or not re.fullmatch(r"[0-9]{4}(?:0[1-9]|1[0-2])(?:[WF][1-5])?",expiry):
        raise ValueError("exact TAIFEX expiry series required")
    if session not in SESSIONS:raise ValueError("exact TAIFEX session required")
    source=archived_chain_source(c,snapshot)
    if source is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,rows,captured=source
    if selected_date>captured:return {"status":"NO_OBSERVATION"}
    selector=(day.replace("-",""),session,product,expiry)
    buckets={};invalid=set()
    for sec,loc,text in rows:
        body=json.loads(text)
        if tuple(str(body.get(k,"")) for k in ("Date","TradingSession","Contract","ContractMonth(Week)"))!=selector:
            continue
        try:strike=optional_price(body.get("StrikePrice"))
        except ValueError:return {"status":"UNVERIFIABLE_CHAIN"}
        if strike is None or strike<=0:return {"status":"UNVERIFIABLE_CHAIN"}
        sides=buckets.setdefault(strike,defaultdict(list))
        try:_,side,value=option_identity(body)
        except (TypeError,KeyError,ValueError,ZeroDivisionError):
            invalid.add(strike)
            continue
        sides[side].append((value,sec,int(loc)))
    if not buckets:return {"status":"NO_OBSERVATION"}
    if len(buckets)>500:return {"status":"RESEARCH_BOUND_EXCEEDED"}
    excluded=Counter();pairs=[];observed=[]
    for strike,sides in sorted(buckets.items()):
        if strike in invalid:
            excluded["INVALID_STRIKE_ROWS"]+=1
            continue
        if any(len({r[0] for r in leg})!=1 for leg in sides.values()):
            excluded["CONFLICTING_STRIKE_ROWS"]+=1
            continue
        if set(sides)!={"CALL","PUT"} or any(not leg[0][0][2] for leg in sides.values()):
            excluded["ONE_OR_UNTRADED_SIDE"]+=1
            continue
        outcome={"strike":str(strike)}
        independent=[]
        for side in ("CALL","PUT"):
            leg=sides[side]
            volume,prices,_=leg[0][0]
            outcome[side.lower()]={"published_close":str(prices[1]),"reported_volume":volume,
                 "rows":[{"section_id":sec,"position":loc} for _,sec,loc in leg]}
            independent.append((volume,prices[1]))
        observed.append((strike,*independent));pairs.append(outcome)
    total={right:sum(row[right]["reported_volume"] for row in pairs) for right in ("call","put")}
    model,wrong=option_chain_model(observed,pairs,total)
    if model.check()!=z3.sat or model.check(wrong)!=z3.unsat:return {"status":"UNVERIFIABLE_CHAIN"}
    return {"status":"VERIFIED_ARCHIVED_OPTION_CHAIN","date":day,"product":product,"expiry":expiry,"session":session,
            "raw_strike_count":len(buckets),"pairs":pairs,"excluded":dict(excluded),"total_reported_paired_volume":total,
            "provenance":{"url":URL,"document_id":doc,"raw_sha256":snapshot,"capture_date_taipei":captured.isoformat()},
            "scope":SCOPE}
