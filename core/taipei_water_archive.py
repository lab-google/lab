"""Replay Taipei Water's 2016 monthly usage tariff with two arithmetic encodings."""
from datetime import date,datetime,timezone,timedelta
from decimal import Decimal
import gzip
from pathlib import Path
import re
import unicodedata
import zlib

from bs4 import BeautifulSoup
import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section

OLD,NEW="taipei_water_before_10503","taipei_water_since_10503"
URLS={OLD:"https://www.water.gov.taipei/News_Content.aspx?n=20FD034365D9809C&s=76B58AA13C889CC7&sms=87415A8B9CE81B16",
      NEW:"https://www.water.gov.taipei/News_Content.aspx?n=20FD034365D9809C&s=451916B5DE7ECE31&sms=87415A8B9CE81B16"}
VERSION="taipei_water_historical_usage_v1"
STATUS="VERIFIED_ARCHIVED_USAGE_COMPONENT"
MAX=2_000_000
SCOPE=("Replays the published historical monthly graduated water-usage component for Taipei Water, using "
       "whole cubic metres and the two months adjacent to the 2016 change. Excludes fixed meter fees, "
       "conservation/sewer/other surcharges, special users, bill proration and current or actual charges.")
ROMAN="一二三四五"


def norm(s):
    return re.sub(r"\s+","",unicodedata.normalize("NFKC",s))


def one(items):
    if len(items)!=1:raise ValueError("missing or ambiguous Taipei Water field")
    return items[0]


def cents(s):
    if not re.fullmatch(r"(?:[0-9]{1,7}|[0-9]{1,3}(?:,[0-9]{3}){1,2})(?:\.[0-9]{1,2})?",s):
        raise ValueError("invalid monetary literal")
    return int(Decimal(s.replace(",",""))*100)


def whole(s):
    if not re.fullmatch(r"(?:[0-9]{1,7}|[0-9]{1,3}(?:,[0-9]{3}){1,2})",s):
        raise ValueError("invalid quantity literal")
    return int(s.replace(",",""))


