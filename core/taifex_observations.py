"""Typed observations from the official TAIFEX daily reports, not trade quotes."""
from collections import Counter
from datetime import date
from fractions import Fraction
import json
import re

import z3

FIELDS = {"futures_day": "Last", "options_day": "Close"}
SESSIONS = {"一般", "盤後"}
MAX_CHECKS_PER_SOURCE = 20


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


def evaluate(c, run, report, record, latest):
    checks=[];sources={};problems=False;observed=False
    for key in FIELDS:
        counts=Counter();dates=set();samples={}
        src=report.get(key,{})
        doc=latest(c,key) if src.get("status")=="OBSERVED" else None
        if not doc:
            sources[key]={"status":"SOURCE_UNAVAILABLE","source_status":src.get("status","MISSING")}
            continue
        for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY locator",(doc,)):
            try:
                dt,session,qty,prices=parse(json.loads(raw),key)
            except (ValueError, KeyError, TypeError, ZeroDivisionError):
                counts["rejected_rows"]+=1;continue
            dates.add(dt.isoformat());counts["parsed_rows"]+=1
            complete=all(p is not None for p in prices)
            counts["complete_price_rows" if complete else "incomplete_price_rows"]+=1
            counts["traded_rows" if qty else "zero_volume_rows"]+=1
            if complete:
                opening,closing,high,low=prices
                if not (low<=opening<=high and low<=closing<=high):
                    counts["out_of_range_rows"]+=1
            # Sample both trading sessions and both kinds of published price row;
            # no first-feed bias, no replacement with invented missing prices.
            group=samples.setdefault((session,complete),[])
            if len(group)<MAX_CHECKS_PER_SOURCE//4:group.append((sec,loc,raw,qty,prices if complete else None))
        from core.db import evidence
        for group in samples.values():
            for sec,loc,raw,qty,prices in group:
                ev=evidence(c,doc,loc,raw,sec)
                volume=z3.Int("taifex_volume")
                s=z3.Solver();s.add(volume==qty);invalid=[volume<0]
                if prices is not None:
                    opening,closing,high,low=z3.Reals("opening closing high low")
                    numeric=(opening,closing,high,low)
                    s.add(*(v==z3.RealVal(str(value)) for v,value in zip(numeric,prices)))
                    invalid.extend([opening<low,opening>high,closing<low,closing>high])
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
            "sources":sources,"checks":checks,
            "missing":"contract specs, live executable quotes, margin, fees, expiry and settlement"}
