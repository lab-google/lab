"""Official transaction amount divided by weight: a historical observation, never a quote."""
from collections import Counter,defaultdict
from datetime import date,datetime
from fractions import Fraction
from zoneinfo import ZoneInfo
import json,re
import z3
from core.db import canonical,digest,document,evidence,section
from core.ir import q

KEY="commodity_trace"
URL="https://data.moa.gov.tw/Service/OpenData/FromM/TAPData.aspx?IsTransData=1&UnitId=H44"
CATALOG="https://data.gov.tw/dataset/126472"
FIELDS=("交易日期","作物代號","市場代號","溯源代號","交易金額_元","交易量_公斤")
SCOPE="Observed source amount per kilogram by date, crop, market and source trace code; not available inventory or executable price"

# Old archives did not require the supplied digest to match the input bytes.
def archive_payload(h,rows):return [4,h,rows]

def store(c,rows,h):
    if not isinstance(rows,list) or not rows or not any(isinstance(x,dict) and all(k in x for k in FIELDS) for x in rows):
        raise ValueError("unknown agriculture trace schema")
    doc,new=document(c,KEY,"snapshot",archive_payload(h,rows),h,{"catalog":CATALOG,"source_url":URL,"rows":len(rows),"section_digest":digest(rows)})
    if new:
        for i,row in enumerate(rows):
            section(c,doc,str(i),canonical(row))
    return {"status":"OBSERVED","rows":len(rows),"raw_sha256":h,"document_id":doc,"semantic_rules":0}

def identity(row):
    day=row.get("交易日期")
    if not isinstance(day,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",day):raise ValueError("date")
    observed=date.fromisoformat(day)
    codes=tuple(row.get(k) for k in FIELDS[1:4])
    if any(not isinstance(k,str) or not k.strip() for k in codes):raise ValueError("identity")
    return observed,*(k.strip() for k in codes)

def numeric(v):
    if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?",str(v)):raise ValueError("decimal amount")
    return Fraction(str(v))

def verified_rows(c,doc,raw_hash):
    bound=c.execute("SELECT sha256,metadata FROM documents WHERE id=? AND source_id=? AND external_id='snapshot' AND raw_sha256=?",
                    (doc,KEY,raw_hash)).fetchone()
    if not bound:return None
    try:
        meta=json.loads(bound[1]);count=meta.get("rows")
        if (meta.get("source_url")!=URL or meta.get("catalog")!=CATALOG
                or type(count) is not int or not 1<=count<=100_000):return None
        rows=c.execute("SELECT locator,id,text FROM document_sections WHERE document_id=? LIMIT ?",(doc,count+1)).fetchall()
        if count!=len(rows):return None
        archive={entry[0]:entry for entry in rows}
        indexed=[archive[str(i)] for i in range(count)]
        parsed=[json.loads(text) for _,_,text in indexed]
        if digest(parsed)!=meta.get("section_digest") or digest(archive_payload(raw_hash,parsed))!=bound[0]:
            return None
        return list(zip(indexed,parsed))
    except (ValueError,TypeError,KeyError,AttributeError):
        return None


def lookup(c,snapshot,day,crop,market,trace):
    """Query one exact archived official observation without altering SQLite."""
    if not re.fullmatch(r"[0-9a-f]{64}",snapshot):raise ValueError("snapshot must be a SHA-256")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day):raise ValueError("date must be YYYY-MM-DD")
    if any(not v.strip() or len(v)>32 for v in (crop,market,trace)):raise ValueError("invalid observation code")
    key=(date.fromisoformat(day),crop,market,trace)
    unavailable={"status":"SNAPSHOT_UNAVAILABLE"}
    # Identical file may be ingested again after a reversion. Each valid archive
    # has identical section values, but does not claim a current market price.
    docs=c.execute("SELECT id,fetched_at FROM documents WHERE source_id=? AND external_id='snapshot' AND raw_sha256=? ORDER BY fetched_at DESC,id",
                   (KEY,snapshot)).fetchall()
    if not docs:return unavailable
    try:
        fetched=min(datetime.fromisoformat(stamp) for _,stamp in docs)
        if fetched.utcoffset() is None:return unavailable
    except (TypeError,ValueError):return unavailable
    if key[0]>fetched.astimezone(ZoneInfo("Asia/Taipei")).date():
        return {"status":"NO_OBSERVATION"}
    doc=docs[0][0];archive=verified_rows(c,doc,snapshot)
    if archive is None:return unavailable
    matches=[]
    for loc,row in archive:
        try: candidate=identity(row)
        except (AttributeError,ValueError,TypeError):continue
        if candidate==key:matches.append((loc,row))
    if len(matches)!=1 or trace=="休市":
        return {"status":"NO_OBSERVATION" if len(matches)<2 else "AMBIGUOUS_OBSERVATION"}
    (loc,sec,_),row=matches[0]
    try:
        amount=numeric(row.get(FIELDS[-2]));weight=numeric(row.get(FIELDS[-1]))
        if not amount or not weight:raise ValueError("nonpositive observation")
    except ValueError:return {"status":"INVALID_OBSERVATION"}
    unit=z3.Real("observed_twd_per_kg")
    price=amount/weight
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(unit*q(weight)==q(amount),unit!=q(price))
    if solver.check()!=z3.unsat:return {"status":"UNVERIFIED_OBSERVATION"}
    return {"status":"VERIFIED_HISTORICAL_OBSERVATION","date":day,"crop":crop,"market":market,"trace_code":trace,
            "source_amount_twd":str(amount),"source_weight_kg":str(weight),"observed_twd_per_kg":str(price),
            "provenance":{"url":URL,"raw_sha256":snapshot,"document_id":doc,"section_id":sec,"locator":loc},
            "scope":SCOPE}


