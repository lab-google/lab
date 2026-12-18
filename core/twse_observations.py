"""Evidence-linked TWSE transaction-date observations. Never use fetch time as trade day."""
from collections import Counter
from datetime import date,datetime
from fractions import Fraction as F
from zoneinfo import ZoneInfo
import json,re
import z3
from core.db import digest,evidence
from core.ir import q
from core.official_finance import date_value

OHLC=("OpeningPrice","HighestPrice","LowestPrice","ClosingPrice")

def number(value,*,integer=False):
    s=str(value).strip()
    form=r"(?:[0-9]{1,18}|[0-9]{1,3}(?:,[0-9]{3}){1,5})"
    if not re.fullmatch(form+("" if integer else r"(?:\.[0-9]{1,8})?"),s):
        raise ValueError("invalid TWSE number")
    return int(s.replace(",","")) if integer else F(s.replace(",",""))

def quote_code(row):
    code=str(row["Code"]).strip()
    if not re.fullmatch(r"[0-9A-Z]{4,10}",code):raise ValueError("instrument code")
    return code


def quote_identity(row):
    return date_value(row["Date"]),quote_code(row)


def quote(row):
    day,code=quote_identity(row)
    opened,high,low,closed=[number(row[k]) for k in OHLC]
    volume,transactions=(number(row[k],integer=True) for k in ("TradeVolume","Transaction"))
    if not (0<low<=opened<=high and low<=closed<=high and 0<transactions<=volume):
        raise ValueError("missing completed trade or inconsistent OHLC")
    return {"code":code,"trading_date":day,"open":opened,"high":high,"low":low,
            "close":closed,"volume":volume,"transactions":transactions}

def company_code(row):
    code=str(row["公司代號"]).strip()
    if not re.fullmatch(r"[0-9]{4,6}",code):raise ValueError("company code")
    return code


def company_identity(row):
    return date_value(row["出表日期"]),company_code(row)


def company(row):
    day,code=company_identity(row)
    raw_listed=str(row["上市日期"]).strip()
    if not re.fullmatch(r"[0-9]{8}",raw_listed):raise ValueError("listing date")
    listed=datetime.strptime(raw_listed,"%Y%m%d").date()
    if listed.year<1900:raise ValueError("listing year")
    out={"code":code,"directory_date":day,"listed_date":listed}
    if out["listed_date"]>out["directory_date"]:raise ValueError("future listing")
    return out

def read(c,doc,parse,identity,as_of,*,code_only):
    result={}; incomplete=set(); undated=set(); reasons=Counter()
    for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY locator",(doc,)):
        try:
            body=json.loads(raw)
            code=code_only(body)
        except (ValueError,KeyError,TypeError):
            reasons["invalid_or_missing"]+=1;continue
        try:key=identity(body)
        except (ValueError,KeyError,TypeError):
            # A correction for a known code without a date could apply to any
            # dated row of that instrument. Do not guess which date is safe.
            reasons["invalid_or_missing"]+=1;undated.add(code);continue
        if key[0]>as_of:
            reasons["future_dated"]+=1;continue
        try:row=parse(body)
        except (ValueError,KeyError,TypeError,ZeroDivisionError):
            reasons["invalid_or_missing"]+=1;incomplete.add(key);continue
        if key in result:
            if result[key] and result[key][0]!=row:
                reasons["conflicting_identity"]+=1;result[key]=None
            continue
        result[key]=(row,sec,loc,raw)
    # An incomplete row with a known key is not evidence that another row
    # with that key won a correction. Do not pick the one we could parse.
    if number_quarantined:=len(incomplete.intersection(result)):
        reasons["quarantined_incomplete_identity"]=number_quarantined
    if undated_rows:=sum(1 for key,v in result.items() if key[1] in undated and key not in incomplete and v is not None):
        reasons["quarantined_undated_instrument"]=undated_rows
    return [v for key,v in result.items() if key[1] not in undated and key not in incomplete and v is not None],dict(reasons)

def latest_observed_trade_day(c,doc,as_of):
    # A reported day with no modelable trades is not permission to substitute
    # older trades; retain the last dated observation before parsing OHLC.
    days=[]
    for (raw,) in c.execute("SELECT text FROM document_sections WHERE document_id=?",(doc,)):
        try:
            day=date_value(json.loads(raw)["Date"])
        except (ValueError,TypeError,KeyError):
            continue
        if day<=as_of:days.append(day)
    return max(days,default=None)


def archive_payload(key,raw_hash,rows):
    return ["twse_rows_v1",key,raw_hash,rows]


