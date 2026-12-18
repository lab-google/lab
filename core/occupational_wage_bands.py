"""Archive reconciliation for a specific BLI occupational injury insurance edition."""
import csv
from datetime import date,datetime,timezone
import gzip
import io
import json
from pathlib import Path
import re
import zlib
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section

CSV="bli_occupational_115_csv"
JSON="bli_occupational_115_json"
NOTICE="bli_occupational_116_notice"
URLS={CSV:"https://apiservice.mol.gov.tw/OdService/download/A17000000J-030566-fay",
      JSON:"https://apiservice.mol.gov.tw/OdService/download/A17000000J-030566-hUW",
      NOTICE:"https://www.bli.gov.tw/0110324.html"}
FIELDS=("適用起日","序號","投保薪資等級","月薪資總額","月投保薪資")
EDITION="2026-01-01"
VERSION="bli_occupational_wage_bands_v1"
MAX=1_000_000
STATUS="VERIFIED_ARCHIVED_BLI_BAND"
SCOPE=("Published occupational injury wage-grade table and explicitly announced next edition, "
       "not worker eligibility, an insurance premium, payroll action, benefit or legal coverage determination. "
       "JSON and CSV are two formats from the same publisher, not independent authorities.")


def unique(items):
    if len(items)!=1:raise ValueError("ambiguous occurrence")
    return items[0]


def n(s):
    if not isinstance(s,str) or not re.fullmatch(r"[1-9][0-9]{0,8}",s):
        raise ValueError("non-positive or malformed field")
    return int(s)


def roc(y,m,d):
    return date(int(y)+1911,int(m),int(d)).isoformat()


def object_pairs(items):
    if len(dict(items))!=len(items):raise ValueError("duplicate JSON fields")
    return dict(items)


def parse(key,raw):
    if len(raw)>MAX:raise ValueError("source exceeds limit")
    text=raw.decode("utf-8-sig")
    if key==NOTICE:
        soup=BeautifulSoup(text,"html.parser")
        headline=unique(soup.select(".news-article-title h1")).get_text(" ",strip=True)
        doc=unique(soup.select(".news-article-info")).get_text(" ",strip=True)
        body=unique(soup.select(".text-area")).get_text(" ",strip=True)
        publication=re.fullmatch(r"發布日期：\s*(\d{4}-\d{2}-\d{2})",doc)
        match=re.match(r"(\d{3})年(\d{1,2})月(\d{1,2})日起適用之勞保、災保投保薪資分級表",headline)
        paragraph=unique(list(re.finditer(r"「勞工職業災害保險投保薪資分級表」，自(\d{3})年(\d{1,2})月(\d{1,2})日起第1級投保薪資調整為[0-9,]+元",body)))
        if not publication or not match or match.groups()!=paragraph.groups():
            raise ValueError("announcement date/scope mismatch")
        start=roc(*match.groups()); published=date.fromisoformat(publication[1]).isoformat()
        if not EDITION<published<start:raise ValueError("unexpected publication sequence")
        return {"observed_notice_publication":published,"next_effective_date":start,
                "headline":headline,"scoped_phrase":paragraph[0]}
    if key==JSON:
        payload=json.loads(text,object_pairs_hook=object_pairs)
        if not isinstance(payload,list):raise ValueError("expected list")
    elif key==CSV:
        reader=csv.DictReader(io.StringIO(text,newline=""),strict=True)
        if tuple(reader.fieldnames or ())!=FIELDS:raise ValueError("CSV header mismatch")
        payload=list(reader)
    else:raise ValueError("unknown source")
    if not 2<=len(payload)<=200:raise ValueError("table row count out of range")
    rows=[]
    for i,r in enumerate(payload,1):
        if not isinstance(r,dict) or set(r)!=set(FIELDS):raise ValueError("unexpected shape")
        d,g,level,sal,wage=(r[k] for k in FIELDS)
        if not isinstance(d,str) or not re.fullmatch(r"[0-9]{7}",d) or roc(d[:3],d[3:5],d[5:])!=EDITION:
            raise ValueError("table edition not selected")
        if n(g)!=i or n(level)!=i or not isinstance(sal,str):
            raise ValueError("table sequence mismatch")
        pattern=(r"([0-9]+)元以下" if i==1 else r"([0-9]+)元以上" if i==len(payload) else r"([0-9]+)元至([0-9]+)元")
        m=re.fullmatch(pattern,sal)
        if not m:raise ValueError("ambiguous total-monthly wage condition")
        lo,hi=(None,n(m[1])) if i==1 else (n(m[1]),None) if i==len(payload) else (n(m[1]),n(m[2]))
        rated=n(wage)
        if (hi is not None and (hi!=rated or (lo is not None and lo>hi))) or (hi is None and rated<lo):
            raise ValueError("inconsistent wage bounds")
        if rows and lo!=rows[-1]["upper_twd"]+1:raise ValueError("wage partition gap or overlap")
        rows.append({"grade":i,"source_data_row":i,"lower_twd":lo,"upper_twd":hi,
                     "insured_monthly_wage_twd":rated,"source_condition":sal,"effective_on":EDITION})
    return rows