def read_market_snapshot(c,snapshot,day):
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("snapshot must be a SHA-256")
    if not isinstance(day,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day):
        raise ValueError("date must be YYYY-MM-DD")
    requested=date.fromisoformat(day)
    docs=c.execute("""SELECT id,fetched_at FROM documents WHERE source_id=?
                       AND external_id='snapshot' AND raw_sha256=? ORDER BY fetched_at DESC,id""",(KEY,snapshot)).fetchall()
    if not docs:return None,"SNAPSHOT_UNAVAILABLE"
    try:
        first=min(datetime.fromisoformat(stamp) for _,stamp in docs)
        if first.utcoffset() is None:raise ValueError("missing source timestamp offset")
    except (TypeError,ValueError):return None,"SNAPSHOT_UNAVAILABLE"
    if requested>first.astimezone(ZoneInfo("Asia/Taipei")).date():
        return None,"NO_OBSERVATION"
    doc=docs[0][0]
    rows=verified_rows(c,doc,snapshot)
    if rows is None:return None,"SNAPSHOT_UNAVAILABLE"
    return (doc,rows),None


def lookup_weighted_group(c,snapshot,day,crop,market):
    """Verify the aggregate of one archived day/crop/market without writing SQLite."""
    if any(not isinstance(v,str) or not v or v.strip()!=v or len(v)>32 for v in (crop,market)):
        raise ValueError("exact crop and market codes are required")
    data,error=read_market_snapshot(c,snapshot,day)
    if error:return {"status":error}
    doc,rows=data
    return weighted_group_from_rows(doc,rows,snapshot,day,crop,market)


def weighted_group_from_rows(doc,rows,snapshot,day,crop,market):
    amounts=[];weights=[];refs=[];traces=set()
    for (loc,sec,_),row in rows:
        if not isinstance(row,dict) or row.get(FIELDS[0])!=day:continue
        ccode,mcode=(row.get(key) for key in FIELDS[1:3])
        if not isinstance(ccode,str) or not isinstance(mcode,str) or (ccode.strip(),mcode.strip())!=(crop,market):
            continue
        try:
            trace=identity(row)[-1]
            if trace=="休市" or trace in traces:raise ValueError("closed or duplicate trace")
            amount,kg=(numeric(row.get(key)) for key in FIELDS[4:6])
            if not amount or not kg:raise ValueError("nonpositive amount or weight")
        except (TypeError,ValueError):return {"status":"UNVERIFIABLE_GROUP"}
        traces.add(trace)
        amounts.append(amount);weights.append(kg)
        refs.append({"section_id":sec,"original_position":int(loc)})
    if not refs:return {"status":"NO_OBSERVATION"}
    total,kg=sum(amounts),sum(weights)
    ratio=total/kg
    total_z,weight_z,rate_z=z3.Reals("reported_amount_sum reported_weight_sum archived_weighted_rate")
    proof=z3.Solver();proof.set(timeout=5000)
    proof.add(total_z==z3.Sum(*[q(v) for v in amounts]),weight_z==z3.Sum(*[q(v) for v in weights]),
              weight_z>0,rate_z*q(kg)==total_z)
    asserted=z3.And(total_z==q(total),weight_z==q(kg),rate_z==q(ratio))
    if proof.check(asserted)!=z3.sat or proof.check(z3.Not(asserted))!=z3.unsat:
        return {"status":"UNVERIFIABLE_GROUP"}
    return {"status":"VERIFIED_ARCHIVED_MARKET_GROUP","date":day,"crop":crop,"market":market,
            "source_rows":len(refs),"reported_amount_twd":str(total),"reported_weight_kg":str(kg),
            "weighted_twd_per_kg":str(ratio),
            "provenance":{"url":URL,"raw_sha256":snapshot,"document_id":doc,"rows":refs},
            "scope":"Historical mass-weighted observation from the specified archive only; not all market volume, live prices or available inventory"}


