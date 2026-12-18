"""Exact, dated CPC pump reference quotes without claiming a sale or future price."""
from datetime import date,datetime,timezone
from decimal import Decimal
from fractions import Fraction
import gzip
import json
from pathlib import Path
import re
import zlib
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section

DATA,BOARD="cpc_published_price_json","cpc_published_price_board"
URLS={DATA:"https://vipmbr.cpc.com.tw/opendata/mainprodlistprice",
      BOARD:"https://vipmbr.cpc.com.tw/mbwebs/showlistprice.aspx"}
VERSION="cpc_exact_retail_reference_v1"
STATUS="CORROBORATED_ARCHIVED_CPC_REFERENCE"
PUMP=("散裝","一般自用客戶","中油自營站","元/公升")
TYPE="汽柴油零售"
LIMIT=250_000
FIELDS=("產品編號","產品名稱","包裝","銷售對象","交貨地點","計價單位")
HEAD=(*FIELDS,"參考牌價","營業稅","貨物稅","備註")
SCOPE=("Archived reference for general retail customers at CPC-operated stations, per litre in TWD; "
       "not a transaction, today’s pump price, availability, discount, rebate, or arithmetic tax treatment. "
       "Both formats are from CPC, not two independent publishers. Exact effective date only.")


def one(items):
    if len(items)!=1:raise ValueError("missing or ambiguous official CPC field")
    return items[0]


def unique_object(items):
    if len(dict(items))!=len(items):raise ValueError("duplicate CPC JSON field")
    return dict(items)


def nonfinite(_):
    raise ValueError("non-finite CPC price")


def plausible_price(s):
    if not isinstance(s,(str,Decimal,int)) or type(s) is bool:raise ValueError("unexpected price type")
    t=str(s)
    if not re.fullmatch(r"(?:[0-9]{1,8}|[0-9]{1,3}(?:,[0-9]{3}){1,2})(?:\.[0-9]{1,6})?",t):
        raise ValueError("unexpected price representation")
    x=Decimal(t.replace(",",""))
    if not 0<x<=1_000_000:raise ValueError("price outside archive domain")
    return str(Fraction(x))


def inside(row):
    return (row["packaging"],row["buyer"],row["outlet"],row["unit"])==PUMP


def to_date(s):
    if not isinstance(s,str) or not re.fullmatch(r"[0-9]{7}",s):raise ValueError("bad CPC effective date")
    return date(int(s[:3])+1911,int(s[3:5]),int(s[5:])).isoformat()


def row(fields,money,vat,tax,d,n):
    code,name,pack,buyer,where,unit=[x.strip() for x in fields]
    if not re.fullmatch(r"113F [0-9]{7}",code) or not all((name,pack,buyer,where,unit)):
        raise ValueError("unexpected retail product fields")
    return {"product_code":code,"product_name":name,"packaging":pack,"buyer":buyer,"outlet":where,
            "unit":re.sub(r"\s+","",unit),"reference_amount_exact_twd":plausible_price(money),
            "reported_vat_column":vat.strip().removesuffix("%"),"reported_commodity_tax_column":tax.strip(),
            "effective_on":d,"source_record":n}


def key(r):
    return r["product_code"]+":"+r["effective_on"]


def parse(source,raw):
    if len(raw)>LIMIT:raise ValueError("archive exceeds source cap")
    text=raw.decode("utf-8-sig")
    rows=[]
    if source==DATA:
        payload=json.loads(text,parse_float=Decimal,parse_constant=nonfinite,object_pairs_hook=unique_object)
        if not isinstance(payload,list) or not 1<=len(payload)<=1000:raise ValueError("unexpected CPC payload")
        for n,r in enumerate(payload,1):
            if not isinstance(r,dict) or "型別名稱" not in r:raise ValueError("missing product category")
            if r["型別名稱"]!=TYPE:continue
            args=[r.get(k) for k in FIELDS];v=r.get("營業稅_稅捐");tax=r.get("貨物稅")
            if not all(isinstance(t,str) for t in (*args,v,tax)):raise ValueError("incomplete JSON retail identity")
            rows.append(row(args,r.get("參考牌價_金額"),v,tax,to_date(r.get("牌價生效日期")),n))
    elif source==BOARD:
        soup=BeautifulSoup(text,"html.parser")
        if one(soup.select("#Label_prodtype")).get_text(strip=True)!="「汽柴油零售」參考牌價表":
            raise ValueError("not the CPC retail board")
        date_text=one(soup.select("#Label_Date")).get_text(strip=True)
        m=re.fullmatch(r"實施日期:\s*(\d{4})/(\d{1,2})/(\d{1,2})",date_text)
        if not m:raise ValueError("missing board date")
        when=date(*map(int,m.groups())).isoformat()
        grid=one(soup.select("table#MyGridView"))
        cells=[tuple(x.get_text(" ",strip=True) for x in tr.find_all(["td","th"],recursive=False))
               for tr in grid.find_all("tr") if tr.find_parent("table") is grid]
        if not cells or cells[0]!=HEAD:raise ValueError("different retail header")
        for n,r in enumerate(cells[1:],2):
            if len(r)!=len(HEAD):raise ValueError("incomplete HTML retail row")
            rows.append(row(r[:6],r[6],r[7],r[8],when,n))
    else:raise ValueError("invalid source")
    if not rows or len({key(r) for r in rows})!=len(rows):raise ValueError("ambiguous retail rows")
    return rows


