"""Official GDP revision cohort, scoped to the real-GDP year-over-year measure."""
from datetime import date,datetime
import gzip
from pathlib import Path
import re
from decimal import Decimal
from urllib.parse import parse_qs,urlsplit
import unicodedata
from zoneinfo import ZoneInfo
import zlib

from bs4 import BeautifulSoup
import z3

from core.db import canonical,digest,document,evidence,section

INDEX="dgbas_gdp_release_index"
JULY,AUG,OCT,NOV=("dgbas_gdp_"+m for m in ("july","august","october","november"))
CODES={JULY:"236530",AUG:"236591",OCT:"236826",NOV:"236908"}
PERIODS={"2026Q2":(JULY,AUG,NOV),"2026Q3":(OCT,NOV)}
URLS={INDEX:"https://www.stat.gov.tw/News.aspx?PageSize=20&n=2677&page=1&sms=10980",
      **{k:f"https://www.stat.gov.tw/News_Content.aspx?n=2677&s={v}" for k,v in CODES.items()}}
MEASURE="real_gdp_unadjusted_year_over_year"
VERSION="dgbas_gdp_vintage_cohort_v1"
MAX=2_000_000
STATUS="VERIFIED_ARCHIVED_VINTAGE"
SCOPE=("Four named archived DGBAS releases and their public index only. Cutoff is the end of a Taiwan "
       "calendar day as printed by the index, not proof of system observation on that day, an exhaustive "
       "series, current value lookup, prediction or transaction input.")
NUM=r"(-?[0-9]{1,3}\.[0-9]{2})"


def _one(items,what):
    if len(items)!=1:
        raise ValueError("missing or conflicting DGBAS "+what)
    return items[0]


def _canon(text):
    return re.sub(r"\s+","",unicodedata.normalize("NFKC",text))


def _bps(text):
    return int(Decimal(text)*100)


def _release_id(href):
    u=urlsplit(href)
    reg=parse_qs(u.query)
    if u.scheme not in ("","https") or u.netloc not in ("","www.stat.gov.tw") or u.path.lstrip("/")!="News_Content.aspx":
        return None
    if reg.get("n")!=["2677"] or len(reg.get("s",()))!=1:
        return None
    return reg["s"][0]


def _parse_index(dom):
    rows=[]
    for key,code in CODES.items():
        match=_one([a for a in dom.select("table tbody tr a[href]") if _release_id(a["href"])==code],"index release link")
        fields=match.find_parent("tr").find_all("td",recursive=False)
        if len(fields)!=4 or [_canon(x.get_text()) for x in fields[2:]]!=["國民所得","綜合統計處"]:
            raise ValueError("DGBAS index category mismatch")
        dt=re.fullmatch(r"([1-9][0-9]{2})-([0-9]{2})-([0-9]{2})",_canon(fields[1].get_text()))
        if not dt:
            raise ValueError("invalid DGBAS publication date")
        y,m,d=map(int,dt.groups())
        rows.append({"locator":"html:index:news:"+code,"release":key,
                     "published_on":date(y+1911,m,d).isoformat(),"title":_canon(match.get_text()),"release_url":URLS[key]})
    if any(rows[i-1]["published_on"]>=rows[i]["published_on"] for i in range(1,len(rows))):
        raise ValueError("DGBAS index order mismatch")
    return rows


def _paragraph(parts,pattern):
    opts=[(i,part,re.fullmatch(pattern,part)) for i,part in parts]
    return _one([x for x in opts if x[2]],"release paragraph")