def crop_summary(markets):
    """Combine the archived amounts and masses, not the market mean prices."""
    if not markets or any(row["status"]!="VERIFIED_ARCHIVED_MARKET_GROUP" for row in markets):
        return None
    amounts=[Fraction(row["reported_amount_twd"]) for row in markets]
    weights=[Fraction(row["reported_weight_kg"]) for row in markets]
    total,kg=sum(amounts),sum(weights)
    if kg<=0:return None
    price=total/kg
    total_z,weight_z,price_z=z3.Reals("crop_amount_total crop_weight_total crop_weighted_rate")
    proof=z3.Solver();proof.set(timeout=5000)
    proof.add(total_z==z3.Sum([q(a) for a in amounts]),weight_z==z3.Sum([q(w) for w in weights]),
              weight_z>0,price_z*q(kg)==total_z)
    claim=z3.And(total_z==q(total),weight_z==q(kg),price_z==q(price))
    if proof.check(claim)!=z3.sat or proof.check(z3.Not(claim))!=z3.unsat:
        return None
    return {"source_rows":sum(row["source_rows"] for row in markets),
            "reported_amount_twd":str(total),"reported_weight_kg":str(kg),"weighted_twd_per_kg":str(price)}


def archived_crop_markets(c,snapshot,day,crop):
    """List all named observed markets for one crop in a verified archive."""
    if not isinstance(crop,str) or not crop or crop.strip()!=crop or len(crop)>32:
        raise ValueError("exact crop code required")
    data,error=read_market_snapshot(c,snapshot,day)
    if error:return {"status":error,"markets":[]}
    doc,rows=data
    cohorts=defaultdict(list)
    for entry,row in rows:
        code=row.get(FIELDS[1]) if isinstance(row,dict) else None
        if not isinstance(code,str) or code.strip()!=crop or row.get(FIELDS[0])!=day:continue
        market=row.get(FIELDS[2])
        if not isinstance(market,str) or not market.strip() or len(market.strip())>32:
            return {"status":"UNVERIFIABLE_MARKET_IDENTITY","markets":[]}
        cohorts[market.strip()].append((entry,row))
    if not cohorts:return {"status":"NO_OBSERVATION","markets":[]}
    if len(cohorts)>100:return {"status":"RESEARCH_BOUND_EXCEEDED","markets":[]}
    markets=[{"market":market,**weighted_group_from_rows(doc,cohorts[market],snapshot,day,crop,market)}
             for market in sorted(cohorts)]
    summary=crop_summary(markets)
    return {"status":"VERIFIED_ARCHIVED_CROP_INVENTORY" if summary is not None else "PARTIAL_ARCHIVED_CROP_INVENTORY",
            "date":day,"crop":crop,"markets":markets,"crop_summary":summary,
            "provenance":{"url":URL,"document_id":doc,"raw_sha256":snapshot},
            "scope":"Markets present for this crop/day in one archived dataset; not live price or complete market coverage."}