def source_document(c, receipt, key="stock"):
    """Retain this run's exact, complete TWSE archive and section values."""
    if key not in ("stock","stock_company") or not isinstance(receipt,dict) or receipt.get("status")!="OBSERVED":
        return None
    raw=receipt.get("raw_sha256");count=receipt.get("rows");expected=receipt.get("document_id")
    if (not isinstance(raw,str) or not re.fullmatch(r"[0-9a-f]{64}",raw) or type(count) is not int or
            not 1<=count<=10000 or not isinstance(expected,str)):
        return None
    row=c.execute("SELECT id,sha256,metadata FROM documents WHERE source_id=? AND external_id='snapshot' AND raw_sha256=? AND id=?",
                  (key,raw,expected)).fetchone()
    if row is None:return None
    doc,version,metadata=row
    try:
        from core.pipeline import URLS
        header=json.loads(metadata)
        if header.get("source_url")!=URLS[key]:return None
        declared=header.get("rows")
        if type(declared) is not int or declared!=count:return None
        sections=c.execute("SELECT locator,text FROM document_sections WHERE document_id=? LIMIT ?",(doc,count+1)).fetchall()
        if len(sections)!=count:return None
        by_position=dict(sections)
        rows=[json.loads(by_position[str(i)]) for i in range(count)]
        if digest(archive_payload(key,raw,rows))!=version:return None
    except (ValueError,AttributeError,TypeError,KeyError):
        return None
    return doc

def current_day():
    return datetime.now(ZoneInfo("Asia/Taipei")).date()

def snapshot_capture_date(c,doc):
    row=c.execute("SELECT fetched_at FROM documents WHERE id=?",(doc,)).fetchone()
    try:
        captured=datetime.fromisoformat(row[0])
        if captured.utcoffset() is not None:
            return captured.astimezone(ZoneInfo("Asia/Taipei")).date()
    except (TypeError,ValueError,OverflowError):
        pass
    return None


def evaluate(c,run,source_report,record,latest,*,as_of=None):
    as_of=as_of or current_day()
    if source_report.get("status")!="OBSERVED":
        return {"status":"FAILED","missing":"TWSE daily trade snapshot"}
    doc=source_document(c,source_report)
    if doc is None:return {"status":"FAILED","missing":"complete TWSE snapshot matching the current source receipt"}
    captured=snapshot_capture_date(c,doc)
    if captured is None:return {"status":"FAILED","missing":"timezone-bound TWSE snapshot capture date","checks":[]}
    cutoff=min(as_of,captured)
    rows,rejections=read(c,doc,quote,quote_identity,cutoff,code_only=quote_code)
    day=latest_observed_trade_day(c,doc,cutoff)
    batch_rows=[r for r in rows if r[0]["trading_date"]==day]
    if not batch_rows:return {"status":"FAILED","rejections":rejections,
       "latest_observed_trade_date":day.isoformat() if day else None,"checks":[],
       "missing":"complete OHLC with reported trades on the latest observed trade day"}
    checks=[];movement=[]
    for start in range(0,len(batch_rows),100):
        batch=batch_rows[start:start+100]
        selected,volume,trades=z3.Ints("selected_quote published_volume published_trade_count")
        opened,high,low,closed,body,span=z3.Reals("published_open published_high published_low published_close close_minus_open observed_high_low_span")
        alternatives=[];ev=[]
        for i,(r,sec,loc,raw) in enumerate(batch):
            change=r["close"]-r["open"];width=r["high"]-r["low"]
            alternatives.append(z3.And(selected==i,body==q(change),span==q(width),opened==q(r["open"]),high==q(r["high"]),
                low==q(r["low"]),closed==q(r["close"]),volume==r["volume"],trades==r["transactions"]))
            ref=evidence(c,doc,loc,raw,sec)
            ev.append(ref)
            movement.append({"code":r["code"],"close_minus_open":str(change),"high_minus_low":str(width),"evidence":ref})
        for name,condition,expected in (
          ("observed_quote",z3.BoolVal(True),"SAT"),
          ("invalid_ohlc_or_volume",z3.Or(low<=0,opened<low,opened>high,closed<low,closed>high,trades<1,trades>volume,body!=closed-opened,span!=high-low),"UNSAT")):
            s=z3.Solver();s.set(timeout=10000);s.add(z3.Or(*alternatives),condition)
            checks.append(record(c,run,"stock",f"{day}:{start}:{name}",s,expected,ev,
               "same-day reported trades, OHLC, close-minus-open and high-minus-low, not current order book or realized returns"))
    verified=all(x["matched"] for x in checks)
    return {"status":"DIAGNOSTIC_Z3" if verified else "FAILED",
       "price_movement":movement if verified else [],
       "capture_date_taipei":str(captured),"effective_cutoff":str(cutoff),
       "trading_date":day.isoformat(),"freshness":"TODAY" if day==as_of else "HISTORICAL",
       "valid_rows":len(batch_rows),"other_date_rows_excluded":len(rows)-len(batch_rows),
       "rejected_rows":sum(rejections.values()),"rejections":rejections,"checks":checks,
       "missing":"executable order prices, trading rules, fees, settlement and corporate actions"}


