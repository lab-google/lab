"""Reconcile two published domestic letter tables without quoting a transaction."""
from datetime import date,datetime,timezone
import gzip
from pathlib import Path
import re
import unicodedata
import zlib
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section

FULL,SHORT="post_domestic_full_letter","post_domestic_concise_letter"
URLS={FULL:"https://www.post.gov.tw/post/internet/Postal/index.jsp?ID=2050103",
      SHORT:"https://www.post.gov.tw/post/internet/Postal/index.jsp?ID=2020106"}
VERSION="post_domestic_letter_fees_v1"
STATUS="CORROBORATED_ARCHIVED_POSTAGE"
LIMIT=1_000_000
SERVICES=("ordinary","priority","registered","priority-registered")
CELLS={FULL:["普通","限時","掛號","限時掛號"],SHORT:["普通","限時","普通掛號","限時掛號"]}
SCOPE=("Paired public reference tables from the same publisher: domestic letters, whole grams 1–500, four specified "
       "services only, no receipts, oversized-item judgment, lodgment eligibility, delivery guarantee, discount, "
       "orders or current price. The date labels the edition printed on the archived tables.")


def n(text):
    if not re.fullmatch(r"[1-9][0-9]{0,4}",text):raise ValueError("unsupported postage integer")
    return int(text)


def norm(text):
    return re.sub(r"\s+","",unicodedata.normalize("NFKC",text))


def one(values):
    if len(values)!=1:raise ValueError("missing or ambiguous postal table")
    return values[0]


def table(t):
    return [[c for c in r.find_all(["th","td"],recursive=False)] for r in t.select("tr") if r.find_parent("table") is t]


def labels(cells):
    return [norm(c.get_text(" ",strip=True)) for c in cells]


def parse(source,raw):
    if len(raw)>LIMIT:raise ValueError("postal source too large")
    soup=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    body=one(soup.select("#Contents"))
    if source==FULL:
        groups=[x for x in body.select("ul#accordion-2 > li")
                if labels(x.find_all("a",recursive=False))==["信函"]]
        group=one(groups);letter=one(group.select("table.rwd-table--expense"))
        above=letter.find_parent("li")
        text=norm(" ".join(x.get_text(" ",strip=True) for x in above.find_all("p",recursive=False)))
    elif source==SHORT:
        options=[]
        for t in body.select("table.rwd-table--conciseTariffs"):
            cells=table(t)
            if len(cells)>6 and labels(cells[2])[:2]==["信函","普通"]:options.append(t)
        letter=one(options)
        article=letter.find_parent("div",class_="article")
        if article is None:raise ValueError("missing concise letter article")
        text=norm(" ".join(x.get_text(" ",strip=True) for x in article.select(":scope > .Align_Right")))
    else:raise ValueError("unknown postal archive")
    printed=one(list(re.finditer(r"民國(\d{3})年(\d{1,2})月(\d{1,2})日起(?:修正)?實施單位:新臺幣元",text)))
    edition=date(int(printed[1])+1911,int(printed[2]),int(printed[3])).isoformat()
    rows=[labels(cs) for cs in table(letter)]
    out=[]
    if source==FULL:
        if rows[0]!=["重量(公克)",*CELLS[source],"掛號附回執","限時掛號附回執"] or len(rows)<6:
            raise ValueError("full letter header mismatch")
        bandnames=[r[0] for r in rows[1:6]]
        for i,r in enumerate(rows[1:6],2):
            if len(r)!=7:raise ValueError("full letter detail width mismatch")
            out.append({service:{"twd":n(x),"source_row":i,"source_cell":j} for j,(service,x) in
                        enumerate(zip(SERVICES,r[1:5],strict=True),2)})
    else:
        if rows[0]!=["種類","計費標準"] or len(rows[1])!=8 or not all(s.endswith("公克") for s in rows[1][:5]):
            raise ValueError("concise letter header mismatch")
        bandnames=[s.removesuffix("公克") for s in rows[1][:5]]
        picks=[rows[2][1:],*rows[3:6]]
        if [r[0] for r in picks]!=CELLS[source] or any(len(r)<8 for r in picks):
            raise ValueError("concise service shape mismatch")
        for band in range(5):
            out.append({k:{"twd":n(r[1+band]),"source_row":i,"source_cell":2+band+(i==3)} for i,(k,r) in
                        enumerate(zip(SERVICES,picks,strict=True),3)})
    ranges=[];last=0
    for i,band in enumerate(bandnames):
        m=re.fullmatch(r"不逾([0-9]+)" if i==0 else r"([0-9]+)-([0-9]+)",band)
        if not m:raise ValueError("invalid postal weight band")
        begin,end=(1,n(m[1])) if not i else (n(m[1]),n(m[2]))
        if begin!=last+1 or end<begin:raise ValueError("overlapping or gapped postal range")
        ranges.append({"lower_grams":begin,"upper_grams":end,"by_service":out[i]});last=end
    if last!=500:raise ValueError("out-of-scope published ranges")
    charges=[]
    for t in body.select("table.TableStyle_02"):
        cells=table(t)
        if len(cells)>2 and labels(cells[0])==["資費別","計算標準","資費(新台幣元)"]:
            a,b=labels(cells[1]),labels(cells[2])
            if a[:3]==["掛號費","除普通資費外另加","每件"] and b[:2]==["限時費","每件"] and len(a)==4 and len(b)==3:
                if cells[1][1].get("rowspan")!="2":raise ValueError("add-on calculation text not shared")
                charges.append({"registered_twd":n(a[3]),"priority_twd":n(b[2]),
                                "registered_locator":"special tariffs row 2","priority_locator":"special tariffs row 3"})
    return {"edition_effective":edition,"edition_excerpt":printed[0],"weights":ranges,"add_ons":one(charges)}