def compare_archived_groups(c,snapshot,day,crop,market_a,market_b):
    """Compare exact historical market aggregates, never current trade prices."""
    if market_a==market_b:
        raise ValueError("two distinct market codes are required")
    a=lookup_weighted_group(c,snapshot,day,crop,market_a)
    b=lookup_weighted_group(c,snapshot,day,crop,market_b)
    if any(x.get("status")!="VERIFIED_ARCHIVED_MARKET_GROUP" for x in (a,b)):
        return {"status":"COMPARISON_UNAVAILABLE","market_statuses":[a["status"],b["status"]]}
    if a["provenance"]["document_id"]!=b["provenance"]["document_id"]:
        return {"status":"COMPARISON_UNAVAILABLE"}
    price_a,price_b=(Fraction(x["weighted_twd_per_kg"]) for x in (a,b))
    signed=price_b-price_a
    p_a,p_b,diff,mag=z3.Reals("archived_market_a archived_market_b signed_market_gap absolute_market_gap")
    model=z3.Solver();model.set(timeout=5000)
    model.add(p_a==q(price_a),p_b==q(price_b),diff==p_b-p_a,mag==z3.If(diff<0,-diff,diff))
    claim=z3.And(diff==q(signed),mag==q(abs(signed)))
    if model.check(claim)!=z3.sat or model.check(z3.Not(claim))!=z3.unsat:
        return {"status":"COMPARISON_UNVERIFIED"}
    return {"status":"VERIFIED_ARCHIVED_WEIGHTED_COMPARISON","date":day,"crop":crop,"markets":[a,b],
            "signed_b_minus_a_twd_per_kg":str(signed),"absolute_gap_twd_per_kg":str(abs(signed)),
            "scope":"Separate observed market mixes in one historical archive; no like-for-like trade, inventory or profit claim."}


def trace_comparison_model(amount_a,weight_a,amount_b,weight_b):
    """Bind both observed source rows, then prove their exact unit-price difference."""
    if not all(value>0 for value in (amount_a,weight_a,amount_b,weight_b)):
        raise ValueError("positive source amounts and weights required")
    a,b=amount_a/weight_a,amount_b/weight_b
    gap=b-a
    p_a,p_b,signed,magnitude=z3.Reals("trace_market_a trace_market_b trace_market_signed_gap trace_market_absolute_gap")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(p_a*q(weight_a)==q(amount_a),p_b*q(weight_b)==q(amount_b),
               signed==p_b-p_a,magnitude==z3.If(signed<0,-signed,signed))
    claim=z3.And(p_a==q(a),p_b==q(b),signed==q(gap),magnitude==q(abs(gap)))
    return solver,claim,gap


TRACE_COMPARISON_SCOPE=("Same published trace code in two verified market rows for one crop and day; a code "
                        "is not a common lot, grade or origin. Not a live quote, inventory or profit claim.")


def compare_archived_trace(c,snapshot,day,crop,market_a,market_b,trace):
    """Compare an explicitly requested source trace category; never substitute a market mix."""
    if any(not isinstance(v,str) or not v or v.strip()!=v or len(v)>32 for v in (crop,market_a,market_b,trace)):
        raise ValueError("exact crop, market and trace codes are required")
    if market_a==market_b:
        raise ValueError("two distinct market codes are required")
    a,b=(lookup(c,snapshot,day,crop,market,trace) for market in (market_a,market_b))
    if any(obs["status"]!="VERIFIED_HISTORICAL_OBSERVATION" for obs in (a,b)):
        return {"status":"COMPARISON_UNAVAILABLE","market_statuses":[a["status"],b["status"]]}
    if a["provenance"]["document_id"]!=b["provenance"]["document_id"]:
        return {"status":"COMPARISON_UNAVAILABLE"}
    solver,claim,gap=trace_comparison_model(*(Fraction(obs[key]) for obs in (a,b)
                        for key in ("source_amount_twd","source_weight_kg")))
    if solver.check(claim)!=z3.sat or solver.check(z3.Not(claim))!=z3.unsat:
        return {"status":"COMPARISON_UNVERIFIED"}
    return {"status":"VERIFIED_ARCHIVED_TRACE_COMPARISON","date":day,"crop":crop,"trace_code":trace,
            "markets":[a,b],"signed_b_minus_a_twd_per_kg":str(gap),
            "absolute_gap_twd_per_kg":str(abs(gap)),"scope":TRACE_COMPARISON_SCOPE}