def turnover_row(row):
    parsed=quote(row)
    gross=number(row["TradeValue"],integer=True)
    if gross<=0:raise ValueError("missing traded value")
    return {**parsed,"amount":gross}


def evaluate_turnover(c,run,source_report,record,latest,*,as_of=None):
    """Retain a computed amount/share ratio without equating its scope to OHLC."""
    as_of=as_of or current_day()
    doc=source_document(c,source_report)
    if doc is None:return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    captured=snapshot_capture_date(c,doc)
    if captured is None:return {"status":"SOURCE_UNAVAILABLE","reason":"unverified_capture_date","checks":[]}
    cutoff=min(as_of,captured)
    rows,rejected=read(c,doc,turnover_row,quote_identity,cutoff,code_only=quote_code)
    day=latest_observed_trade_day(c,doc,cutoff)
    same_day=[v for v in rows if v[0]["trading_date"]==day]
    if not same_day:return {"status":"INVENTORY_ONLY","rejections":rejected,"checks":[],
       "latest_observed_trade_date":day.isoformat() if day else None}
    checks=[];classes=Counter();outside=[]
    for offset in range(0,len(same_day),96):
        batch=same_day[offset:offset+96]
        selected,amount,shares,classification=z3.Ints("quantity_row traded_amount traded_shares range_class")
        ratio,low,high=z3.Reals("amount_per_share published_low published_high")
        alternatives=[];refs=[];bucket=Counter();relation_rows=[]
        for i,(row,sec,loc,raw) in enumerate(batch):
            avg=F(row["amount"],row["volume"])
            kind=-1 if avg<row["low"] else 1 if avg>row["high"] else 0
            label={-1:"BELOW",0:"WITHIN",1:"ABOVE"}[kind]
            classes[label]+=1;bucket[kind]+=1
            relation_rows.append((row["amount"],q(row["low"]*row["volume"]),q(row["high"]*row["volume"])))
            ev=evidence(c,doc,loc,raw,sec);refs.append(ev)
            if kind:
                outside.append({"code":row["code"],"relation":label,"ratio":str(avg),
                                "low":str(row["low"]),"high":str(row["high"]),"evidence":ev})
            alternatives.append(z3.And(selected==i,amount==row["amount"],shares==row["volume"],
                ratio==q(avg),low==q(row["low"]),high==q(row["high"]),classification==kind))
        wrong_division=z3.Or(*[z3.And(selected==i,ratio*r["volume"]!=amount) for i,(r,*_) in enumerate(batch)])
        wrong_relation=z3.Or(z3.And(classification==-1,ratio>=low),
                            z3.And(classification==0,z3.Or(ratio<low,ratio>high)),
                            z3.And(classification==1,ratio<=high))
        row_classes=[z3.If(a<lo,-1,z3.If(a>hi,1,0)) for a,lo,hi in relation_rows]
        wrong_total=z3.Or(*[z3.Sum([z3.If(value==kind,1,0) for value in row_classes])!=bucket[kind]
                            for kind in (-1,0,1)])
        for name,query,want in (("observed_ratio",z3.BoolVal(True),"SAT"),
                                 ("wrong_division_or_relation",z3.Or(wrong_division,wrong_relation,wrong_total),"UNSAT")):
            solver=z3.Solver();solver.set(timeout=10000);solver.add(z3.Or(*alternatives),shares>0,query)
            checks.append(record(c,run,"twse_turnover_scope",f"{day}:{offset}:{name}",solver,want,refs,
                "Historical published amount per reported share, versus OHLC. No scope reconciliation or executable price"))
    verified=all(x["matched"] for x in checks)
    return {"status":"DIAGNOSTIC_Z3" if verified else "FAILED",
            "capture_date_taipei":str(captured),"effective_cutoff":str(cutoff),
            "trading_date":day.isoformat(),"freshness":"TODAY" if day==as_of else "HISTORICAL",
            "rows":len(same_day),"range_relation":dict(classes) if verified else None,"out_of_range":outside if verified else [],
            "rejections":rejected,"checks":checks,
            "missing":"verified matching transaction coverage and currency; ratio is not an OHLC or executable price"}


