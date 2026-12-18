"""Archive MOE enrolment counts without treating a changed cohort as comparable."""
import csv
from datetime import date,datetime,timezone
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

HISTORY,ROLLING,CATALOG="moe_6231_103_112_students","moe_6231_rolling_students","moe_6231_catalog_scope"
URLS={HISTORY:"https://stats.moe.gov.tw/files/opendata/103-112_student.csv",
      ROLLING:"https://stats.moe.gov.tw/files/opendata/student.csv",
      CATALOG:"https://data.gov.tw/dataset/6231"}
VERSION="moe_6231_enrolment_scope_v1"
STATUS="VERIFIED_ARCHIVED_ENROLMENT"
LIMIT=3_000_000
ID=("學年度","學校代碼","學校名稱","日間∕進修別","等級別")
TOTAL=("總計","男生計","女生計")
PREP=("華語先修生男","華語先修生女")
GRADES=tuple(f"{g}{s}" for g in ("一年級","二年級","三年級","四年級","五年級","六年級","七年級","延修生") for s in "男女")
TAIL=("縣市名稱","體系別")
TITLE="大專院校校別學生數"
CHANGE="國際專修部之學位先修生於112學年前不計列，113學年後計入本表"
SCOPE=("Published enrolled-student statistics for an exact school year. No admissions, identifiable records, "
       "historical-law determination, causal trend, or proof that two publications contain the same people. "
       "School-year reference dates are distinct from LAB's archive observation timestamps.")


def one(xs):
    if len(xs)!=1:raise ValueError("missing or ambiguous MOE source field")
    return xs[0]


def n(s):
    if not isinstance(s,str) or not re.fullmatch(r"0|[0-9]{1,9}",s):
        raise ValueError("not an official nonnegative integer cell")
    return int(s)


def catalog(raw):
    soup=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    box=one([x for x in soup.select(".spotlight-box") if any(
        h.get_text(" ",strip=True)==TITLE for h in x.select("h1,h2,h3"))])
    text=one(box.select(".subtitle")).get_text(" ",strip=True)
    day=one(list(re.finditer(r"本資料集以每年(\d{1,2})月(\d{1,2})日為資料標準日",text)))
    if text.count(CHANGE)!=1:raise ValueError("changed catalogue cohort wording")
    reference=date(2000,int(day[1]),int(day[2]))
    return {"reference_month":reference.month,"reference_day":reference.day,"cohort_change_excerpt":CHANGE,
            "reference_date_excerpt":day[0],"old_coverage_ends":112,"expanded_coverage_starts":113}


def parse(k,raw):
    if len(raw)>LIMIT:raise ValueError("oversized enrolment archive")
    if k==CATALOG:return catalog(raw)
    if k not in (HISTORY,ROLLING):raise ValueError("not MOE enrolment source")
    has_prep=k==ROLLING; numeric=(*(PREP if has_prep else ()),*GRADES)
    reader=csv.DictReader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
    if tuple(reader.fieldnames or ())!=(*ID,*TOTAL,*numeric,*TAIL):raise ValueError("edition-specific header mismatch")
    years={};prev=0;seen=set()
    for i,row in enumerate(reader,2):
        if None in row or any(x is None for x in row.values()):raise ValueError("misaligned student row")
        y=n(row["學年度"]);src_school=n(row["學校代碼"])
        if y<prev or not (103<=y<=112 if k==HISTORY else 113<=y<=199):
            raise ValueError("misordered or out-of-scope academic year")
        prev=y
        ident=(y,src_school,row["日間∕進修別"],row["等級別"])
        if not all(ident) or ident in seen:raise ValueError("missing or duplicate academic record identity")
        seen.add(ident)
        total,male,female=(n(row[x]) for x in TOTAL)
        values=[n(row[x]) for x in numeric]
        m,f=sum(values[::2]),sum(values[1::2])
        if male+female!=total or (m,f)!=(male,female):raise ValueError("declared totals differ from sex/grade columns")
        a=years.setdefault(str(y),{"academic_year":y,"first_data_record":i,"last_data_record":i,"rows":0,
            "reported_enrolment":0,"reported_male":0,"reported_female":0,"grade_based_male":0,"grade_based_female":0,
            "prep_male":0 if has_prep else None,"prep_female":0 if has_prep else None,
            "coverage":"INCLUDES_EXPLICIT_PREPARATORY_COLUMNS" if has_prep else "PREPARATORY_COLUMNS_NOT_REPORTED"})
        a["last_data_record"]=i;a["rows"]+=1
        for name,x in zip(("reported_enrolment","reported_male","reported_female","grade_based_male","grade_based_female"),
                          (total,male,female,m,f),strict=True):a[name]+=x
        if has_prep:a["prep_male"]+=values[0];a["prep_female"]+=values[1]
    if not years:raise ValueError("missing enrolment observations")
    return {"headers":list(reader.fieldnames),"years":years}


def sections(k,data):
    if k==CATALOG:return {"coverage":data}
    return {"schema":{"headers":data["headers"]},**{"academic-year:"+k:v for k,v in data["years"].items()}}


def store(c,k,raw,h):
    if digest(raw)!=h:raise ValueError("enrolment hash mismatch")
    data=parse(k,raw);doc,new=document(c,k,VERSION,[VERSION,k,h,data],h,{"source_url":URLS[k]})
    if new:
        for loc,item in sections(k,data).items():section(c,doc,loc,canonical(item))
    return {"status":"OBSERVED","raw_sha256":h,"years":len(data["years"]) if k!=CATALOG else None,
            "csv_rows":sum(v["rows"] for v in data["years"].values()) if k!=CATALOG else None}