def sections(data):
    return {"edition":{"edition_effective":data["edition_effective"],"edition_excerpt":data["edition_excerpt"]},
            "add-ons":data["add_ons"],**{"weight:"+str(r["upper_grams"]):r for r in data["weights"]}}


def store(c,source,raw,h):
    if digest(raw)!=h:raise ValueError("archive checksum mismatch")
    data=parse(source,raw)
    doc,new=document(c,source,VERSION,[VERSION,source,h,data],h,{"source_url":URLS[source]})
    if new:
        for loc,r in sections(data).items():section(c,doc,loc,canonical(r))
    return {"status":"OBSERVED","raw_sha256":h,"bands":len(data["weights"])}


def verify(c,raw_dir,source,h,cutoff):
    with gzip.open(Path(raw_dir)/(h+".gz"),"rb") as f:raw=f.read(LIMIT+1)
    if digest(raw)!=h:raise ValueError("archive hash mismatch")
    data=parse(source,raw)
    docs=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
         WHERE d.source_id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",(source,URLS[source],VERSION,h)).fetchall()
    if not docs:raise ValueError("no retained postal edition")
    allowed=[(t,doc,v,m) for at,doc,v,m in docs if (t:=_instant(at))<=cutoff]
    if not allowed:raise LookupError("not yet known")
    obs,doc,v,meta=min(allowed)
    if (v!=digest([VERSION,source,h,data]) or meta!=canonical({"source_url":URLS[source]}) or
            data["edition_effective"]>obs.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()):
        raise ValueError("incorrect postal projection, timestamp or metadata")
    got=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if got!=sorted((digest([doc,loc]),loc,canonical(r)) for loc,r in sections(data).items()):
        raise ValueError("SQLite projection differs")
    return {"document_id":doc,"source_url":URLS[source],"raw_sha256":h,"observed_at":obs.isoformat(),"data":data}


def projection(data):
    return (data["edition_effective"],data["add_ons"],
            [(r["lower_grams"],r["upper_grams"],[r["by_service"][k]["twd"] for k in SERVICES]) for r in data["weights"]])


