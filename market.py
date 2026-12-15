"""Public-source acquisition and auditable finite observations."""
import concurrent.futures
import hashlib
import json
import gzip
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction as F
from pathlib import Path
from urllib.parse import urlsplit, urljoin

import requests
from bs4 import BeautifulSoup
from engine import Edge, assess, enumerate_paths, solve

OUT=Path("out")
STATE=Path("state/catalog.json")
MAX_BOOKS=100
MAX_BYTES=8_000_000
MAX_SKEW=15
B="https://api.bitopro.com/v3"
M="https://max-api.maicoin.com/api/v3"
TW="https://openapi.twse.com.tw"
FEES={
    "bitopro":"https://www.bitopro.com/ns/fees?fee-type=trading",
    "max":"https://support.maicoin.com/en/support/solutions/articles/32000026028-what-are-the-trading-fees-on-max-"
}
def utc():
    return datetime.now(timezone.utc).isoformat()

def dump(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding="utf-8")

def request(url,kind,params=None):
    meta=dict(url=url,kind=kind,started_at=utc(),started_epoch=time.time(),status="FETCH_FAILED")
    try:
        with requests.get(url,params=params,timeout=(6,15),stream=True,
                          headers={"User-Agent":"LAB public data research/0.2"}) as r:
            meta.update(url=r.url,http_status=r.status_code)
            r.raise_for_status()
            raw=bytearray()
            for chunk in r.iter_content(65536):
                raw.extend(chunk)
                if len(raw)>MAX_BYTES: raise ValueError("response exceeds size limit")
            raw=bytes(raw)
            meta.update(received_at=utc(),received_epoch=time.time(),sha256=hashlib.sha256(raw).hexdigest(),
                        server_date=r.headers.get("Date"),content_type=r.headers.get("Content-Type"))
        name=meta["sha256"]+".gz"
        path=OUT/"raw"/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(gzip.compress(raw,mtime=0))
        meta.update(status="FETCHED",snapshot="raw/"+name,bytes=len(raw))
        return meta,raw
    except Exception as e:
        meta.update(error=str(e)[:250],received_at=utc(),received_epoch=time.time())
        return meta,None

def load(meta,raw):
    if raw is None: return None
    try:
        return json.loads(raw,parse_float=Decimal)
    except Exception as e:
        meta.update(status="PARSE_FAILED",error=str(e)[:200])
        return None

