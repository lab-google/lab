"""Compare the content of two official 2025 administrative-office calendar files."""
from datetime import date,datetime,timezone,timedelta
import csv
import gzip
import io
from pathlib import Path
import re
import zlib
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section

PLAIN="dgpa_114_plain_link"
DATED="dgpa_114_update_named_link"
PRESS="dgpa_114_correction_announcement"
URLS={PLAIN:"https://www.dgpa.gov.tw/FileConversion?filename=dgpa%2Ffiles%2F202407%2F22f9fcbc-fbb2-4387-8bcf-73b2279666c2.csv&name=114%E5%B9%B4%E4%B8%AD%E8%8F%AF%E6%B0%91%E5%9C%8B%E6%94%BF%E5%BA%9C%E8%A1%8C%E6%94%BF%E6%A9%9F%E9%97%9C%E8%BE%A6%E5%85%AC%E6%97%A5%E6%9B%86%E8%A1%A8.csv&nfix=",
      DATED:"https://www.dgpa.gov.tw/FileConversion?filename=dgpa%2Ffiles%2F202510%2Fb84cb88a-803c-4621-a843-d637b2775615.csv&name=114%E5%B9%B4%E4%B8%AD%E8%8F%AF%E6%B0%91%E5%9C%8B%E6%94%BF%E5%BA%9C%E8%A1%8C%E6%94%BF%E6%A9%9F%E9%97%9C%E8%BE%A6%E5%85%AC%E6%97%A5%E6%9B%86%E8%A1%A8%281141020%E6%9B%B4%E6%96%B0%29.csv&nfix=",
      PRESS:"https://www.dgpa.gov.tw/information?pid=12574&uid=83"}
VERSION="dgpa_114_calendar_compare_v1"
STATUS="VERIFIED_ARCHIVED_CALENDARS"
HEADER=["西元日期","星期","是否放假","備註"]
LIMIT=1_000_000
YEAR=2025
SCOPE=("Two specified administrative-office files, checked against five dates expressly listed in the DGPA press release. "
       "File names do not establish chronology, and no inference is made for banks, schools, private employment, statutory "
       "deadlines or real-time closures. Annexes and other years are not audited.")


def one(xs):
    if len(xs)!=1:raise ValueError("ambiguous calendar field")
    return xs[0]


def press(raw):
    dom=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    h=one(dom.select("h2.main-title")).get_text(" ",strip=True)
    if "行政院修正114年（西元2025年）政府行政機關辦公日曆表" not in h:
        raise ValueError("wrong calendar press release")
    p=one(dom.select(".word_p1"))
    header=one([t for t in dom.select(".title") if "公告時間：" in t.get_text()])
    published=one(re.findall(r"公告時間：\s*114\.([0-9]{2})\.([0-9]{2})",header.get_text(" ",strip=True)))
    release=date(YEAR,int(published[0]),int(published[1])).isoformat()
    text=re.sub(r"\s+","",p.get_text(" ",strip=True))
    names=("孔子誕辰紀念日/教師節","臺灣光復暨金門古寧頭大捷紀念日","行憲紀念日")
    items=one(list(re.finditer(r"114年下半年新增"+names[0]+r"（(\d{1,2})月(\d{1,2})日）、"+
         names[1]+r"（(\d{1,2})月(\d{1,2})日）及"+names[2]+r"（(\d{1,2})月(\d{1,2})日）等3個國定假日",text)))
    days={}
    for i,x in enumerate(names):
        m,d=items.groups()[2*i:2*i+2];day=date(YEAR,int(m),int(d)).isoformat()
        if day<=release or day in days:raise ValueError("unexpected announcement timeline")
        days[day]={"expected_note":x.split("/")[0],"official_excerpt":items[0]}
    for name,detail in zip(names,("星期日，於次一日","星期六，於前一日")):
        extra=one(list(re.finditer(name+"適逢"+detail+r"(\d{1,2})月(\d{1,2})日（星期[一五]）補假",text)))
        day=date(YEAR,int(extra[1]),int(extra[2])).isoformat()
        if day<=release or day in days:raise ValueError("unexpected substitute date")
        days[day]={"expected_note":"補假","official_excerpt":extra[0]}
    return {"announcement_date":release,"named_dates":dict(sorted(days.items()))}


def parse(key,raw):
    if len(raw)>LIMIT:raise ValueError("source archive above limit")
    if key==PRESS:return press(raw)
    # These two independently captured endpoints used these exact encodings; don't silently replace invalid bytes.
    text=raw.decode({PLAIN:"utf-8-sig",DATED:"cp950"}[key])
    reader=csv.reader(io.StringIO(text,newline=""),strict=True)
    if next(reader,None)!=HEADER:raise ValueError("unexpected calendar header")
    start=date(YEAR,1,1);stop=date(YEAR+1,1,1)
    dates={}
    for index,row in enumerate(reader,1):
        d=start+timedelta(days=index-1)
        if d>=stop or len(row)!=4 or row[0]!=d.strftime("%Y%m%d") or row[1]!="一二三四五六日"[d.weekday()] or row[2] not in ("0","2"):
            raise ValueError("invalid row, missing date or unresolved status code")
        dates[d.isoformat()]={"csv_record":index+1,"weekday":row[1],"source_holiday_code":int(row[2]),"note":row[3]}
    if len(dates)!=(stop-start).days:raise ValueError("incomplete calendar")
    return dates