def evaluate(c,run,report,latest,record,*,as_of=None):
    receipt=report.get(KEY,{})
    if receipt.get("status")!="OBSERVED":return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    doc,raw_hash=receipt.get("document_id"),receipt.get("raw_sha256")
    if any(not isinstance(x,str) or not re.fullmatch(r"[0-9a-f]{64}",x) for x in (doc,raw_hash)):
        return {"status":"SOURCE_UNAVAILABLE","reason":"unbound_archive_receipt","checks":[]}
    reference=date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo("Asia/Taipei")).date()
    archive=verified_rows(c,doc,raw_hash)
    if archive is None or type(receipt.get("rows")) is not int or len(archive)!=receipt["rows"]:
        return {"status":"SOURCE_UNAVAILABLE","reason":"unverified_archive_sections","checks":[]}
    row=c.execute("SELECT fetched_at FROM documents WHERE id=?",(doc,)).fetchone()
    try:
        stamp=datetime.fromisoformat(row[0])
        if stamp.utcoffset() is None:raise ValueError("missing timezone")
        captured=stamp.astimezone(ZoneInfo("Asia/Taipei")).date()
    except (ValueError,TypeError,OverflowError):
        return {"status":"SOURCE_UNAVAILABLE","reason":"unverified_capture_date","checks":[]}
    cutoff=min(reference,captured)
    indexed,parsed=zip(*archive)
    groups=defaultdict(list);excluded=Counter();inventory=Counter()
    incomplete_weighted=set();incomplete_range=set()
    def exclude_cohorts(k):
        day,crop,market,trace=k
        incomplete_weighted.add((day,crop,market))
        if trace!="休市":incomplete_range.add((day,crop,trace))
    for (loc,sec,text),row in zip(indexed,parsed):
        try:k=identity(row)
        except (AttributeError,ValueError,TypeError):
            excluded["invalid_identity"]+=1
            # A malformed trace code can still belong to a known market/day.
            if isinstance(row,dict):
                try:day,crop,market,_=identity({**row,FIELDS[3]:"unknown"})
                except (ValueError,TypeError):pass
                else:
                    if day<=cutoff:incomplete_weighted.add((day,crop,market))
            continue
        inventory[k[0].isoformat()]+=1
        if k[0]>reference:excluded["future_observation"]+=1;continue
        if k[0]>captured:excluded["post_capture_observation"]+=1;continue
        if k[-1]=="休市":excluded["market_closed"]+=1;exclude_cohorts(k);continue
        groups[k].append((row,sec,loc,text))
    ready=[];dates=Counter()
    for k,items in sorted(groups.items()):
        if len(items)!=1:
            excluded["non_unique_key"]+=len(items);exclude_cohorts(k);continue
        row,sec,loc,text=items[0]
        try:
            total=numeric(row.get(FIELDS[-2]));kg=numeric(row.get(FIELDS[-1]))
            if not total or not kg:raise ValueError("nonpositive")
        except (ValueError,OverflowError):
            excluded["invalid_or_zero_amount_weight"]+=1;exclude_cohorts(k);continue
        ready.append((k,total,kg,evidence(c,doc,loc,text,sec)))
        dates[k[0].isoformat()]+=1
    checks=[]
    for start in range(0,len(ready),96):
        batch=ready[start:start+96]
        entry,obs=z3.Ints("trace_row observation_day")
        price,kg,total=z3.Reals("observed_price_per_kg kilograms currency_amount")
        terms=[obs<=cutoff.toordinal(),kg>0,z3.Or(*[z3.And(entry==i,obs==k[0].toordinal(),
             kg==q(w),total==q(a),price==q(a/w)) for i,(k,a,w,_) in enumerate(batch)])]
        wrong=z3.Or(*[z3.And(entry==i,price*q(w)!=total) for i,(_,_,w,_) in enumerate(batch)])
        for tag,clause,want in (("evidenced_ratio",z3.BoolVal(True),"SAT"),("incorrect_ratio",wrong,"UNSAT")):
            s=z3.Solver();s.set(timeout=10000);s.add(*terms,clause)
            checks.append(record(c,run,KEY,f"{cutoff}:{start}:{tag}",s,want,[x[-1] for x in batch],SCOPE))
    range_rows=[r for r in ready if (r[0][0],r[0][1],r[0][3]) not in incomplete_range]
    weighted_rows=[r for r in ready if r[0][:3] not in incomplete_weighted]
    comparison=compare_markets(c,run,range_rows,record)
    weighted=weighted_markets(c,run,weighted_rows,record)
    comparison["incomplete_cohorts"]=len(incomplete_range)
    weighted["incomplete_cohorts"]=len(incomplete_weighted)
    ratio_verified=bool(checks) and all(x["matched"] for x in checks)
    # Each report section is supported by a separate proof. The enclosing
    # diagnostic cannot pass when the derived cross-market proof fails.
    status=("NO_MODEL" if not checks else
            "DIAGNOSTIC_Z3" if ratio_verified and comparison["status"]!="FAILED" and weighted["status"]!="FAILED" else "FAILED")
    if status=="FAILED":
        comparison["reports"]=[]
        comparison["top_historical_spreads"]=[]
        weighted["reports"]=[]
    return {"status":status,"archive_document_id":doc,"raw_sha256":raw_hash,
        "capture_date_taipei":str(captured),"effective_cutoff":str(cutoff),
        "rows_modeled":len(ready),"markets_modeled":len({r[0][2] for r in ready}),"snapshot_rows_by_date":dict(inventory),
        "modeled_by_date":dict(dates),"excluded":dict(excluded),"checks":checks,"scope":SCOPE,
        "market_comparison":comparison,"weighted_market_observations":weighted}