def row_key(row):return "grade:"+str(row["grade"])


def sections(rows):
    return [(row_key(r),r) for r in rows] if isinstance(rows,list) else [("next-edition",rows)]


def store(c,key,raw,h):
    if digest(raw)!=h:raise ValueError("digest mismatch")
    data=parse(key,raw)
    doc,new=document(c,key,VERSION,[VERSION,key,h,data],h,{"source_url":URLS[key]})
    if new:
        for loc,r in sections(data):section(c,doc,loc,canonical(r))
    return {"status":"OBSERVED","raw_sha256":h,"document_id":doc,
            "published_rows":len(data) if isinstance(data,list) else 1}


def verify(c,root,key,sha,cutoff):
    with gzip.open(Path(root)/(sha+".gz"),"rb") as archive:raw=archive.read(MAX+1)
    if digest(raw)!=sha:raise ValueError("unverified raw archive")
    rows=parse(key,raw)
    matches=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
        WHERE d.source_id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",
        (key,URLS[key],VERSION,sha)).fetchall()
    if not matches:raise ValueError("not in SQLite")
    dates=sorted((_instant(ts),doc,stamp,meta) for ts,doc,stamp,meta in matches)
    eligible=[d for d in dates if d[0]<=cutoff]
    if not eligible:raise LookupError("not yet known")
    obs,doc,version,meta=eligible[0]
    if version!=digest([VERSION,key,sha,rows]) or meta!=canonical({"source_url":URLS[key]}):
        raise ValueError("wrong source version")
    if key==NOTICE and obs.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()<rows["observed_notice_publication"]:
        raise ValueError("notice appears after archive observation")
    expected=sorted((digest([doc,loc]),loc,canonical(x)) for loc,x in sections(rows))
    actual=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if expected!=actual:raise ValueError("SQLite row mismatch")
    return {"document_id":doc,"source_url":URLS[key],"raw_sha256":sha,"observed_at":obs.isoformat(),"rows":rows}