def lookup_turnover(c,raw_hash,trade_date,code):
    """Look up one exact historical daily observation; never substitute a nearby date."""
    from core.pipeline import URLS
    if not isinstance(raw_hash,str) or not re.fullmatch(r"[0-9a-f]{64}",raw_hash):
        raise ValueError("explicit raw SHA256 required")
    if not isinstance(trade_date,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",trade_date):
        raise ValueError("explicit trading date YYYY-MM-DD required")
    day=date.fromisoformat(trade_date)
    if not isinstance(code,str) or not re.fullmatch(r"[0-9A-Z]{4,10}",code):
        raise ValueError("exact TWSE market code required")
    base={"trading_date":day.isoformat(),"code":code}
    candidates=c.execute("""SELECT id,sha256,metadata FROM documents WHERE
                    source_id='stock' AND external_id='snapshot' AND raw_sha256=?
                    ORDER BY fetched_at DESC,id""",(raw_hash,)).fetchall()
    verified={};captures=[]
    for doc,version,meta in candidates:
        try:
            header=json.loads(meta)
            if not isinstance(header,dict) or header.get("source_url")!=URLS["stock"]:continue
        except (ValueError,TypeError):
            continue
        receipt={"status":"OBSERVED","document_id":doc,"raw_sha256":raw_hash,"rows":header.get("rows")}
        if source_document(c,receipt) is not None:
            captured=snapshot_capture_date(c,doc)
            if captured is None:return {**base,"status":"SOURCE_UNAVAILABLE"}
            captures.append(captured)
            verified.setdefault(version,doc)
    if len(verified)!=1:return {**base,"status":"SOURCE_UNAVAILABLE"}
    if day>min(captures):return {**base,"status":"NOT_FOUND"}
    doc=next(iter(verified.values()))
    found=[]
    for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
        obj=json.loads(raw)
        if not isinstance(obj,dict) or str(obj.get("Code","")).strip()!=code:continue
        try:
            reported=date_value(obj["Date"])
        except (ValueError,TypeError,KeyError):
            return {**base,"status":"UNVERIFIABLE_OBSERVATION"}
        if reported!=day:continue
        try:row=turnover_row(obj)
        except (ValueError,TypeError,KeyError,ZeroDivisionError):
            return {**base,"status":"UNVERIFIABLE_OBSERVATION"}
        found.append((row,sec,loc))
    if not found:return {**base,"status":"NOT_FOUND"}
    row=found[0][0]
    if any(x[0]!=row for x in found[1:]):
        return {**base,"status":"CONFLICTING_OBSERVATIONS"}
    ratio=F(row["amount"],row["volume"])
    relation="BELOW" if ratio<row["low"] else "ABOVE" if ratio>row["high"] else "WITHIN"
    amount,shares=z3.Ints("twse_reported_amount twse_reported_shares")
    proxy=z3.Real("twse_historical_ratio")
    solver=z3.Solver()
    solver.add(amount==row["amount"],shares==row["volume"],shares>0,proxy*row["volume"]==amount)
    if solver.check()!=z3.sat:return {**base,"status":"UNVERIFIABLE_OBSERVATION"}
    low,high=q(row["low"]),q(row["high"])
    wrong={"BELOW":proxy>=low,"ABOVE":proxy<=high,"WITHIN":z3.Or(proxy<low,proxy>high)}[relation]
    solver.add(z3.Or(proxy!=q(ratio),wrong))
    if solver.check()!=z3.unsat:return {**base,"status":"UNVERIFIABLE_OBSERVATION"}
    return {**base,"status":"OBSERVED","published_trade_amount":row["amount"],"published_share_volume":row["volume"],
            "reported_amount_per_share":str(ratio),"published_low":str(row["low"]),"published_high":str(row["high"]),
            "ratio_relative_to_reported_range":relation,
            "provenance":{"url":URLS["stock"],"raw_sha256":raw_hash,"document_id":doc,
                          "sections":[{"section_id":sec,"locator":loc} for _,sec,loc in sorted(found,key=lambda r:int(r[2]))]},
            "scope":"Exact published amount divided by reported share volume; not a confirmed same-scope weighted price or executable quote."}
