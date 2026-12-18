"""Exact same-day official closing reference, never a retail or executable quote."""
import csv
from datetime import date,datetime
from decimal import Decimal
import gzip
import io
from pathlib import Path
from zoneinfo import ZoneInfo
import re
import zlib

from bs4 import BeautifulSoup
import z3

from core.db import canonical,digest,document,evidence,section

DAILY="cbc_interbank_close_csv"
RESEARCH="cbc_fx_research_series"
ANNUAL="cbc_2025_interbank_table"
URLS={
    DAILY:"https://www.cbc.gov.tw/public/data/OpenData/%E5%A4%96%E5%8C%AF%E5%B1%80/FTDOpenData015.csv",
    RESEARCH:"https://www.cbc.gov.tw/public/data/OpenData/%E7%B6%93%E7%A0%94%E8%99%95/EG51D01.csv",
    ANNUAL:"https://www.cbc.gov.tw/tw/cp-2151-188471-bc29b-1.html",
}
HEADERS={
    DAILY:["日期","NTD/USD"],
    RESEARCH:["日","美元即期匯率-銀行與顧客間交易匯率-買進(%)","美元即期匯率-銀行與顧客間交易匯率-賣出(%)",
              "美元即期匯率-銀行間收盤匯率(%)","美元即期匯率-日平均(%)","遠期信用狀美金利率（年息）(%)"],
}
VERSION="cbc_interbank_close_v1"
MAX=2_000_000
STATUS="CORROBORATED_HISTORICAL_INTERBANK_CLOSE"
SCOPE=("Same-day published interbank close in TWD per USD only; publisher's different presentations "
       "are corroborating views, not independent pricing venues. Research-source '%' column label is "
       "preserved; only exact digits matching the explicitly denominated daily file count. No retail "
       "bid/ask, quote time, eligibility, holiday inference, settlement, fee or execution.")


def _date(value,html=False):
    pattern=r"([0-9]{4})/([0-9]{1,2})/([0-9]{1,2})" if html else r"([0-9]{4})([0-9]{2})([0-9]{2})"
    m=re.fullmatch(pattern,value)
    if not m:
        raise ValueError("invalid CBC calendar field")
    return date(*map(int,m.groups())).isoformat()


def _close(raw,missing_allowed):
    if raw=="-" and missing_allowed:
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,2}(?:\.[0-9]{1,3})?",raw):
        raise ValueError("invalid CBC exact close field")
    return int(Decimal(raw)*1000)


def parse(key,raw):
    if key not in URLS or len(raw)>MAX:
        raise ValueError("invalid CBC closing source")
    values=[];seen=set()
    def add(day,value,locator,heading):
        if day in seen:
            raise ValueError("duplicate CBC date")
        seen.add(day)
        values.append({"day":day,"printed_close":value,"close_thousandths":_close(value,key==RESEARCH),
                       "locator":locator,"printed_column":heading})
    if key in (DAILY,RESEARCH):
        r=csv.reader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
        if next(r,None)!=HEADERS[key]:
            raise ValueError("unverified CBC close CSV header")
        col=1 if key==DAILY else 3
        terminal=False
        for row in r:
            if not row and key==RESEARCH and not terminal:
                terminal=True
                continue
            if terminal or len(row)!=len(HEADERS[key]):
                raise ValueError("incomplete CBC close CSV row")
            add(_date(row[0]),row[col],f"csv:line:{r.line_num}:col:{col+1}",HEADERS[key][col])
    else:
        d=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
        if not d.title or not re.fullmatch(r".*─日資料",d.title.get_text(strip=True)) or "2025年 新臺幣對美元銀行間成交之收盤匯率" not in d.title.get_text(strip=True):
            raise ValueError("unverified CBC historical table title")
        tables=d.select("section.cp table")
        if len(tables)!=1:
            raise ValueError("ambiguous CBC historical closing table")
        rows=[[n.get_text(strip=True) for n in t.find_all(["th","td"],recursive=False)] for t in tables[0].select("tr")]
        if not rows or rows[0]!=["Date","NTD/USD"]:
            raise ValueError("unverified CBC historical closing header")
        for i,row in enumerate(rows[1:],2):
            if len(row)!=2:
                raise ValueError("malformed CBC historical closing row")
            day=_date(row[0],html=True)
            if not day.startswith("2025-"):
                raise ValueError("outside CBC historical table year")
            add(day,row[1],f"html:section.cp:table:tr:{i}:col:2","NTD/USD")
    if not values:
        raise ValueError("empty CBC closing source")
    return sorted(values,key=lambda r:r["day"])