def sections(key,data):
    if key!=PRESS:return data
    return {d:{**row,"announcement_date":data["announcement_date"]} for d,row in data["named_dates"].items()}


def store(c,key,raw,h):
    if digest(raw)!=h:raise ValueError("bad calendar digest")
    data=parse(key,raw);doc,new=document(c,key,VERSION,[VERSION,key,h,data],h,{"source_url":URLS[key]})
    rs=sections(key,data)
    if new:
        for d,row in rs.items():section(c,doc,d,canonical(row))
    return {"status":"OBSERVED","raw_sha256":h,"rows":len(rs)}


def verify(c,root,key,h,t):
    with gzip.open(Path(root)/(h+".gz"),"rb") as arc:raw=arc.read(LIMIT+1)
    if digest(raw)!=h:raise ValueError("invalid archive bytes")
    data=parse(key,raw)
    rows=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON d.source_id=s.id
        WHERE d.source_id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",(key,URLS[key],VERSION,h)).fetchall()
    if not rows:raise ValueError("archive not stored")
    eligible=[(_instant(x),i,v,m) for x,i,v,m in rows if _instant(x)<=t]
    if not eligible:raise LookupError("not known")
    obs,doc,v,meta=min(eligible)
    if key==PRESS and obs.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()<data["announcement_date"]:
        raise ValueError("announcement date later than archive observation")
    if v!=digest([VERSION,key,h,data]) or meta!=canonical({"source_url":URLS[key]}):raise ValueError("version mismatch")
    rs=sections(key,data)
    present=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if present!=sorted((digest([doc,d]),d,canonical(r)) for d,r in rs.items()):
        raise ValueError("SQLite rows do not match archive")
    return {"data":data,"rows":rs,"source_url":URLS[key],"raw_sha256":h,"document_id":doc,"observed_at":obs.isoformat()}