def extract_catalog(venue,data):
    if venue=="bitopro":
        data=data["data"]
    if isinstance(data,dict):
        data=data.get("data",data.get("markets"))
    if not isinstance(data,list):
        raise ValueError("unexpected catalog")
    rows=[]
    for x in data:
        if venue=="bitopro":
            if x.get("maintain") is not False: continue
            mid,b,q=x["pair"],x["base"],x["quote"]
        else:
            if x.get("state") in ("disabled","delisted","halted","suspended","inactive") or x.get("status") in ("disabled","delisted","halted","suspended","inactive"): continue
            mid,b,q=x["id"],x["base_unit"],x["quote_unit"]
        if not all(isinstance(v,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}",v) for v in (mid,b,q)):
            continue
        if b.upper()==q.upper(): continue
        rows.append(dict(venue=venue,market=mid,base=b.upper(),quote=q.upper(),metadata=x))
    if len({x["market"] for x in rows})!=len(rows): raise ValueError("duplicate markets")
    return rows

def catalog(venue):
    url=B+"/provisioning/trading-pairs" if venue=="bitopro" else M+"/markets"
    meta,raw=request(url,"catalog"); data=load(meta,raw)
    if data is None: return meta,[]
    try:
        rows=extract_catalog(venue,data)
        if not rows: raise ValueError("empty catalog")
        meta.update(status="PARSED",records=len(rows))
        return meta,rows
    except Exception as e:
        meta.update(status="PARSE_FAILED",error=str(e)[:200])
        return meta,[]

def structural_markets(rows,depth=4):
    """All market IDs in simple cycles involving TWD, without price or profit assumptions."""
    adj=defaultdict(list)
    for x in rows:
        adj[x["base"]].append((x["quote"],x["market"]))
        adj[x["quote"]].append((x["base"],x["market"]))
    found=set(); multi=set(); expansions=0; cut=False
    def go(node,seen,path):
        nonlocal expansions,cut
        if cut or len(path)==depth: return
        for dst,mid in adj[node]:
            expansions+=1
            if expansions>200000:
                cut=True;return
            if dst=="TWD":
                if path:
                    found.update(path+[mid])
                    if len(path)>=2: multi.update(path+[mid])
            elif dst not in seen and len(path)+1<depth:
                go(dst,seen|{dst},path+[mid])
            if cut:return
    go("TWD",{"TWD"},[])
    return found,multi,cut

def book(row):
    venue,mid=row["venue"],row["market"]
    if venue=="bitopro":
        meta,raw=request(B+"/order-book/"+mid,"book",{"limit":5})
    else:
        meta,raw=request(M+"/depth","book",{"market":mid,"limit":5})
    meta.update(venue=venue,market=mid)
    data=load(meta,raw)
    if data is None: return meta,None
    try:
        if "data" in data and isinstance(data["data"],dict):data=data["data"]
        def side(levels):
            pairs=[]
            for x in levels:
                p,n=(x["price"],x["amount"]) if isinstance(x,dict) else x[:2]
                p,n=F(str(p)),F(str(n))
                if p>0 and n>0:pairs.append((p,n))
            return pairs
        bids=sorted(side(data["bids"]),reverse=True);asks=sorted(side(data["asks"]))
        if not bids or not asks or bids[0][0]>asks[0][0]:
            raise ValueError("missing/crossed book")
        meta.update(status="PARSED",source_timestamp=data.get("timestamp",data.get("at",data.get("ts"))))
        return meta,dict(row,bid=bids[0],ask=asks[0],evidence=meta["sha256"],
                         time=meta["received_epoch"],started=meta["started_epoch"],
                         source_timestamp=meta["source_timestamp"])
    except Exception as e:
        meta.update(status="PARSE_FAILED",error=str(e)[:200])
        return meta,None

def fee_source(venue):
    # Public structured fee schedules, no account endpoint or access circumvention.
    url="https://max-api.maicoin.com/api/v2/vip_levels" if venue=="max" else B+"/provisioning/limitations-and-fees"
    meta,raw=request(url,"fee_schedule");data=load(meta,raw)
    try:
        if venue=="max":
            rows=data if isinstance(data,list) else data.get("data",data.get("vip_levels",[]))
            candidates=[x for x in rows if str(x.get("level",x.get("vip_level",x.get("rank",x.get("id")))))=="0" and "taker_fee" in x]
            field="taker_fee"
        else:
            d=data.get("data",data)
            rows=d["tradingFeeRate"]
            candidates=[x for x in rows if str(x.get("rank",x.get("level")))=="0" and "takerFee" in x]
            field="takerFee"
        if len(candidates)==1:
            row=candidates[0];f=F(str(row[field]))
            if 0<f<F("0.02"):
                meta.update(status="PARSED",evidence={"tier":row,"field":field},fee_rate=str(f))
                return [meta],f
    except (TypeError,KeyError,AttributeError,ValueError):
        pass
    if meta["status"]=="FETCHED":meta["status"]="UNVERIFIED_TERMS"
    html,f=fee_page(venue)
    return [meta,html],f

def fee_page(venue):
    meta,raw=request(FEES[venue],"fee_terms")
    if raw is None:return meta,None
    soup=BeautifulSoup(raw,"html.parser")
    t=soup.get_text(" ",strip=True)
    if venue=="max":
        m=re.search(r"Taker Fee:\s*([0-9]+(?:\.[0-9]+)?)%\s*per executed trade value",t,re.I)
        if m:
            meta.update(status="PARSED",evidence=m.group(0),fee_rate=str(F(m.group(1))/100))
            return meta,F(m.group(1))/100
    if venue=="bitopro":
        m=re.search(r"VIP\s*0\s*<\s*[\d,]+\s*TWD\s*或\s*<\s*[\d,]+\s*BITO\s+([0-9.]+)%\s*/\s*([0-9.]+)%",t)
        if m:
            f=F(m.group(2))/100
            meta.update(status="PARSED",evidence=m.group(0),fee_rate=str(f))
            return meta,f
    # A rate without a verified tier, applicability and fee currency is not a usable rule.
    meta.update(status="UNVERIFIED_TERMS")
    return meta,None

def edges_from_books(venue,books,fee):
    es=[]
    for b in books:
        base=venue+":"+b["base"]; quote=venue+":"+b["quote"]
        bp,bn=b["bid"];ap,an=b["ask"]
        # BitoPro publishes minimum limit quantities; they are not assumed to
        # describe every market order. Use the minimum where explicitly known.
        md=b["metadata"]
        minimum=F(str(md.get("minLimitBaseAmount") or md.get("min_base_amount") or "0"))
        quote_min=F(str(md.get("min_quote_amount") or md.get("minMarketBuyQuoteAmount") or "0"))
        qmin=max(minimum*ap,quote_min)
        sellmin=max(minimum,quote_min/bp if venue=="max" else F(0))
        digits=md.get("base_unit_precision") if venue=="max" else md.get("amountPrecision")
        lot=F(1,10**int(digits)) if digits is not None and 0<=int(digits)<=18 else None
        # Fee mode is an output-deduction scenario, not proof of fee currency,
        # rounding, order-size precision, taxes or withdrawals.
        es.extend([
            Edge(venue+":"+b["market"]+":sell",base,quote,bp,bn,b["evidence"],fee,sellmin,lot_in=lot),
            Edge(venue+":"+b["market"]+":buy",quote,base,1/ap,ap*an,b["evidence"],fee,qmin,lot_out=lot)])
    return es

def withdrawal_source(venue):
    url=M+"/currencies" if venue=="max" else B+"/provisioning/currencies"
    meta,raw=request(url,"currency_rules");data=load(meta,raw)
    try:
        rows=data if isinstance(data,list) else data["data"]
        rows=[x for x in rows if str(x.get("id",x.get("currency",x.get("code","")))).lower()=="twd"]
        if len(rows)!=1:raise ValueError("TWD not unique")
        row=rows[0]
        if venue=="max":
            ns=row.get("networks",[])
            candidates=ns if ns else [row]
            values={(str(x["withdrawal_fee"]),str(x["min_withdrawal_amount"])) for x in candidates
                    if "withdrawal_fee" in x and "min_withdrawal_amount" in x}
        else:
            values={(str(row["withdrawFee"]),str(row["minWithdraw"]))}
        if len(values)!=1:raise ValueError("ambiguous fee")
        f,mi=map(F,next(iter(values)))
        if f<0 or mi<0:raise ValueError("invalid withdrawal")
        meta.update(status="PARSED",evidence=row,withdrawal_fee=str(f),min_withdrawal=str(mi))
        return meta,f,mi
    except (TypeError,KeyError,ValueError,AttributeError):
        if meta["status"]=="FETCHED":meta["status"]="UNVERIFIED_TERMS"
        return meta,None,None

def epoch(x):
    try:
        a=float(x)
        if a>1e12:a/=1000
        return a if a>1e9 else None
    except (TypeError,ValueError):return None

def recheck_paths(venue,books,fee,withdrawal,withdraw_min):
    metas=[];results=[];start=venue+":TWD";by_id={b["market"]:b for b in books}
    paths,_,cut=enumerate_paths(edges_from_books(venue,books,fee),start,4)
    paths=sorted((p for p in paths if p[0]>1),key=lambda p:p[0],reverse=True)
    for factor,path in paths[:6]:
        mids=list(dict.fromkeys(e.id.split(":")[1] for e in path))
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            items=list(pool.map(book,[by_id[mid] for mid in mids]))
        metas.extend(m for m,b in items);fresh=[b for m,b in items if b]
        rec=dict(original_route=[e.id for e in path],original_gross_factor=str(factor),
                 books=len(fresh),expected_books=len(mids),confirmed=0)
        if len(fresh)!=len(mids):
            rec["status"]="INCOMPLETE_RECHECK";results.append(rec);continue
        stamps=[epoch(b["source_timestamp"]) for b in fresh]
        receipt_skew=max(b["time"] for b in fresh)-min(b["started"] for b in fresh)
        source_skew=max(stamps)-min(stamps) if all(x is not None for x in stamps) else None
        source_fresh=all(x is not None and abs(b["time"]-x)<=5 for b,x in zip(fresh,stamps))
        rec.update(receipt_skew=receipt_skew,source_skew=source_skew,source_fresh=source_fresh,
                   status="NEAR_TIME_OBSERVATION" if source_fresh and source_skew<=2 and receipt_skew<=3 else "TIMING_UNKNOWN")
        es=edges_from_books(venue,fresh,fee);lookup={e.id:e for e in es}
        fac=F(1)
        for e in path:fac*=lookup[e.id].rate
        rec["new_gross_factor"]=str(fac)
        rec["new_gross_percent"]=float((fac-1)*100)
        rec["gross_check"]=solve(es,start,len(path),mode="gross")
        if fee is not None:
            rec["output_fee_scenario_percent"]=float((fac*(1-fee)**len(path)-1)*100)
            rec["fee_check"]=solve(es,start,len(path),mode="fee")
            if withdrawal is not None:
                rec["fee_and_withdrawal_check"]=solve(es,start,len(path),mode="fee",cash_cost=withdrawal,
                                                     minimum=max(F(1),withdraw_min or F(0)))
        rec["evidence"]=[b["evidence"] for b in fresh];results.append(rec)
        time.sleep(.5)
    return dict(candidate_count=len(paths),selected=len(results),truncated=cut or len(paths)>6,results=results),metas

def evaluate_venue(venue,previous):
    metas=[];cm,rows=catalog(venue);metas.append(cm)
    fms,fee=fee_source(venue);metas.extend(fms)
    fm=fms[-1]
    wm,withdrawal,withdraw_min=withdrawal_source(venue);metas.append(wm)
    seen=set(previous.get(venue,[])); current={r["market"] for r in rows}
    found,multi,topology_cut=structural_markets(rows)
    ordered=sorted([r for r in rows if r["market"] in found],
                   key=lambda r:(r["market"] not in multi,r["market"] in seen,r["market"]))
    selected=ordered[:MAX_BOOKS];books=[]
    # Sequential per venue to respect a conservative public API request rate.
    for row in selected:
        bm,b=book(row);metas.append(bm)
        if b is not None:books.append(b)
        time.sleep(.25)
    # Retain the newest coherent observation window. Receipt timestamps are
    # not proof of simultaneous exchange timestamps; report both and never
    # claim a synchronized executable price.
    last=max((b["time"] for b in books),default=0)
    fresh=[b for b in books if last-b["started"]<=MAX_SKEW]
    result=dict(venue=venue,catalog_count=len(rows),newly_observed=sorted(current-seen) if seen else [],
                baseline_available=bool(seen),removed=sorted(seen-current) if rows else [],
                structural_markets=len(found),selected=len(selected),book_count=len(books),
                coverage_truncated=topology_cut or len(ordered)>len(selected),
                coherent_subset=len(fresh),receipt_window_seconds=MAX_SKEW,
                source_synchrony_verified=False,fee_evidence=fm.get("evidence"),
                fee_rate=str(fee) if fee is not None else None,withdrawal_fee=str(withdrawal) if withdrawal is not None else None,
                withdrawal_min=str(withdraw_min) if withdraw_min is not None else None,confirmed=0,
                limitations=["snapshot observations, not simultaneous executable orders",
                             "fractional amount relaxation; exchange rounding, fee currency, tax and withdrawal unverified",
                             "no external transfers or identity eligibility assumed",
                             "two-round depth simulation is not future replenishment",
                             "terminal TWD is a venue balance, not verified bank cash"])
    # Entire snapshot is only a diagnostic; bounded window is evaluated separately.
    result["all_observed_diagnostic"]=assess(edges_from_books(venue,books,fee),venue+":TWD")
    result["receipt_window_diagnostic"]=assess(edges_from_books(venue,fresh,fee),venue+":TWD")
    result["fresh_rechecks"],rm=recheck_paths(venue,books,fee,withdrawal,withdraw_min);metas.extend(rm)
    return result,metas,rows,books,sorted(current) if rows else sorted(seen)

def discover_twse():
    metas=[];found=[]
    sm,raw=request(TW+"/v1/swagger.json","source_catalog");metas.append(sm)
    data=load(sm,raw)
    if isinstance(data,dict) and isinstance(data.get("paths"),dict):
        for path,methods in data["paths"].items():
            if not re.fullmatch(r"/[A-Za-z0-9_/-]+",path) or "//" in path:continue
            method=methods.get("get",{})
            label=str(method.get("summary",""))+" "+str(method.get("description",""))
            if re.search(r"新上市|初次上市|上市公司基本資料|除權息|ETF|上市個股日成交|公告",label,re.I):
                required=[x for x in method.get("parameters",[]) if x.get("required")]
                if required:continue
                found.append(dict(path=path,label=label[:300],source=sm.get("sha256")))
        sm.update(status="PARSED",discovered=len(found))
    # Daily observations are not executable quotes. Preserve independently.
    primary="/exchangeReport/STOCK_DAY_ALL"
    selected=[primary]+[x["path"] for x in sorted(found,key=lambda z:z["path"]) if x["path"]!=primary][:5]
    stats=[]
    for path in selected:
        dm,raw=request(TW+"/v1"+path.removeprefix("/v1"),"stock_observation");metas.append(dm)
        obj=load(dm,raw)
        if isinstance(obj,list):
            dm.update(status="PARSED",records=len(obj));stats.append(dict(path=path,records=len(obj)))
        time.sleep(.3)
    return dict(discovered=found,selected=selected,observations=stats,
                limitation="catalog and daily observations only; no synchronized stock execution model"),metas

def discover_announcements():
    url="https://www.bitopro.com/ns/announcements"
    meta,raw=request(url,"announcement_index")
    metas=[meta];links=[]
    if raw:
        soup=BeautifulSoup(raw,"html.parser")
        for a in soup.select("a[href]"):
            u=urljoin(url,a["href"]);p=urlsplit(u)
            if p.scheme=="https" and p.hostname=="www.bitopro.com" and re.fullmatch(r"/ns/(?:[a-zA-Z-]+/)?announcements/\d+",p.path):
                links.append("https://"+p.hostname+p.path)
        links=sorted(set(links),key=lambda u:int(u.rsplit("/",1)[1]),reverse=True)
        meta.update(status="PARSED" if links else "NO_INDEX_ITEMS",discovered=len(links))
    for link in links[:8]:
        m,_=request(link,"announcement_document");metas.append(m);time.sleep(.3)
    return dict(discovered=links,selected=links[:8],status="COLLECTED_NOT_SEMANTICALLY_COMPILED"),metas

def run():
    OUT.mkdir(exist_ok=True)
    try:previous=json.loads(STATE.read_text())
    except (OSError,ValueError):previous={}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        jobs={v:pool.submit(evaluate_venue,v,previous) for v in ("bitopro","max")}
        stock=pool.submit(discover_twse);ann=pool.submit(discover_announcements)
        venue_results=[];sources=[];catalogs=[];books=[];current={}
        for v,f in jobs.items():
            try:
                result,meta,rows,bs,seen=f.result()
                venue_results.append(result);sources.extend(meta);catalogs.extend(rows);books.extend(bs);current[v]=seen
            except Exception as e:
                venue_results.append(dict(venue=v,status="FAILED",error=str(e)[:300]));current[v]=previous.get(v,[])
        stocks,sm=stock.result();notices,am=ann.result();sources.extend(sm+am)
    dump(STATE,current)
    dump(OUT/"catalog.json",catalogs);dump(OUT/"books.json",books);dump(OUT/"sources.json",sources)
    result=dict(generated_at=utc(),venue_results=venue_results,stock_sources=stocks,announcements=notices,
                source_count=len(sources),fetch_failures=sum(x["status"]=="FETCH_FAILED" for x in sources),
                parse_failures=sum(x["status"]=="PARSE_FAILED" for x in sources),
                confirmed=0,scope="bounded read-only research; no legally reviewed positive bank-cash cycle",
                limitations=["structured source adapters only; open-ended semantic compilation not implemented",
                             "no cross-venue transfers, credit reward composition or stock execution model",
                             "public data; no accounts, no orders"])
    dump(OUT/"result.json",result)
    summary=dict(sources=result["source_count"],fetch_failures=result["fetch_failures"],parse_failures=result["parse_failures"],
                 confirmed=0,stock_discovered=len(stocks["discovered"]),stock_observations=stocks["observations"],
                 announcements=len(notices["discovered"]),venues=[])
    for v in venue_results:
        d=v.get("all_observed_diagnostic",{});w=v.get("receipt_window_diagnostic",{})
        summary["venues"].append({**{k:v.get(k) for k in ("venue","catalog_count","selected","book_count","coherent_subset","fee_rate","coverage_truncated","error")},
                                  "cycles":d.get("simple_cycles"),"gross_positive":d.get("gross_positive_cycles"),
                                  "best_gross_percent":d.get("best_gross_percent"),
                                  "z3_checks":len(d.get("checked",[])),
                                  "z3_sat":sum(x["status"]=="SAT" for x in d.get("checked",[])),
                                  "window_cycles":w.get("simple_cycles"),"window_positive":w.get("gross_positive_cycles"),
                                  "window_z3":len(w.get("checked",[])),
                                  "withdrawal_fee":v.get("withdrawal_fee"),"fresh_rechecks":v.get("fresh_rechecks")})
    print("LAB_SUMMARY "+json.dumps(summary,ensure_ascii=False,separators=(",",":")),flush=True)
    if not any(v.get("book_count",0) for v in venue_results):
        raise SystemExit("No usable order book data; see evidence artifact")
if __name__=="__main__":
    run()