def verify(c,raw_dir,k,h,cutoff):
    with gzip.open(Path(raw_dir)/(h+".gz"),"rb") as f:raw=f.read(LIMIT+1)
    if digest(raw)!=h:raise ValueError("enrolment version mismatch")
    data=parse(k,raw)
    docs=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
                    WHERE d.source_id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",(k,URLS[k],VERSION,h)).fetchall()
    if not docs:raise ValueError("missing MOE archive")
    correct=[(t,doc,v,m) for stamp,doc,v,m in docs if (t:=_instant(stamp))<=cutoff]
    if not correct:raise LookupError("not known at cutoff")
    obs,doc,v,meta=min(correct)
    if v!=digest([VERSION,k,h,data]) or meta!=canonical({"source_url":URLS[k]}):raise ValueError("metadata mismatch")
    actual=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if actual!=sorted((digest([doc,key]),key,canonical(item)) for key,item in sections(k,data).items()):
        raise ValueError("SQLite education projection mismatch")
    return {"document_id":doc,"source_url":URLS[k],"raw_sha256":h,"observed_at":obs.isoformat(),"data":data}


def bundle(c,root,shas,known_at):
    cutoff=_instant(known_at)
    if len(shas)!=3 or any(not isinstance(x,str) or not re.fullmatch(r"[0-9a-f]{64}",x) for x in shas):
        raise ValueError("three exact lowercase SHA-256 hashes required")
    try:pack={k:verify(c,root,k,h,cutoff) for k,h in zip(URLS,shas,strict=True)}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (OSError,ValueError,EOFError,csv.Error,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    for k in (HISTORY,ROLLING):
        observed=_instant(pack[k]["observed_at"]).astimezone(ZoneInfo("Asia/Taipei")).date()
        for year in pack[k]["data"]["years"].values():
            if reference(year["academic_year"],pack[CATALOG]["data"])>observed:
                return {"status":"FUTURE_REFERENCE_IN_ARCHIVE"}
    return {"status":STATUS,"known_at":cutoff.isoformat(),"packets":pack}


def reference(y,scope):
    return date(y+1911,scope["reference_month"],scope["reference_day"])


def proof(data):
    t,m,f,gm,gf=z3.Ints("moe_reported_total moe_reported_male moe_reported_female moe_grade_male moe_grade_female")
    solver=z3.Solver();solver.set(timeout=5000)
    for var,key in zip((t,m,f,gm,gf),("reported_enrolment","reported_male","reported_female","grade_based_male","grade_based_female"),strict=True):
        solver.add(var==data[key])
    cases=[("total_vs_components","UNSAT",z3.Or(t!=m+f,m!=gm,f!=gf))]
    if data["prep_male"] is not None:
        a,b=z3.Ints("moe_prep_moe_male moe_prep_moe_female");solver.add(a==data["prep_male"],b==data["prep_female"])
        cases.append(("prep_counts_within_component_totals","UNSAT",z3.Or(a<0,a>m,b<0,b>f,a+b>t)))
    return solver,cases


def select_year(pack,y):
    key=HISTORY if y<=112 else ROLLING
    source=pack[key]
    loc="academic-year:"+str(y)
    year=source["data"]["years"].get(str(y))
    if year is None:return None
    solver,checks=proof(year)
    if any(str(solver.check(stmt)).upper()!=want for _,want,stmt in checks):
        raise ValueError("compiled enrolment identity cannot be proved")
    return {**{a:b for a,b in source.items() if a!="data"},"statistics":year,
            "reference_date":reference(y,pack[CATALOG]["data"]).isoformat(),
            "section_id":digest([source["document_id"],loc])}


def lookup(c,root,shas,first,last,known_at):
    if not all(type(y) is int and 103<=y<=199 for y in (first,last)) or first>=last:
        raise ValueError("two ascending exact ROC academic years required")
    b=bundle(c,root,shas,known_at)
    if b["status"]!=STATUS:return b
    pack=b["packets"]
    try:years=[select_year(pack,y) for y in (first,last)]
    except ValueError:return {"status":"PROOF_UNVERIFIED"}
    if any(x is None for x in years):return {"status":"ACADEMIC_YEAR_NOT_ARCHIVED"}
    same=years[0]["statistics"]["coverage"]==years[1]["statistics"]["coverage"]
    cat=pack[CATALOG]
    return {"status":STATUS,"evidence_known_at":b["known_at"],"years":years,
            "comparability":"SAME_REPORTED_COVERAGE" if same else "COHORT_DEFINITION_CHANGED",
            "same_scope_numeric_difference":years[1]["statistics"]["reported_enrolment"]-
                years[0]["statistics"]["reported_enrolment"] if same else None,
            "reference":{**cat,"section_id":digest([cat["document_id"],"coverage"])},"scope":SCOPE}


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):return {"status":"SOURCE_UNAVAILABLE"}
    b=bundle(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if b["status"]!=STATUS:return b
    pack=b["packets"];checked=[]
    for k in (HISTORY,ROLLING):
        doc=pack[k]["document_id"];cat=pack[CATALOG]
        for y,row in pack[k]["data"]["years"].items():
            key="academic-year:"+y
            refs=[evidence(c,doc,key,canonical(row),digest([doc,key])),
                  evidence(c,cat["document_id"],"coverage",canonical(cat["data"]),digest([cat["document_id"],"coverage"]))]
            s,tests=proof(row)
            for case,want,stmt in tests:
                s.push();s.add(stmt);checked.append(record(c,run,VERSION,y+":"+case,s,want,refs,SCOPE));s.pop()
    return {"status":"DIAGNOSTIC_Z3" if all(r["matched"] for r in checked) else "PROOF_UNVERIFIED","checks":checked}