def compare_markets(c,run,ready,record):
    """Compare only historical reports with the exact same day, crop and trace code."""
    groups=defaultdict(list)
    for (day,crop,market,trace),gross,weight,ref in ready:
        groups[(day,crop,trace)].append((gross/weight,market,ref,gross,weight))
    pairs=[];facts=[]
    for (day,crop,trace),items in sorted(groups.items()):
        if len({i[1] for i in items})<2:continue
        minimum,maximum=min(x[0] for x in items),max(x[0] for x in items)
        gross=sum(i[3] for i in items);weight=sum(i[4] for i in items)
        pooled=gross/weight
        low_share=sum(w for v,_,_,_,w in items if v==minimum)/weight
        high_share=sum(w for v,_,_,_,w in items if v==maximum)/weight
        pairs.append((minimum,maximum,pooled,gross,weight,low_share,high_share,items))
        facts.append({"date":day.isoformat(),"crop":crop,"trace_code":trace,"markets":len(items),
             "min_observed":str(minimum),"max_observed":str(maximum),"difference":str(maximum-minimum),
             "weighted_observed_per_kg":str(pooled),"total_observed_amount_twd":str(gross),
             "total_observed_weight_kg":str(weight),
             "min_reported_weight_share":str(low_share),
             "max_reported_weight_share":str(high_share),
             "extremes_same_observation_level":minimum==maximum,
             "min_markets":sorted({m for v,m,e,_,_ in items if v==minimum}),
             "max_markets":sorted({m for v,m,e,_,_ in items if v==maximum}),
             "hypothetical_break_even_extra_cost_per_kg":str(maximum-minimum),
             "min_evidence":[e for v,m,e,_,_ in items if v==minimum],"max_evidence":[e for v,m,e,_,_ in items if v==maximum]})
    checks=[];scope="Historical cross-market range for the same crop, date and trace code; no live price, grade, transport cost or executable profit"
    for start in range(0,len(pairs),64):
        batch=pairs[start:start+64]
        group=z3.Int("comparison_group");lo,hi,spread,weighted=z3.Reals("observed_min observed_max range_width weighted_observed_per_kg")
        sl,sh=z3.Reals("minimum_observed_weight_share maximum_observed_weight_share")
        terms=[z3.Or(*[z3.And(group==i,lo==q(low),hi==q(high),weighted==q(pooled),
                              sl==q(low_share),sh==q(high_share))
                       for i,(low,high,pooled,_,_,low_share,high_share,_) in enumerate(batch)]),spread==hi-lo]
        wrong=[]
        for i,(low,high,_,gross,weight,_,_,items) in enumerate(batch):
            values=[q(v) for v,_,_,_,_ in items]
            low_weight=z3.Sum(*[z3.If(lo==q(v),q(w),0) for v,_,_,_,w in items])
            high_weight=z3.Sum(*[z3.If(hi==q(v),q(w),0) for v,_,_,_,w in items])
            wrong.append(z3.And(group==i,z3.Or(
                sl*q(weight)!=low_weight,sh*q(weight)!=high_weight,
                sl<=0,sl>1,sh<=0,sh>1,
                z3.And(lo<hi,sl+sh>1),z3.And(lo==hi,z3.Or(sl!=1,sh!=1)),
                spread<0,weighted<lo,weighted>hi,weighted*q(weight)!=q(gross),z3.Not(z3.Or(*[lo==v for v in values])),
                z3.Not(z3.Or(*[hi==v for v in values])),*[z3.Or(v<lo,v>hi) for v in values])))
        for label,query,want in (("same_group_market_range",z3.BoolVal(True),"SAT"),("inconsistent_extreme_weight_or_weighted_value",z3.Or(*wrong),"UNSAT")):
            s=z3.Solver();s.set(timeout=10000);s.add(*terms,query)
            checks.append(record(c,run,"commodity_trace_market_range",f"{start}:{label}",s,want,
                                 [e for *_,items in batch for _,_,e,_,_ in items],scope))
    # Ranking is of the absolute historical spread, not expected net returns.
    # A hypothetical matching buy/sell requires all extra costs per kg to be
    # strictly below this spread. No availability, grade, or quantity inferred.
    ranked=sorted((f for f in facts if Fraction(f["difference"])>0),
                  key=lambda f:(-Fraction(f["difference"]),f["date"],f["crop"],f["trace_code"]))
    verified=bool(checks) and all(x["matched"] for x in checks)
    return {"status":"DIAGNOSTIC_Z3" if verified else ("FAILED" if checks else "NO_MODEL"),
            "extreme_share_scope":"Fraction of reported historical kilos at each observed extreme; equal extremes refer to the same weight, not additive or executable capacity.",
            "market_groups":len(pairs),"single_market_groups":len(groups)-len(pairs),
            "different_ranges":sum(hi>lo for lo,hi,*_ in pairs),"reports":facts,"checks":checks,"scope":scope,
            "top_historical_spreads":ranked[:20],
            "ranking_scope":"Absolute observed TWD/kg spread only; hypothetical positive difference requires all extra cost per kg strictly below spread; no executable opportunity inferred"}