def _body(key,sha,rows):
    return [VERSION,key,sha,rows]


def _meta(key,rows):
    return {"source_url":URLS[key],"parser":VERSION,"rows":len(rows),
            "first":rows[0]["day"],"last":rows[-1]["day"]}


def store(c,key,raw,sha):
    if digest(raw)!=sha:
        raise ValueError("CBC closing raw digest mismatch")
    rows=parse(key,raw)
    meta=_meta(key,rows)
    doc,new=document(c,key,"snapshot",_body(key,sha,rows),sha,meta)
    if new:
        section(c,doc,"archive_inventory",canonical(meta))
        for r in rows:
            section(c,doc,r["locator"],canonical(r))
    return {"status":"OBSERVED","document_id":doc,"raw_sha256":sha,**meta}


def verified(c,root,key,sha):
    if not isinstance(sha,str) or not re.fullmatch(r"[a-f0-9]{64}",sha):
        raise ValueError("explicit CBC archive SHA-256 required")
    with gzip.open(Path(root)/(sha+".gz"),"rb") as f:
        raw=f.read(MAX+1)
    if digest(raw)!=sha:
        raise ValueError("CBC archive digest mismatch")
    rows=parse(key,raw)
    wanted=canonical(_meta(key,rows))
    header=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s
        ON s.id=d.source_id AND s.url=? WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=?
        ORDER BY d.fetched_at DESC,d.id LIMIT 1""",(URLS[key],key,sha)).fetchone()
    if not header:
        raise ValueError("CBC closing snapshot not in SQLite")
    doc,fp,meta,stamp=header
    t=datetime.fromisoformat(stamp)
    if (t.utcoffset() is None or meta!=wanted or fp!=digest(_body(key,sha,rows))
            or rows[-1]["day"]>t.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()):
        raise ValueError("CBC closing snapshot header mismatch")
    expected=sorted([(digest([doc,"archive_inventory"]),"archive_inventory",wanted),
                     *((digest([doc,r["locator"]]),r["locator"],canonical(r)) for r in rows)])
    actual=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if actual!=expected:
        raise ValueError("CBC closing rows differ from sealed source")
    common={"source_url":URLS[key],"raw_sha256":sha,"document_id":doc,"fetched_at":t.isoformat(),
            "first_day":rows[0]["day"],"last_day":rows[-1]["day"]}
    return common,{r["day"]:r for r in rows}


def _model(values):
    vals=[z3.Int(f"source_close_{i}_thousandths") for i in range(len(values))]
    known=[z3.Bool(f"source_has_exact_day_{i}") for i in range(len(values))]
    agreed=z3.Bool("all_required_sources_corroborate")
    reported=z3.Int("corroborated_close_thousandths_twd_per_usd")
    s=z3.Solver()
    s.set(timeout=5000)
    s.add(*[flag==(v is not None) for flag,v in zip(known,values,strict=True)],
          *[var==v for var,v in zip(vals,values,strict=True) if v is not None],
          agreed==z3.And(*known,*[v==vals[0] for v in vals[1:]]),
          z3.Implies(agreed,reported==vals[0]))
    ok=all(v is not None and v==values[0] for v in values)
    good,bad=(z3.And(agreed,reported==values[0]),z3.Or(z3.Not(agreed),reported!=values[0])) if ok else (z3.Not(agreed),agreed)
    return s,good,bad


def _compare(data,day):
    values=[];receipts={}
    for key,(meta,index) in data.items():
        r=index.get(day)
        v=r["close_thousandths"] if r is not None else None
        locator=r["locator"] if r else "archive_inventory"
        kind=("OBSERVED" if v is not None else "EXPLICIT_NO_VALUE" if r else "OUTSIDE_SOURCE_RANGE"
              if not meta["first_day"]<=day<=meta["last_day"] else "NO_EXACT_DAY")
        rec={**meta,"status":kind,"locator":locator,"section_id":digest([meta["document_id"],locator])}
        if r:
            rec["printed_column"]=r["printed_column"]
        values.append(v);receipts[key]=rec
    if None in values:
        state="SOURCE_DATE_NOT_CORROBORATED"
    elif len(set(values))!=1:
        state="SOURCE_VALUE_DISAGREEMENT"
    else:
        state=STATUS
    out={"status":state,"day":day,"provenance":receipts,"scope":SCOPE}
    if state==STATUS:
        out.update({"rate_thousandths_twd_per_usd":values[0],"measurement":"interbank_close_reference"})
    return out,values


def members(year):
    return (DAILY,RESEARCH,ANNUAL) if year==2025 else (DAILY,RESEARCH)


def _year(day):
    if not isinstance(day,str) or not re.fullmatch(r"(2025|2026)-[0-9]{2}-[0-9]{2}",day):
        raise ValueError("date must be YYYY-MM-DD within archived 2025 or 2026 scope")
    return date.fromisoformat(day).year


def lookup(c,raw_dir,snapshots,day):
    keys=members(_year(day))
    try:
        data={key:verified(c,raw_dir,key,snapshots.get(key)) for key in keys}
    except (ValueError,OSError,EOFError,csv.Error,zlib.error):
        return {"status":"ARCHIVE_UNAVAILABLE"}
    result,values=_compare(data,day)
    s,yes,no=_model(values)
    if s.check(yes)!=z3.sat or s.check(no)!=z3.unsat:
        return {"status":"PROOF_UNVERIFIED"}
    return result


def audit(c,run,report,raw_dir,record):
    from collections import Counter
    verified_sources={}
    unavailable=[]
    for key in URLS:
        try:
            if report.get(key,{}).get("status")!="OBSERVED":
                raise ValueError("not fetched in this run")
            verified_sources[key]=verified(c,raw_dir,key,report[key]["raw_sha256"])
        except (ValueError,OSError,EOFError,csv.Error,zlib.error):
            unavailable.append(key)
    years={};checks=[]
    for year in (2025,2026):
        keys=members(year)
        if any(k not in verified_sources for k in keys):
            years[str(year)]={"status":"SOURCE_UNAVAILABLE"}
            continue
        data={k:verified_sources[k] for k in keys}
        days=sorted({day for _,rows in data.values() for day in rows if day.startswith(str(year)+"-")})
        counts=Counter();samples={}
        for day in days:
            item,values=_compare(data,day)
            state=item["status"];counts[state]+=1
            # Each observed result type has at most one representative proof.
            samples.setdefault(state,(item,values))
        for state,(item,values) in sorted(samples.items()):
            refs=[evidence(c,e["document_id"],e["locator"],canonical({"day":item["day"],"status":e["status"]}),
                           e["section_id"]) for e in item["provenance"].values()]
            solver,yes,no=_model(values)
            for kind,want,test in (("reported_state","SAT",yes),("opposite_state","UNSAT",no)):
                solver.push()
                solver.add(test)
                checks.append(record(c,run,"cbc_interbank_close_reference",f"{item['day']}:{state}:{kind}",solver,want,refs,SCOPE))
                solver.pop()
        years[str(year)]={"status":"COMPARED" if days else "NO_DATES","source_roles":list(keys),"counts":dict(counts)}
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "INCOMPLETE",
            "years":years,"missing_sources":unavailable,"checks":checks,"scope":SCOPE}