def parse(key,raw):
    if key not in URLS or len(raw)>MAX:
        raise ValueError("invalid DGBAS archive")
    dom=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    if key==INDEX:
        return _parse_index(dom)
    headline=_canon(_one(dom.select("#CCMS_Content .simple-text.title h3"),"release headline").get_text())
    zone=_one(dom.select("#CCMS_Content .essay .p"),"release body")
    parts=[(i,_canon(x.get_text())) for i,x in enumerate(zone.select("p"),1) if not x.select("p")]
    quarter=2 if key in (JULY,AUG) else 3
    h=re.fullmatch(r"115年第"+str(quarter)+r"季經濟成長率(概估統計)?saar為"+NUM+r"%,yoy為"+NUM+r"%(?:;.*)?",headline)
    if not h or bool(h[1])!=(key in (JULY,OCT)):
        raise ValueError("DGBAS release headline scope mismatch")
    result=[]
    if key in (JULY,OCT):
        i,body,m=_paragraph(parts,r"一、115年第"+str(quarter)+r"季未經季節調整實質GDP與114年同季比較之經濟成長率\(yoy\)概估為"
                            +NUM+r"%,較[0-9]{1,2}月預測數\("+NUM+r"%\)增加"+NUM+r"個百分點。")
        result=[(quarter,"advance",m[1],None,i,body)]
    elif key==AUG:
        i,body,m=_paragraph(parts,r"\(二\)115年第2季實質GDP初步統計yoy為"+NUM+r"%\(7月概估數為"+NUM+
                             r"%\),經季節調整後對上季增率折成年率\(saar\)為"+NUM+r"%。")
        if m[3]!=h[2]:
            raise ValueError("DGBAS headline SAAR integrity mismatch")
        result=[(2,"preliminary",m[1],m[2],i,body)]
    else:
        i,body,m=_paragraph(parts,r"二、115年第1、2季經濟成長率\(yoy\)修正為"+NUM+r"%\(原統計為"+NUM+
                            r"%\)及"+NUM+r"%\("+NUM+r"%\);第3季初步統計經濟成長率為"+NUM+
                            r"%,較10月概估數"+NUM+r"%增加"+NUM+r"個百分點。")
        if _bps(m[5])-_bps(m[6])!=_bps(m[7]):
            raise ValueError("DGBAS stated revision delta mismatch")
        result=[(2,"revised",m[3],m[4],i,body),(3,"preliminary",m[5],m[6],i,body)]
    if next((v[2] for v in result if v[0]==quarter),None)!=h[3]:
        raise ValueError("DGBAS headline YoY integrity mismatch")
    return [{"locator":f"html:release:{CODES[key]}:paragraph:{i}:2026Q{q}","release":key,
             "period":f"2026Q{q}","measurement":MEASURE,"stage":stage,"value_bps":_bps(n),
             "prior_bps":None if prior is None else _bps(prior),"headline":headline,"excerpt":body}
            for q,stage,n,prior,i,body in result]


def _version(key,sha,rows):
    return [VERSION,key,sha,rows]


def _metadata(key):
    return {"source_url":URLS[key],"parser":VERSION}


def store(c,key,raw,sha):
    if digest(raw)!=sha:
        raise ValueError("DGBAS raw digest mismatch")
    rows=parse(key,raw)
    doc,new=document(c,key,"snapshot",_version(key,sha,rows),sha,_metadata(key))
    if new:
        for row in rows:
            section(c,doc,row["locator"],canonical(row))
    return {"status":"OBSERVED","document_id":doc,"raw_sha256":sha,"rows":len(rows)}