def weighted_markets(c,run,ready,record):
    """Combine accepted trace sections by exact date, crop and market."""
    groups=defaultdict(list)
    for (day,crop,market,_trace),amount,kg,ref in ready:
        groups[day.isoformat(),crop,market].append((amount,kg,ref))
    scope="Mass-weighted historical amount over accepted trace rows, not all market volume, an available quote or executable profit"
    facts=[];batches=[]
    for (day,crop,market),items in sorted(groups.items()):
        amount=sum(x[0] for x in items)
        weight=sum(x[1] for x in items)
        ratio=amount/weight
        facts.append({"date":day,"crop":crop,"market":market,"rows":len(items),
                      "amount":str(amount),"kilograms":str(weight),"amount_per_kg":str(ratio)})
        batches.append((items,amount,weight,ratio))
    checks=[]
    for start in range(0,len(batches),64):
        batch=batches[start:start+64]
        group=z3.Int("weighted_market_group")
        observed,published_amount,published_kg=z3.Reals(
            "observed_market_amount_per_kg observed_market_amount observed_market_kg")
        terms=[published_kg>0,z3.Or(*[z3.And(group==i,observed==q(ratio),
                       published_amount==z3.Sum([q(x[0]) for x in items]),
                       published_kg==z3.Sum([q(x[1]) for x in items]))
                       for i,(items,_,_,ratio) in enumerate(batch)])]
        wrong=z3.Or(*[z3.And(group==i,z3.Or(published_amount!=q(amount),
                       published_kg!=q(weight),observed*q(weight)!=published_amount))
                      for i,(_,amount,weight,_) in enumerate(batch)])
        for tag,clause,want in (("weighted_amount",z3.BoolVal(True),"SAT"),("incorrect_weighted_amount",wrong,"UNSAT")):
            solver=z3.Solver();solver.set(timeout=10000);solver.add(*terms,clause)
            checks.append(record(c,run,"commodity_trace_weighted_market",f"{start}:{tag}",solver,want,
                         [ref for items,_,_,_ in batch for _,_,ref in items],scope))
    valid=bool(checks) and all(x["matched"] for x in checks)
    return {"status":"DIAGNOSTIC_Z3" if valid else ("FAILED" if checks else "NO_MODEL"),
            "groups":len(facts),"reports":facts if valid else [],"checks":checks,"scope":scope}