def bundle(c,root,shas,known_at):
    cutoff=_instant(known_at)
    if len(shas)!=3 or any(not isinstance(x,str) or not re.fullmatch(r"[a-f0-9]{64}",x) for x in shas):
        raise ValueError("three exact lowercase SHA-256 values required")
    try:packets={k:verify(c,root,k,h,cutoff) for k,h in zip(URLS,shas,strict=True)}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (OSError,EOFError,ValueError,csv.Error,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    return {"status":STATUS,"cutoff":cutoff.isoformat(),"packets":packets}


def classify(row,claim):
    return row["source_holiday_code"]==2 and row["note"]==claim["expected_note"]


def proof(rows,claim):
    x,y=z3.Ints("plain_url_holiday_code update_named_url_holiday_code")
    a,b=z3.Bools("plain_note_matches_announcement update_named_note_matches_announcement")
    s=z3.Solver();s.set(timeout=5000)
    s.add(x==rows[PLAIN]["source_holiday_code"],y==rows[DATED]["source_holiday_code"],
          a==(rows[PLAIN]["note"]==claim["expected_note"]),b==(rows[DATED]["note"]==claim["expected_note"]))
    actual=[classify(rows[k],claim) for k in (PLAIN,DATED)]
    return s,z3.Or(z3.And(x==2,a)!=actual[0],z3.And(y==2,b)!=actual[1])


def lookup(c,root,shas,day,known_at):
    d=date.fromisoformat(day)
    if d.isoformat()!=day:raise ValueError("require YYYY-MM-DD")
    if d.year!=YEAR:return {"status":"OUTSIDE_ARCHIVED_YEAR"}
    res=bundle(c,root,shas,known_at)
    if res["status"]!=STATUS:return res
    p=res["packets"];rows={k:p[k]["rows"][day] for k in (PLAIN,DATED)}
    claim=p[PRESS]["rows"].get(day);matches={}
    if claim:
        s,contradiction=proof(rows,claim)
        if s.check(contradiction)!=z3.unsat:return {"status":"PROOF_UNVERIFIED"}
        matches={k:classify(r,claim) for k,r in rows.items()}
    differences=[d for d,r in p[PLAIN]["rows"].items() if r!=p[DATED]["rows"][d]]
    def evidence_packet(k,row):
        pk=p[k]
        return {**{n:v for n,v in pk.items() if n not in ("rows","data")},"row":row,
                "section_id":digest([pk["document_id"],day]) if row is not None else None}
    return {"status":STATUS,"day":day,"known_at":res["cutoff"],"source_packets":
            {**{k:evidence_packet(k,r) for k,r in rows.items()},PRESS:evidence_packet(PRESS,claim)},
            "verified_against_named_press_date":matches if claim else None,"calendar_rows_that_differ":differences,"scope":SCOPE}


def iso_day(value):
    d=date.fromisoformat(value)
    if d.isoformat()!=value:raise ValueError("require YYYY-MM-DD")
    return d


def window_model(p,days):
    # Per-file quantities: equal counts are not enough to claim the dates agree.
    solver=z3.Solver();solver.set(timeout=5000)
    counts={};by_date={};claims=[]
    for label,k in (("plain",PLAIN),("update",DATED)):
        codes=[]
        for d in days:
            code=p[k]["rows"][d]["source_holiday_code"]
            variable=z3.Int(label+"_code_"+d.replace("-",""))
            solver.add(variable==code);codes.append(variable)
        by_date[k]=codes
        counts[k]=sum(p[k]["rows"][d]["source_holiday_code"]==0 for d in days)
        claims.append(z3.Sum([z3.If(v==0,1,0) for v in codes])==counts[k])
    changes=[d for d in days if p[PLAIN]["rows"][d]["source_holiday_code"]!=p[DATED]["rows"][d]["source_holiday_code"]]
    for d,x,y in zip(days,by_date[PLAIN],by_date[DATED],strict=True):
        claims.append((x!=y)==(d in changes))
    return solver,z3.And(*claims),counts,changes


def window(c,root,shas,start,through,known_at):
    a,b=iso_day(start),iso_day(through)
    if a>b:raise ValueError("end must not precede start")
    if a.year!=YEAR or b.year!=YEAR:return {"status":"OUTSIDE_ARCHIVED_YEAR"}
    res=bundle(c,root,shas,known_at)
    if res["status"]!=STATUS:return res
    p=res["packets"]
    days=[(a+timedelta(days=i)).isoformat() for i in range((b-a).days+1)]
    solver,facts,counts,changes=window_model(p,days)
    if solver.check(facts)!=z3.sat or solver.check(z3.Not(facts))!=z3.unsat:
        return {"status":"PROOF_UNVERIFIED"}
    snapshots={}
    for k in (PLAIN,DATED):
        packet=p[k];doc=packet["document_id"]
        snapshots[k]={**{field:packet[field] for field in ("source_url","raw_sha256","document_id","observed_at")},
            "listed_office_days":counts[k],"status_column":HEADER[2],
            "rows":[{"date":day,**packet["rows"][day],"section_id":digest([doc,day])} for day in days]}
    return {"status":"ARCHIVED_SCHEDULE_DISAGREEMENT" if changes else "VERIFIED_ARCHIVED_OFFICE_WINDOW",
            "from_inclusive":start,"through_inclusive":through,"known_at":res["cutoff"],"per_snapshot":snapshots,
            "different_office_dates":changes,**({} if changes else {"common_office_days":counts[PLAIN]}),
            "scope":"Counts source code 0 in each archived government-office CSV; compares office status, not note text. "
                    "Not opening hours, a legal deadline, or the calendar of any private organization."}


def named_windows(p):
    # Adjacent named dates belong to one correction window; unrelated periods are never silently included.
    spans=[]
    for d in sorted(date.fromisoformat(d) for d in p[PRESS]["rows"]):
        if spans and d==spans[-1][-1]+timedelta(days=1):spans[-1].append(d)
        else:spans.append([d])
    return [[d.isoformat() for d in span] for span in spans]


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):return {"status":"SOURCE_UNAVAILABLE"}
    res=bundle(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if res["status"]!=STATUS:return res
    p=res["packets"];checks=[]
    for d,claim in p[PRESS]["rows"].items():
        s,stmt=proof({k:p[k]["rows"][d] for k in (PLAIN,DATED)},claim)
        refs=[evidence(c,p[k]["document_id"],d,canonical(p[k]["rows"][d]),digest([p[k]["document_id"],d])) for k in URLS]
        s.add(stmt);checks.append(record(c,run,"dgpa_calendar_press",d,s,"UNSAT",refs,SCOPE))
    window_checks=[]
    for days in named_windows(p):
        solver,facts,_,_=window_model(p,days)
        refs=[evidence(c,p[k]["document_id"],d,canonical(p[k]["rows"][d]),digest([p[k]["document_id"],d]))
              for d in days for k in URLS]
        scope="Inclusive government-office status codes in two specified archived CSVs. No general deadline claim."
        for kind,predicate,expected in (("exact",facts,"SAT"),("alternative",z3.Not(facts),"UNSAT")):
            solver.push();solver.add(predicate)
            window_checks.append(record(c,run,"dgpa_calendar_window",days[0]+"/"+days[-1]+":"+kind,solver,expected,refs,scope))
            solver.pop()
    return {"status":"DIAGNOSTIC_Z3" if all(r["matched"] for r in checks+window_checks) else "PROOF_UNVERIFIED",
            "checks":checks,"window_checks":window_checks}