def verified(c,root,key,sha):
    if not isinstance(sha,str) or not re.fullmatch(r"[a-f0-9]{64}",sha):
        raise ValueError("DGBAS SHA-256 is required")
    with gzip.open(Path(root)/(sha+".gz"),"rb") as archive:
        raw=archive.read(MAX+1)
    if digest(raw)!=sha:
        raise ValueError("DGBAS raw digest mismatch")
    rows=parse(key,raw)
    stored=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s
        ON s.id=d.source_id AND s.url=? WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=?
        ORDER BY d.fetched_at,d.id LIMIT 1""",(URLS[key],key,sha)).fetchone()
    if not stored:
        raise ValueError("DGBAS SQLite snapshot missing")
    doc,fp,meta,stamp=stored
    t=datetime.fromisoformat(stamp)
    if fp!=digest(_version(key,sha,rows)) or meta!=canonical(_metadata(key)) or t.utcoffset() is None:
        raise ValueError("DGBAS snapshot header mismatch")
    got=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    expected=sorted((digest([doc,r["locator"]]),r["locator"],canonical(r)) for r in rows)
    if got!=expected:
        raise ValueError("DGBAS SQLite paragraphs mismatch")
    return {r["locator"]:{**r,"source_url":URLS[key],"raw_sha256":sha,"document_id":doc,
                           "section_id":digest([doc,r["locator"]]),"fetched_at":t.isoformat()} for r in rows}


def _model(timeline,cutoff):
    selected,published,value=z3.Ints("gdp_vintage_position gdp_published_day gdp_yoy_hundredths_of_percent")
    d=lambda r:date.fromisoformat(r["published_on"]).toordinal()
    s=z3.Solver()
    s.set(timeout=5000)
    s.add(published<=cutoff.toordinal(),
          z3.Or(*[z3.And(selected==i,published==d(row),value==row["value_bps"]) for i,row in enumerate(timeline)]),
          *[published>=d(r) for r in timeline])
    last=timeline[-1]
    bad=z3.Or(selected!=len(timeline)-1,value!=last["value_bps"],published!=d(last))
    return s,bad


def lookup(c,raw_dir,snapshots,period,as_of):
    if period not in PERIODS:
        raise ValueError("supported periods: 2026Q2 or 2026Q3")
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):
        raise ValueError("as-of needs a YYYY-MM-DD Taiwan calendar day")
    cutoff=date.fromisoformat(as_of)
    quarter_end=date(2026,6,30) if period=="2026Q2" else date(2026,9,30)
    try:
        catalogue=verified(c,raw_dir,INDEX,snapshots.get(INDEX))
        index={r["release"]:r for r in catalogue.values()}
        capture=datetime.fromisoformat(next(iter(index.values()))["fetched_at"]).astimezone(ZoneInfo("Asia/Taipei")).date()
        if cutoff>capture:
            return {"status":"CUTOFF_AFTER_CAPTURE"}
        timeline=[]
        for key in PERIODS[period]:
            found=index[key]
            published=date.fromisoformat(found["published_on"])
            if not quarter_end<published<=capture:
                return {"status":"SOURCE_IDENTITY_MISMATCH"}
            if published>cutoff:
                continue
            rows=verified(c,raw_dir,key,snapshots.get(key))
            r=_one([v for v in rows.values() if v["period"]==period],"series identity")
            if (found["title"]!=r["headline"] or published>
                datetime.fromisoformat(r["fetched_at"]).astimezone(ZoneInfo("Asia/Taipei")).date()):
                return {"status":"SOURCE_IDENTITY_MISMATCH"}
            if r["prior_bps"]!=(timeline[-1]["value_bps"] if timeline else None):
                return {"status":"BROKEN_REVISION_CHAIN"}
            timeline.append({**r,"published_on":found["published_on"],"publication_index":found})
    except (OSError,EOFError,ValueError,zlib.error):
        return {"status":"ARCHIVE_UNAVAILABLE"}
    if not timeline:
        return {"status":"NO_PUBLICATION_BY_CUTOFF"}
    latest=timeline[-1]
    solver,wrong=_model(timeline,cutoff)
    if solver.check()!=z3.sat or solver.check(wrong)!=z3.unsat:
        return {"status":"PROOF_UNVERIFIED"}
    return {"status":STATUS,"period":period,"measurement":MEASURE,"value_unit":"hundredths_of_percentage_point",
            "as_of":as_of,"published_on":latest["published_on"],"stage":latest["stage"],"value_bps":latest["value_bps"],
            "revision_bps":None if len(timeline)<2 else latest["value_bps"]-latest["prior_bps"],
            "vintages":timeline,"scope":SCOPE}


def audit(c,run,report,raw_dir,record):
    snapshots={k:report[k]["raw_sha256"] for k in URLS if report.get(k,{}).get("status")=="OBSERVED"}
    if INDEX not in snapshots:
        return {"status":"SOURCE_UNAVAILABLE"}
    try:
        index={v["release"]:v for v in verified(c,raw_dir,INDEX,snapshots[INDEX]).values()}
    except (OSError,EOFError,ValueError,zlib.error):
        return {"status":"ARCHIVE_UNAVAILABLE"}
    values=[];checks=[];failed=[]
    for period,cohort in PERIODS.items():
        for key in cohort:
            cutoff=index[key]["published_on"]
            result=lookup(c,raw_dir,snapshots,period,cutoff)
            if result["status"]!=STATUS:
                failed.append({"period":period,"cutoff":cutoff,"status":result["status"]})
                continue
            values.append({k:result[k] for k in ("period","stage","as_of","value_bps","revision_bps")})
            actual=result["vintages"]
            refs=[evidence(c,r["document_id"],r["locator"],canonical(r),r["section_id"])
                  for entry in actual for r in (entry,entry["publication_index"])]
            solver,wrong=_model(actual,date.fromisoformat(cutoff))
            label=f"{period}:{cutoff}"
            checks.append(record(c,run,"dgbas_gdp_vintage",label+":exact",solver,"SAT",refs,SCOPE))
            solver.add(wrong)
            checks.append(record(c,run,"dgbas_gdp_vintage",label+":other",solver,"UNSAT",refs,SCOPE))
    return {"status":"DIAGNOSTIC_Z3" if checks and not failed and all(k["matched"] for k in checks) else "INCOMPLETE",
            "vintages":values,"source_failures":failed,"checks":checks,"scope":SCOPE}
