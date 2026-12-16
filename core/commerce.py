"""Documented public retail-price observations, not resale bids.
Source: https://bijia.tw/developers and https://bijia.tw/openapi.json .
"""
import json,time,re,uuid,unicodedata
from datetime import datetime,date,timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from core.db import source,document,section,evidence,canonical,task
from core.decision import V,N,O,S,C,analyze,profit_ir

BASE="https://bijia.tw"
TRENDING=BASE+"/ai/trending"
DOCS=BASE+"/developers"
def ids_from_list(data,limit=12):
    if not isinstance(data,dict) or data.get("currency")!="TWD" or not isinstance(data.get("items"),list):raise ValueError("unknown product list schema")
    ids=[]
    for item in data["items"]:
        try:
            uid=str(uuid.UUID(item["id"]))
            if item.get("productUrl")!=BASE+"/p/"+uid:continue
        except (ValueError,KeyError,TypeError,AttributeError):continue
        if uid not in ids:ids.append(uid)
    return ids[:limit]

def product_rows(obj,uid,today):
    if not isinstance(obj,dict) or obj.get("id")!=uid or obj.get("productUrl")!=BASE+"/p/"+uid or obj.get("currency")!="TWD":
        raise ValueError("unknown product detail schema")
    if obj.get("mergedInto") or obj.get("warning"):return []
    title=obj.get("title")
    if not isinstance(title,str) or not title or not isinstance(obj.get("stores"),list):raise ValueError("product title/stores")
    rows={}
    for raw_index,item in enumerate(obj["stores"]):
        if not isinstance(item,dict) or item.get("inStock") is not True:continue
        try:
            dt=date.fromisoformat(item["dataDate"]);p=item["price"];store=item["store"];url=item["storeUrl"];host=urlsplit(url).hostname
            if not isinstance(store,str) or not store or not host or urlsplit(url).scheme!="https":continue
            if type(p) is not int or not 0<p<=10**8 or not 0<=(today-dt).days<=7:continue
        except (KeyError,ValueError,TypeError):continue
        key=(store,host,dt.isoformat())
        r={"product_id":uid,"title":title,"product_url":obj["productUrl"],"store":store,"store_url":url,
           "store_host":host,"price_twd":p,"date":dt.isoformat(),"in_stock_observed":True,"source":"bijia.tw","raw_store_index":raw_index}
        if key in rows:
            if rows[key]["price_twd"]!=p or rows[key]["store_url"]!=url:raise ValueError("conflicting store price or listing")
            continue
        rows[key]=r
    return list(rows.values())

def merchant_groups(entries):
    """Conservative aliases, not proof of distinct corporate ownership."""
    parents=list(range(len(entries)))
    def root(i):
        while i!=parents[i]:
            parents[i]=parents[parents[i]]
            i=parents[i]
        return i
    def identity(row):
        label="".join(unicodedata.normalize("NFKC",row["store"]).split()).casefold()
        host=row["store_host"].rstrip(".").removeprefix("www.")
        return label,host
    keys=[identity(row) for row,_ in entries]
    for i,(name,host) in enumerate(keys):
        for j,(other,domain) in enumerate(keys[:i]):
            if (name and name==other) or host==domain or host.endswith("."+domain) or domain.endswith("."+host):
                parents[root(i)]=root(j)
    return [root(i) for i in range(len(entries))]