def parse(key,raw):
    if len(raw)>MAX:raise ValueError("Taipei Water archive too large")
    dom=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    heading=norm(one(dom.select("meta[property='og:title']"))["content"])
    phase="以前" if key==OLD else "起"
    prefix="自" if key==NEW else ""
    m=re.fullmatch(prefix+r"(\d{3})年(\d{1,2})月(\d{1,2})日"+phase+r"水費應繳總金額如何計算\?",heading)
    if not m:raise ValueError("wrong historical FAQ")
    cut=date(int(m[1])+1911,int(m[2]),int(m[3]))
    if cut.day!=1:raise ValueError("no whole-month comparison around mid-month change")
    main=one(dom.select("#CCMS_Content .essay"));body=norm(main.get_text(" ",strip=True))
    cutoff_stated=f"自{m[1]}年{m[2]}月{m[3]}日起實施"
    rounding="水費金額計算至元為止，元以下按四捨五入計算"
    # NFKC also reduces full-width punctuation.
    if norm(rounding) not in body or "內含5%營業稅" not in body or key==NEW and cutoff_stated not in body:
        raise ValueError("rounding/tax/effective wording missing")
    tables=[]
    for tb in main.find_all("table"):
        rows=[[norm(cell.get_text(" ",strip=True)) for cell in tr.find_all(["th","td"],recursive=False)]
              for tr in tb.select("tr") if tr.find_parent("table") is tb]
        if rows and rows[0] and rows[0][0]=="用水量級別":tables.append(rows)
    rows=one(tables)
    if (len(rows)!=4 or any(len(v)!=6 for v in rows) or rows[0]!=["用水量級別",*ROMAN] or
            [r[0] for r in rows[1:]]!=["用水量(立方公尺)","每立方公尺單價(元)","累進差額(元)"]):
        raise ValueError("unverified tariff table shape")
    bins=[];previous_max=0;total=0
    for i,(q,rate,floor) in enumerate(zip(*[r[1:] for r in rows[1:]],strict=True),1):
        span=re.fullmatch(r"([0-9,]+)~([0-9,]+)" if i<len(ROMAN) else r"([0-9,]+)以上",q)
        if not span:raise ValueError("malformed usage band")
        lo,hi=whole(span[1]),whole(span[2]) if i<len(ROMAN) else None
        price=cents(rate);adjust=0 if i==1 and floor=="-" else cents(floor)
        if (lo!=previous_max+1 or (hi is not None and hi<lo) or price<=0 or
                previous_max*price-adjust!=total):
            raise ValueError("missing interval or affine discontinuity")
        bins.append({"band":i,"source_column":i+1,"from_m3":lo,"to_m3":hi,
                     "unit_rate_cents_twd_per_m3":price,"progressive_deduction_cents_twd":adjust})
        if hi is not None:total+=(hi-previous_max)*price;previous_max=hi
    sample=one(list(re.finditer(r"用水費\(含營業稅\):([0-9.]+)元【(\d+)-(\d+)度單價】\*(\d+)度-([0-9.]+)元【累進差額】=(\d+)元",body)))
    rate,a,b,q,offset,n=sample.groups()
    quantity=whole(q);round_yuan=whole(n)
    band,amt=calculate(bins,quantity)
    if ((band["from_m3"],band["to_m3"],band["unit_rate_cents_twd_per_m3"],band["progressive_deduction_cents_twd"])
        !=(whole(a),whole(b),cents(rate),cents(offset)) or (amt+50)//100!=round_yuan):
        raise ValueError("official worked example and table disagree")
    return {"announcement_boundary":cut.isoformat(),"phase":phase,"title":heading,
            "published_rounding_excerpt":rounding,"bands":bins,"example":{
                "quantity_m3":quantity,"before_rounding_cents":amt,"rounded_twd":round_yuan,"excerpt":sample[0]}}


def sections(packet):
    return {"method":{k:v for k,v in packet.items() if k!="bands"},
            **{"band:"+str(b["band"]):b for b in packet["bands"]}}


def store(c,key,raw,h):
    if digest(raw)!=h:raise ValueError("invalid water digest")
    data=parse(key,raw);doc,new=document(c,key,VERSION,[VERSION,key,h,data],h,{"source_url":URLS[key]})
    if new:
        for loc,r in sections(data).items():section(c,doc,loc,canonical(r))
    return {"status":"OBSERVED","raw_sha256":h,"bands":len(data["bands"])}


def verify(c,root,key,h,cutoff):
    with gzip.open(Path(root)/(h+".gz"),"rb") as f:raw=f.read(MAX+1)
    if digest(raw)!=h:raise ValueError("invalid water raw archive")
    data=parse(key,raw)
    docs=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
        WHERE s.id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",(key,URLS[key],VERSION,h)).fetchall()
    if not docs:raise ValueError("missing water archive in SQLite")
    eligible=[(t,doc,v,m) for at,doc,v,m in docs if (t:=_instant(at))<=cutoff]
    if not eligible:raise LookupError("archive not known")
    stamp,doc,v,meta=min(eligible)
    if v!=digest([VERSION,key,h,data]) or meta!=canonical({"source_url":URLS[key]}):raise ValueError("SQLite edition mismatch")
    stored=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if stored!=sorted((digest([doc,loc]),loc,canonical(r)) for loc,r in sections(data).items()):
        raise ValueError("SQLite evidence rows mismatch")
    return {"document_id":doc,"source_url":URLS[key],"raw_sha256":h,"observed_at":stamp.isoformat(),"data":data}


def bundle(c,root,shas,known_at):
    cutoff=_instant(known_at)
    if len(shas)!=2 or any(not isinstance(x,str) or not re.fullmatch(r"[0-9a-f]{64}",x) for x in shas):
        raise ValueError("two exact lowercase SHA-256 hashes required")
    try:packets={k:verify(c,root,k,h,cutoff) for k,h in zip(URLS,shas,strict=True)}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (ValueError,OSError,EOFError,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    if packets[OLD]["data"]["announcement_boundary"]!=packets[NEW]["data"]["announcement_boundary"]:
        return {"status":"EDITIONS_DISAGREE"}
    return {"status":STATUS,"known_at":cutoff.isoformat(),"packets":packets}


def calculate(rows,m3):
    selected=one([r for r in rows if r["from_m3"]<=m3 and (r["to_m3"] is None or m3<=r["to_m3"])])
    return selected,m3*selected["unit_rate_cents_twd_per_m3"]-selected["progressive_deduction_cents_twd"]


def model(data):
    # Two independent encodings: affine table line versus summing quantities in each filled band.
    q,affine=z3.Ints("whole_cubic_metres full_tariff_cents")
    s=z3.Solver();s.set(timeout=5000);s.add(q>=1)
    tranche=[]
    for r in data:
        lower=r["from_m3"]-1;upper=r["to_m3"];rate=r["unit_rate_cents_twd_per_m3"]
        use=z3.If(q<=lower,0,q-lower) if upper is None else z3.If(q<=lower,0,z3.If(q<=upper,q-lower,upper-lower))
        tranche.append(use*rate)
    tests=[]
    for r in data:
        gate=q>=r["from_m3"] if r["to_m3"] is None else z3.And(q>=r["from_m3"],q<=r["to_m3"])
        formula=affine==r["unit_rate_cents_twd_per_m3"]*q-r["progressive_deduction_cents_twd"]
        tests.append((r["band"],z3.And(gate,formula,affine!=z3.Sum(tranche))))
    return s,q,affine,z3.Sum(tranche),tests


def lookup(c,root,shas,whole_m3,day,known_at):
    d=date.fromisoformat(day)
    if d.isoformat()!=day or type(whole_m3) is not int or not 1<=whole_m3<=1_000_000:raise ValueError("require YYYY-MM-DD and positive whole m3")
    p=bundle(c,root,shas,known_at)
    if p["status"]!=STATUS:return p
    cut=date.fromisoformat(p["packets"][NEW]["data"]["announcement_boundary"])
    previous=(cut-timedelta(days=1)).replace(day=1);end=(cut+timedelta(days=32)).replace(day=1)
    if not previous<=d<end:return {"status":"OUTSIDE_REPLAY_MONTHS"}
    k=OLD if d<cut else NEW;archive=p["packets"][k];info=archive["data"];r,cost=calculate(info["bands"],whole_m3)
    solver,q,_,tranche,_=model(info["bands"]);half_up=(cost+50)//100
    solver.add(q==whole_m3)
    if solver.check(z3.Or(tranche!=cost,(tranche+50)/100!=half_up))!=z3.unsat:
        return {"status":"PROOF_UNVERIFIED"}
    doc=archive["document_id"]
    return {"status":STATUS,"selected_edition":k,"effective_boundary":cut.isoformat(),"example_billing_day":day,
            "m3":whole_m3,"usage_charge_cents_twd_before_rounding":cost,"usage_charge_rounded_twd":half_up,
            "source":{a:b for a,b in archive.items() if a!="data"},"band":r,"known_at":p["known_at"],
            "evidence_locators":{loc:digest([doc,loc]) for loc in ("method","band:"+str(r["band"]))},"scope":SCOPE}


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):return {"status":"SOURCE_UNAVAILABLE"}
    p=bundle(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if p["status"]!=STATUS:return p
    checks=[]
    for k,archive in p["packets"].items():
        data=archive["data"];doc=archive["document_id"]
        refs=[evidence(c,doc,loc,canonical(value),digest([doc,loc])) for loc,value in sections(data).items()]
        solver,q,_,tranche,tests=model(data["bands"])
        case=data["example"]
        tests=tests+[("official_half_up_example",z3.And(q==case["quantity_m3"],
                            (tranche+50)/100!=case["rounded_twd"]))]
        for band,predicate in tests:
            solver.push();solver.add(predicate)
            checks.append(record(c,run,VERSION,f"{k}:{band}",solver,"UNSAT",refs,SCOPE))
            solver.pop()
    return {"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in checks) else "PROOF_UNVERIFIED","checks":checks}