def bundle(c,root,shas,known_at):
    cutoff=_instant(known_at)
    if len(shas)!=3 or any(not isinstance(s,str) or not re.fullmatch(r"[a-f0-9]{64}",s) for s in shas):
        raise ValueError("three exact lowercase hashes required")
    try:packets={k:verify(c,root,k,v,cutoff) for k,v in zip(URLS,shas,strict=True)}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (OSError,EOFError,ValueError,csv.Error,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    if packets[CSV]["rows"]!=packets[JSON]["rows"]:return {"status":"SOURCE_DISAGREEMENT"}
    return {"status":STATUS,"packets":packets,"cutoff":cutoff.isoformat()}


def model(data,stop):
    wage,day,grade,rated=z3.Ints("positive_whole_monthly_wage_twd date_ordinal grade monthly_insured_wage_twd")
    ranges=[]
    for r in data:
        refs=([wage>=r["lower_twd"]] if r["lower_twd"] is not None else [])
        if r["upper_twd"] is not None:refs.append(wage<=r["upper_twd"])
        ranges.append(z3.And(*refs))
    start=date.fromisoformat(EDITION).toordinal();end=date.fromisoformat(stop).toordinal()
    in_window=z3.And(day>=start,day<end)
    selected=z3.And(in_window,z3.Or(*(z3.And(b,grade==r["grade"],rated==r["insured_monthly_wage_twd"])
                                     for r,b in zip(data,ranges,strict=True))))
    solver=z3.Solver();solver.set(timeout=5000);solver.add(wage>0)
    checks=[("no_integer_gap","UNSAT",z3.And(in_window,z3.Not(z3.Or(*ranges)))),
            ("no_integer_overlap","UNSAT",z3.And(in_window,z3.PbGe([(b,1) for b in ranges],2))),
            ("cannot_reuse_at_next_edition","UNSAT",z3.And(day>=end,selected)),
            ("not_yet_effective","UNSAT",z3.And(day<start,selected)),
            ("last_day_and_top_open_range","SAT",z3.And(selected,day==end-1,wage==data[-1]["lower_twd"]))]
    return solver,wage,day,grade,rated,selected,checks


def lookup(c,root,shas,wage,when,known_at):
    if type(wage) is not int or not 0<wage<1_000_000_000:
        raise ValueError("positive whole TWD only")
    day=date.fromisoformat(when)
    if day.isoformat()!=when:raise ValueError("date must be YYYY-MM-DD")
    p=bundle(c,root,shas,known_at)
    if p["status"]!=STATUS:return p
    packs=p["packets"];end=packs[NOTICE]["rows"]["next_effective_date"]
    if not EDITION<=when<end:return {"status":"DATE_OUTSIDE_THIS_ARCHIVED_EDITION"}
    data=packs[CSV]["rows"]
    matches=[r for r in data if (r["lower_twd"] is None or wage>=r["lower_twd"]) and (r["upper_twd"] is None or wage<=r["upper_twd"])]
    if len(matches)!=1:return {"status":"PROOF_UNVERIFIED"}
    r=matches[0];solver,w,d,g,x,condition,_=model(data,end)
    solver.add(condition,w==wage,d==day.toordinal())
    if solver.check(g==r["grade"],x==r["insured_monthly_wage_twd"])!=z3.sat or solver.check(
        z3.Or(g!=r["grade"],x!=r["insured_monthly_wage_twd"]))!=z3.unsat:
        return {"status":"PROOF_UNVERIFIED"}
    provenance={}
    for k,pack in packs.items():
        row=r if k!=NOTICE else pack["rows"];loc=row_key(row) if k!=NOTICE else "next-edition"
        provenance[k]={**{a:b for a,b in pack.items() if a!="rows"},
                       "row":row,"section_id":digest([pack["document_id"],loc])}
    return {"status":STATUS,"examined_date":when,"known_at":p["cutoff"],"band":r,
            "next_effective_date":end,"provenance":provenance,"scope":SCOPE}


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):return {"status":"SOURCE_UNAVAILABLE"}
    p=bundle(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if p["status"]!=STATUS:return p
    packs=p["packets"];rows=packs[CSV]["rows"];end=packs[NOTICE]["rows"]["next_effective_date"]
    refs=[]
    for k,pack in packs.items():
        doc=pack["document_id"]
        for loc,row in sections(pack["rows"]):
            refs.append(evidence(c,doc,loc,canonical(row),digest([doc,loc])))
    solver,*_,scenarios=model(rows,end);results=[]
    for name,expected,predicate in scenarios:
        solver.push();solver.add(predicate)
        results.append(record(c,run,"bli_occupational_archive",name,solver,expected,refs,SCOPE))
        solver.pop()
    return {"status":"DIAGNOSTIC_Z3" if all(r["matched"] for r in results) else "PROOF_UNVERIFIED","checks":results}