def collect(c,run,fetch,today=None,limit=12):
    today=today or datetime.now(ZoneInfo("Asia/Taipei")).date()
    if not 1<=limit<=20:raise ValueError("commerce collection bound")
    errors=[];products=0;observations=0;checks=[];groups=0;comparisons=[];empty_products=0;withheld_aliases=0
    try:
        raw,h=fetch(TRENDING);obj=json.loads(raw)
        ids=ids_from_list(obj,limit)
        source(c,"commerce:trending",TRENDING,"commerce")
        doc,new=document(c,"commerce:trending","listing",h,h,{"attribution":DOCS,"source_url":TRENDING})
        if new:
            for i,item in enumerate(obj["items"]):section(c,doc,str(i),canonical(item))
    except Exception as e:
        source(c,"commerce:trending",TRENDING,"commerce","FAILED")
        return {"status":"FAILED","error":type(e).__name__,"missing":"public product catalogue and merchant observations"}
    for uid in ids:
        url=BASE+"/ai/product/"+uid;sid="commerce:"+uid
        try:
            time.sleep(1)
            raw,h=fetch(url);obj=json.loads(raw)
            rows=product_rows(obj,uid,today)
            source(c,sid,url,"commerce")
            # Raw bytes may be unchanged while the 7-day eligibility window
            # changes. Version the selected source rows as well as the raw hash.
            doc,new=document(c,sid,"prices",{"raw_sha256":h,"parser":"retail-raw-index-v2","rows":rows},h,
                             {"attribution":DOCS,"product_url":obj["productUrl"],"source_url":url,"locator_scheme":"json-stores-index-v1"})
            if not rows:
                empty_products+=1
                source(c,sid,url,"commerce","NO_ELIGIBLE_OBSERVATIONS")
                continue
            products+=1;observations+=len(rows);bydate={}
            for row in rows:
                loc="stores:"+str(row["raw_store_index"]);text=canonical(row)
                sec=section(c,doc,loc,text) if new else c.execute("SELECT id FROM document_sections WHERE document_id=? AND locator=?",(doc,loc)).fetchone()[0]
                ev=evidence(c,doc,loc,text,sec)
                bydate.setdefault(row["date"],[]).append((row,ev))
            for dt,entries in bydate.items():
                families=merchant_groups(entries)
                withheld_aliases+=sum(a==b for i,a in enumerate(families) for j,b in enumerate(families) if i!=j)
                if len(set(families))<2:continue
                evs=[ev for _,ev in entries];options=[]
                for i,(r,_ev) in enumerate(entries):
                    for j,(s,_ev2) in enumerate(entries):
                        if families[i]==families[j]:continue
                        options.append(O("and",O("eq",V("purchase_quote"),N(i)),O("eq",V("benchmark_quote"),N(j)),
                            O("eq",V("spread"),N(s["price_twd"]-r["price_twd"]))))
                # Cap at 512 options (decision IR arity), explicitly report truncation.
                if not options:continue
                # Select the largest observed difference between DISTINCT hosts.
                # Store exact witnesses, including ties, without inferring resale.
                best=max(s["price_twd"]-r["price_twd"] for i,(r,_) in enumerate(entries) for j,(s,_) in enumerate(entries) if families[i]!=families[j])
                witnesses=[{"lower_store":r["store"],"higher_store":s["store"],
                    "lower_price_twd":r["price_twd"],"higher_price_twd":s["price_twd"],
                    "lower_url":r["store_url"],"higher_url":s["store_url"],
                    "lower_evidence":e1,"higher_evidence":e2}
                    for i,(r,e1) in enumerate(entries) for j,(s,e2) in enumerate(entries)
                    if families[i]!=families[j] and s["price_twd"]-r["price_twd"]==best]
                comparisons.append({"product_id":uid,"title":entries[0][0]["title"],"date":dt,
                    "gross_observed_savings_twd":best,"break_even_additional_cost_twd":best,
                    "witnesses":witnesses,"scope":"historical retail benchmark, not resale revenue"})
                groups+=1
                for offset in range(0,len(options),512):
                    ir=profit_ir(variables={"purchase_quote":"int","benchmark_quote":"int","spread":"real","additional_cost":"real"},
                      constraints=[C(O("or",*options[offset:offset+512]),evs,"same aggregator item ID, same observation date, no observed merchant alias"),
                                   C(O("ge",V("additional_cost"),N(0)),assumption="unknown incremental shipping/handling/cost")],
                      objective=O("sub",V("spread"),V("additional_cost")),evidence=evs,scope="COST_REDUCTION",
                      missing=["exact SKU/condition independently verified","current stock and checkout price","shipping and other cost","actual resale bid not provided"])
                    checks.extend(analyze(c,run,"commerce",uid+":"+dt+":"+str(offset),ir)["checks"])
        except Exception as exc:
            source(c,sid,url,"commerce","FAILED")
            status=getattr(getattr(exc,"response",None),"status_code",None)
            errors.append({"product_id":uid,"error":type(exc).__name__,"http_status":status})
            if status in (403,429):break
    result={"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "FAILED",
       "products_discovered":len(ids),"products_observed":products,"merchant_observations":observations,"same_date_groups":groups,
       "checks":checks,"errors":errors,"empty_products":empty_products,
       "withheld_same_store_pair_candidates":withheld_aliases,"attribution":DOCS,
       "top_observed_savings":sorted((x for x in comparisons if x["gross_observed_savings_twd"]>0),
            key=lambda x:(-x["gross_observed_savings_twd"],x["product_id"],x["date"]))[:20],
       "scope":"quoted retail comparison, cost reduction only; retail ask is never executable resale price",
       "missing":"verified SKU, current checkout/stock, all costs, actual buyer or executable resale bid"}
    task(c,run,"commerce_research",result["status"],result)
    return result