def store(c,source,raw,h):
    if digest(raw)!=h:raise ValueError("archive digest mismatch")
    rows=parse(source,raw);doc,new=document(c,source,VERSION,[VERSION,source,h,rows],h,{"source_url":URLS[source]})
    if new:
        for r in rows:section(c,doc,key(r),canonical(r))
    return {"status":"OBSERVED","raw_sha256":h,"retail_rows":len(rows)}


def verify(c,root,source,h,cutoff):
    with gzip.open(Path(root)/(h+".gz"),"rb") as f:raw=f.read(LIMIT+1)
    if digest(raw)!=h:raise ValueError("archive digest mismatch")
    rows=parse(source,raw)
    docs=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
        WHERE d.source_id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",(source,URLS[source],VERSION,h)).fetchall()
    if not docs:raise ValueError("sources are not stored")
    obs=[(t,doc,v,m) for ts,doc,v,m in docs if (t:=_instant(ts))<=cutoff]
    if not obs:raise LookupError("not known yet")
    stamp,doc,v,m=min(obs)
    if v!=digest([VERSION,source,h,rows]) or m!=canonical({"source_url":URLS[source]}):
        raise ValueError("wrong source version")
    got=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    expected=sorted((digest([doc,key(r)]),key(r),canonical(r)) for r in rows)
    if got!=expected:raise ValueError("SQLite rows mismatch")
    return {"document_id":doc,"source_url":URLS[source],"raw_sha256":h,"observed_at":stamp.isoformat(),"rows":rows}


def bundle(c,root,shas,known_at):
    cutoff=_instant(known_at)
    if len(shas)!=2 or any(not isinstance(x,str) or not re.fullmatch(r"[0-9a-f]{64}",x) for x in shas):
        raise ValueError("two exact lowercase SHA-256 values required")
    try:packets={k:verify(c,root,k,v,cutoff) for k,v in zip(URLS,shas,strict=True)}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (ValueError,OSError,EOFError,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    return {"status":STATUS,"known_at":cutoff.isoformat(),"packets":packets,
            "last_observed_local_day":min(_instant(v["observed_at"]).astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()
                                          for v in packets.values())}


def proof(a,b):
    api,site=z3.Reals("cpc_data_price_twd_per_l cpc_board_price_twd_per_l")
    s=z3.Solver();s.set(timeout=5000)
    s.add(api==z3.RealVal(a["reference_amount_exact_twd"]),site==z3.RealVal(b["reference_amount_exact_twd"]))
    return s,api!=site


def commercial(r):
    return {k:v for k,v in r.items() if k!="source_record"}


def lookup(c,root,shas,code,effective,known_at):
    d=date.fromisoformat(effective)
    if d.isoformat()!=effective or not re.fullmatch(r"113F [0-9]{7}",code):
        raise ValueError("require exact CPC product code and YYYY-MM-DD effective date")
    res=bundle(c,root,shas,known_at)
    if res["status"]!=STATUS:return res
    docs=res["packets"];matches={}
    for k,p in docs.items():
        rows=[r for r in p["rows"] if r["product_code"]==code and r["effective_on"]==effective]
        if len(rows)==1:matches[k]=rows[0]
    if any(not inside(r) for r in matches.values()):return {"status":"UNSUPPORTED_SALES_SCOPE"}
    if effective>res["last_observed_local_day"]:
        return {"status":"NOT_EFFECTIVE_IN_ARCHIVED_OBSERVATION"}
    if len(matches)<2:
        return {"status":"SOURCE_PAIR_MISSING_FOR_EXACT_DATE" if matches else "NO_EXACT_PRODUCT_EDITION"}
    a,b=matches[DATA],matches[BOARD]
    if commercial(a)!=commercial(b):return {"status":"SOURCES_DISAGREE"}
    s,diff=proof(a,b)
    if s.check(diff)!=z3.unsat:return {"status":"PROOF_UNVERIFIED"}
    prov={}
    for k,item in matches.items():
        p=docs[k];doc=p["document_id"]
        prov[k]={**{a:b for a,b in p.items() if a!="rows"},"source_record":item["source_record"],
                 "section_id":digest([doc,key(item)])}
    return {"status":STATUS,"known_at":res["known_at"],"quote":commercial(a),"provenance":prov,"scope":SCOPE}


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):return {"status":"SOURCE_UNAVAILABLE"}
    res=bundle(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if res["status"]!=STATUS:return res
    docs=res["packets"];board={key(r):r for r in docs[BOARD]["rows"]};checks=[];blocked=[]
    for a in docs[DATA]["rows"]:
        if not inside(a):continue
        b=board.get(key(a))
        if a["effective_on"]>res["last_observed_local_day"]:
            blocked.append({"product":a["product_code"],"reason":"NOT_EFFECTIVE_IN_ARCHIVED_OBSERVATION"});continue
        if not b or commercial(a)!=commercial(b):
            blocked.append({"product":a["product_code"],"reason":"NO_EXACT_CORROBORATION"});continue
        refs=[]
        for k,r in ((DATA,a),(BOARD,b)):
            doc=docs[k]["document_id"];loc=key(r)
            refs.append(evidence(c,doc,loc,canonical(r),digest([doc,loc])))
        s,different=proof(a,b);s.add(different)
        checks.append(record(c,run,"cpc_archived_reference",key(a),s,"UNSAT",refs,SCOPE))
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "PROOF_UNVERIFIED",
            "checks":checks,"uncorroborated_or_future":blocked}