def bundle(c,raw_dir,shas,known_at):
    cutoff=_instant(known_at)
    if len(shas)!=2 or any(not isinstance(x,str) or not re.fullmatch(r"[a-f0-9]{64}",x) for x in shas):
        raise ValueError("two exact lowercase hashes required")
    try:pack={k:verify(c,raw_dir,k,h,cutoff) for k,h in zip(URLS,shas,strict=True)}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (ValueError,OSError,EOFError,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    if projection(pack[FULL]["data"])!=projection(pack[SHORT]["data"]):
        return {"status":"SOURCES_DISAGREE"}
    return {"status":STATUS,"known_at":cutoff.isoformat(),"packets":pack}


def proofs(data):
    weight,fee=z3.Ints("letter_weight_grams selected_service_postage_twd")
    priority,registered=z3.Bools("priority_service registered_service")
    solver=z3.Solver();solver.set(timeout=5000);solver.add(weight>=1,weight<=500)
    addons=data["add_ons"];checks=[];selectors=[]
    for r in data["weights"]:
        lo,hi,grid=r["lower_grams"],r["upper_grams"],r["by_service"]
        band=z3.And(weight>=lo,weight<=hi);selectors.append(band)
        for k,p,rgs in zip(SERVICES,(False,True,False,True),(False,False,True,True),strict=True):
            published=grid[k]["twd"]
            composed=grid["ordinary"]["twd"]+z3.If(priority,addons["priority_twd"],0)+z3.If(registered,addons["registered_twd"],0)
            checks.append((f"{hi}:{k}",hi,z3.And(band,priority==p,registered==rgs,fee==composed,fee!=published)))
    checks.extend([("no_weight_gap",None,z3.Not(z3.Or(*selectors))),
                   ("no_weight_overlap",None,z3.PbGe([(x,1) for x in selectors],2))])
    return solver,checks


def lookup(c,root,shas,grams,service,edition,known_at):
    if type(grams) is not int or service not in SERVICES or date.fromisoformat(edition).isoformat()!=edition:
        raise ValueError("exact grams, service and YYYY-MM-DD edition required")
    if not 1<=grams<=500:return {"status":"OUTSIDE_SUPPORTED_WEIGHT"}
    b=bundle(c,root,shas,known_at)
    if b["status"]!=STATUS:return b
    packs=b["packets"];data=packs[FULL]["data"]
    if data["edition_effective"]!=edition:return {"status":"NO_EXACT_EFFECTIVE_EDITION"}
    ranger=one([r for r in data["weights"] if r["lower_grams"]<=grams<=r["upper_grams"]])
    hi=ranger["upper_grams"];s,checks=proofs(data)
    if any(s.check(stmt)!=z3.unsat for _,_,stmt in checks):return {"status":"PROOF_UNVERIFIED"}
    result={}
    for k,p in packs.items():
        band=one([v for v in p["data"]["weights"] if v["upper_grams"]==hi])
        result[k]={**{a:b for a,b in p.items() if a!="data"},"cell":band["by_service"][service],
                   "section_id":digest([p["document_id"],"weight:"+str(hi)])}
    return {"status":STATUS,"weight_grams":grams,"published_range":[ranger["lower_grams"],hi],
            "service":service,"postage_twd":ranger["by_service"][service]["twd"],
            "edition_effective":edition,"provenance":result,"known_at":b["known_at"],"scope":SCOPE}


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):return {"status":"SOURCE_UNAVAILABLE"}
    b=bundle(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if b["status"]!=STATUS:return b
    pack=b["packets"];out=[];s,checks=proofs(pack[FULL]["data"])
    for name,hi,stmt in checks:
        refs=[]
        for p in pack.values():
            doc=p["document_id"];rs=sections(p["data"])
            locs=["edition","add-ons","weight:"+str(hi)] if hi else rs
            refs.extend(evidence(c,doc,loc,canonical(rs[loc]),digest([doc,loc])) for loc in locs)
        s.push();s.add(stmt);out.append(record(c,run,VERSION,name,s,"UNSAT",refs,SCOPE));s.pop()
    return {"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in out) else "PROOF_UNVERIFIED","checks":out}
