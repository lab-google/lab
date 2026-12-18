"""Official invoice draw table and redemption dates; no prediction or guaranteed payout."""
import gzip,json,re,zlib
from datetime import date,datetime,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
import z3
from core.db import canonical,digest,document,section,evidence

KEY="invoice_draw"
URL="https://invoice.etax.nat.gov.tw/index.html"
PRIOR_KEY="invoice_draw_prior"
PRIOR_URL="https://invoice.etax.nat.gov.tw/lastNumber.html"
DRAW_URLS={KEY:URL,PRIOR_KEY:PRIOR_URL}
TIERS=("特別獎","特獎","頭獎","二獎","三獎","四獎","五獎","六獎")
DIGITS=(8,8,8,7,6,5,4,3)
DRAW_ARCHIVE_VERSION=3
RAW_LIMIT=2_000_000
KNOWLEDGE_SCOPE=("The exact draw was retained by this archive by the specified system instant; "
                 "this does not establish when the Ministry first published it.")

def observed_instant(value):
    if not isinstance(value,str) or not re.fullmatch(
          r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",value):
        raise ValueError("known-at and archive observation require an ISO 8601 timestamp with UTC offset")
    try:return datetime.fromisoformat(value.replace("Z","+00:00")).astimezone(timezone.utc)
    except (ValueError,OverflowError) as exc:raise ValueError("invalid archive observation timestamp") from exc

def knowledge_cutoff(known_at,raw_dir):
    if known_at is None:return None
    if raw_dir is None:raise ValueError("known-at replay requires the original retained files (--raw-dir)")
    return observed_instant(known_at)

def evidence_time(cutoff,raw_dir):
    return {"known_at":cutoff.isoformat() if cutoff is not None else None,
            "raw_verified":raw_dir is not None,
            "scope":KNOWLEDGE_SCOPE if cutoff is not None else "Retrospective calendar, not knowledge on the calendar date."}

def exact_raw_matches(raw_dir,h,key,draw):
    if not isinstance(h,str) or not re.fullmatch(r"[0-9a-f]{64}",h):return False
    try:
        with gzip.open(Path(raw_dir)/(h+".gz"),"rb") as f:
            raw=f.read(RAW_LIMIT+1)
        return len(raw)<=RAW_LIMIT and digest(raw)==h and parse(raw,DRAW_URLS[key])==draw
    except (OSError,EOFError,ValueError,zlib.error):return False

def knowledge_model(captured,cutoff):
    def micros(t):
        span=t-datetime(1970,1,1,tzinfo=timezone.utc)
        return (span.days*86400+span.seconds)*1_000_000+span.microseconds
    fetched,known_by=z3.Ints("invoice_archive_observed_us invoice_archive_known_by_us")
    return (fetched==micros(captured),known_by==micros(cutoff)),fetched<=known_by

def compact(text):
    return re.sub(r"\s+","",text)

def roc(y,m,d):
    return date(int(y)+1911,int(m),int(d))

def parse(raw, source_url=URL):
    if source_url not in DRAW_URLS.values():raise ValueError("unknown invoice draw source")
    soup=BeautifulSoup(raw,"html.parser")
    candidates=[]
    for ti,table in enumerate(soup.find_all("table")):
        rows={}
        for ri,tr in enumerate(table.find_all("tr")):
            cells=tr.find_all(["td","th"],recursive=False)
            if not cells:continue
            label=compact(cells[0].get_text())
            if label not in TIERS:continue
            if len(cells)<2:raise ValueError("incomplete invoice draw row")
            if label in rows:raise ValueError("duplicate invoice tier")
            text=cells[1].get_text(" ",strip=True)
            normalized=compact(text)
            # Model only the exact referent, both sides' digit widths, and
            # one complete face value stated by the ordinary prize row.
            digits=DIGITS[TIERS.index(label)]
            if label in TIERS[:3]:
                length=24 if label=="頭獎" else 8
                prefix=rf"(?P<numbers>[0-9]{{{length}}})"
                comparison=f"8位數號碼與{label}號碼相同者"
            else:
                prefix=""
                comparison=f"末{digits}位數號碼與頭獎中獎號碼末{digits}位相同者各得"
            amount=r"(?P<amount>[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})(?P<unit>[萬千百]?)元"
            m=re.fullmatch(prefix+"同期統一發票收執聯"+comparison+"獎金"+amount+r"。?",normalized)
            if m is None:raise ValueError("unsupported or conflicting invoice tier rule")
            value=int(m["amount"].replace(",",""))*{"":1,"萬":10000,"千":1000,"百":100}[m["unit"]]
            numbers=[m["numbers"][i:i+8] for i in range(0,length,8)] if prefix else []
            rows[label]={"tier":label,"amount_twd":value,"suffix_digits":DIGITS[TIERS.index(label)],
                         "numbers":numbers,"text":text,"locator":f"table:{ti}:row:{ri}"}
        if not rows:continue
        if set(rows)!=set(TIERS):raise ValueError("incomplete invoice draw table")
        text=compact(table.get_text(" ",strip=True))
        windows=re.findall(r"領獎期間自(\d{3})年(\d{1,2})月(\d{1,2})日起至(\d{3})年(\d{1,2})月(\d{1,2})日止",text)
        if not windows:raise ValueError("missing invoice redemption dates")
        if text.count("領獎期間自")!=len(windows):
            raise ValueError("incomplete invoice redemption dates")
        dates={(roc(*w[:3]),roc(*w[3:])) for w in windows}
        if len(dates)!=1:raise ValueError("conflicting invoice redemption dates")
        start,end=next(iter(dates))
        if not start<=end:raise ValueError("invalid invoice redemption dates")
        ordered=[rows[x] for x in TIERS]
        if any(a["amount_twd"]<=b["amount_twd"] for a,b in zip(ordered,ordered[1:])):
            raise ValueError("invoice award ordering")
        candidates.append((ordered,start,end,ti))
    if not candidates:raise ValueError("no complete invoice draw table")
    def signature(item):
        rows,start,end,_=item
        return [(r["tier"],r["amount_twd"],r["numbers"],r["suffix_digits"]) for r in rows],start,end
    if any(signature(x)!=signature(candidates[0]) for x in candidates[1:]):
        raise ValueError("conflicting invoice draw tables")
    rows,start,end,ti=candidates[0]
    periods=[]
    for a in soup.select("a.etw-on"):
        if a.get("href")!=source_url.rsplit("/",1)[-1]:
            raise ValueError("invoice draw navigation does not match source")
        m=re.fullmatch(r"(\d{3})年(\d{1,2})-(\d{1,2})月中獎號碼單",compact(a.get_text()))
        if m:
            y,lo,hi=map(int,m.groups())
            if 1<=lo<=11 and hi==lo+1 and hi%2==0:
                # The draw table is associated only if the published redemption
                # start month is two calendar months after the period end.
                month=y*12+hi-1+2
                if month==(start.year-1911)*12+start.month-1:
                    periods.append(f"{y+1911:04d}-{lo:02d}/{hi:02d}")
                    continue
        raise ValueError("invoice draw navigation does not match redemption window")
    if len(set(periods))!=1:raise ValueError("ambiguous invoice draw period")
    return {"period":periods[0],"claim_start":start.isoformat(),"claim_end":end.isoformat(),
            "calendar_locator":f"table:{ti}:redemption","tiers":rows}

def store(c,raw,h,key=KEY):
    if digest(raw)!=h:raise ValueError("invoice archive digest mismatch")
    url=DRAW_URLS[key]
    obj=parse(raw,url)
    doc,new=document(c,key,"draw",archive_payload(h,obj),h,{"source_url":url,"period":obj["period"]})
    if new:
        for row in obj["tiers"]:section(c,doc,row["locator"],canonical(row))
        section(c,doc,obj["calendar_locator"],canonical({k:obj[k] for k in ("period","claim_start","claim_end")}))
    return {"status":"OBSERVED","period":obj["period"],"rows":len(obj["tiers"]),"raw_sha256":h,"document_id":doc}

def archive_payload(raw_sha, obj):
    return [DRAW_ARCHIVE_VERSION, raw_sha, obj]


def draw_header_matches(metadata,key,period):
    try:
        header=json.loads(metadata)
    except (ValueError,TypeError):
        return False
    return (isinstance(header,dict) and key in DRAW_URLS
            and header.get("source_url")==DRAW_URLS[key] and header.get("period")==period)


def load_draw(c, doc, raw_hash, archive_hash, period):
    tiers, calendar, sections = {}, None, []
    try:
        for sec, loc, body in c.execute(
            "SELECT id,locator,text FROM document_sections WHERE document_id=?", (doc,)
        ):
            if sec!=digest([doc,loc]):return None
            obj=json.loads(body)
            if not isinstance(obj,dict) or canonical(obj)!=body:
                return None
            if re.fullmatch(r"table:[0-9]+:redemption",loc):
                if calendar is not None or set(obj)!={"period","claim_start","claim_end"}:
                    return None
                calendar=(loc,obj)
            else:
                tier=obj.get("tier")
                if tier not in TIERS or tier in tiers or obj.get("locator")!=loc:
                    return None
                if not re.fullmatch(r"table:[0-9]+:row:[0-9]+",loc):
                    return None
                tiers[tier]=obj
            sections.append((sec,loc,body))
        if calendar is None or set(tiers)!=set(TIERS):
            return None
        loc, cal=calendar
        if cal["period"]!=period:
            return None
        archived={**cal,"calendar_locator":loc,"tiers":[tiers[t] for t in TIERS]}
        if digest(archive_payload(raw_hash,archived))!=archive_hash:
            return None
        return archived,sections
    except (TypeError,ValueError):
        return None


def draw_model(rows):
    n=z3.Int("invoice_number")
    first=rows[2]["numbers"]
    conditions=[]
    for i,r in enumerate(rows):
        digits=r["suffix_digits"]
        nums=r["numbers"] if i<3 else first
        conditions.append(z3.Or(*[n%(10**digits)==int(x[-digits:]) for x in nums]))
    expr=z3.IntVal(0)
    for r,match in reversed(list(zip(rows,conditions))):
        expr=z3.If(match,r["amount_twd"],expr)
    return n,conditions,expr

def evaluate(c,run,report,record,as_of=None,key=KEY,*,known_at=None,raw_dir=None):
    cutoff=knowledge_cutoff(known_at,raw_dir)
    receipt=report.get(key,{})
    if receipt.get("status")!="OBSERVED":return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    row=c.execute("""SELECT id,sha256,metadata,fetched_at FROM documents WHERE id=? AND source_id=? AND
        external_id='draw' AND raw_sha256=?""",
        (receipt.get("document_id"),key,receipt.get("raw_sha256"))).fetchone()
    if not row:return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    doc,archive_hash,metadata,fetched_at=row
    if not draw_header_matches(metadata,key,receipt.get("period")):
        return {"status":"SOURCE_INCOMPLETE","checks":[]}
    loaded=load_draw(c,doc,receipt.get("raw_sha256"),archive_hash,receipt.get("period"))
    if loaded is None:return {"status":"SOURCE_INCOMPLETE","checks":[]}
    archived,sections=loaded
    if cutoff is not None:
        try:captured=observed_instant(fetched_at)
        except ValueError:return {"status":"SOURCE_UNAVAILABLE","checks":[]}
        if captured>cutoff:return {"status":"DRAW_NOT_OBSERVED_BY_CUTOFF","checks":[]}
    if raw_dir is not None and not exact_raw_matches(raw_dir,receipt.get("raw_sha256"),key,archived):
        return {"status":"RAW_ARCHIVE_UNAVAILABLE","checks":[]}
    calendar={k:archived[k] for k in ("period","claim_start","claim_end")}
    rows=archived["tiers"]
    refs=[evidence(c,doc,loc,raw,sec) for sec,loc,raw in sections]
    start,end=(date.fromisoformat(calendar[k]) for k in ("claim_start","claim_end"))
    cut=date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo("Asia/Taipei")).date()
    n,conditions,expr=draw_model(rows)
    award=z3.Int("published_face_value")
    day=z3.Int("claim_day")
    within=z3.Bool("within_published_window")
    base=[n>=0,n<10**8,award==expr,within==z3.And(day>=start.toordinal(),day<=end.toordinal())]
    scope="Published ordinary invoice face value, highest matching tier only; no eligibility, withholding, cloud prize or actual payment determination"
    checks=[]
    for name,clause,want in [
        ("no_award_without_match",z3.And(z3.Not(z3.Or(*conditions)),award>0),"UNSAT"),
        ("no_award_above_published_maximum",award>rows[0]["amount_twd"],"UNSAT"),
        ("no_lower_award_when_top_tier_matches",z3.And(conditions[0],award!=rows[0]["amount_twd"]),"UNSAT"),
        ("start_in_window",z3.And(day==start.toordinal(),z3.Not(within)),"UNSAT"),
        ("end_in_window",z3.And(day==end.toordinal(),z3.Not(within)),"UNSAT"),
        ("after_window",z3.And(day>end.toordinal(),within),"UNSAT")]:
        s=z3.Solver();s.set(timeout=10000);s.add(*base,clause)
        checks.append(record(c,run,key,name,s,want,refs,scope))
    if cutoff is not None:
        facts,eligible=knowledge_model(captured,cutoff)
        for name,clause,want in (("archive_observed_by_cutoff",eligible,"SAT"),
                                  ("archive_after_cutoff",z3.Not(eligible),"UNSAT")):
            s=z3.Solver();s.set(timeout=5000);s.add(*facts,clause)
            checks.append(record(c,run,key,name,s,want,refs,KNOWLEDGE_SCOPE))
    return {"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in checks) else "FAILED",
        **calendar,"as_of":cut.isoformat(),"within_published_dates":start<=cut<=end,
        "tier_amounts_twd":{r["tier"]:r["amount_twd"] for r in rows},"checks":checks,"scope":scope}


def exact_archived_draw(c,snapshot,period,*,cutoff=None,raw_dir=None):
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("explicit draw SHA-256 required")
    docs=c.execute("""SELECT id,sha256,source_id,metadata,fetched_at FROM documents
        WHERE source_id IN (?,?) AND external_id='draw' AND raw_sha256=?
        ORDER BY fetched_at DESC,id""",(KEY,PRIOR_KEY,snapshot)).fetchall()
    matches=[];later=False;invalid=False
    for doc,h,key,meta,fetched_at in docs:
        if not draw_header_matches(meta,key,period):continue
        try:captured=observed_instant(fetched_at)
        except ValueError:return None,"DRAW_UNAVAILABLE"
        if cutoff is not None and captured>cutoff:
            later=True
            continue
        loaded=load_draw(c,doc,snapshot,h,period)
        if loaded is None:
            invalid=True
            continue
        matches.append((captured,doc,h,key,loaded[0],fetched_at))
    if not matches:return None,"DRAW_NOT_OBSERVED_BY_CUTOFF" if later and not invalid else "DRAW_UNAVAILABLE"
    if len({r[2] for r in matches})!=1:return None,"DRAW_UNAVAILABLE"
    captured,doc,_,key,draw,fetched_at=min(matches,key=lambda r:(r[0],r[1]))
    if raw_dir is not None and not exact_raw_matches(raw_dir,snapshot,key,draw):
        return None,"RAW_ARCHIVE_UNAVAILABLE"
    return (doc,key,draw,fetched_at,captured),None


def archived_window(c, snapshot, period, as_of,*,known_at=None,raw_dir=None):
    """Read the published calendar without accepting/transmitting an invoice number."""
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("explicit draw SHA-256 required")
    if not isinstance(period,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}/[0-9]{2}",period):
        raise ValueError("explicit draw period required (YYYY-MM/MM)")
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):
        raise ValueError("as-of must be YYYY-MM-DD")
    cut=date.fromisoformat(as_of)
    cutoff=knowledge_cutoff(known_at,raw_dir)
    found,error=exact_archived_draw(c,snapshot,period,cutoff=cutoff,raw_dir=raw_dir)
    if error:return {"status":error,"period":period}
    doc,key,draw,fetched_at,captured=found
    start,end=(date.fromisoformat(draw[k]) for k in ("claim_start","claim_end"))
    days_remaining=(end-cut).days
    classification="BEFORE_WINDOW" if cut<start else "AFTER_WINDOW" if cut>end else "WITHIN_WINDOW"
    a,b,t,remain=z3.Ints("published_claim_start published_claim_end query_day remaining_calendar_days")
    state=z3.Int("window_state")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(a==start.toordinal(),b==end.toordinal(),a<=b,t==cut.toordinal(),remain==b-t,
               state==z3.If(t<a,0,z3.If(t>b,2,1)))
    if cutoff is not None:
        facts,eligible=knowledge_model(captured,cutoff)
        solver.add(*facts,eligible)
    claim=z3.And(remain==days_remaining,state=={"BEFORE_WINDOW":0,"WITHIN_WINDOW":1,"AFTER_WINDOW":2}[classification])
    if solver.check(claim)!=z3.sat or solver.check(z3.Not(claim))!=z3.unsat:
        return {"status":"UNVERIFIED_WINDOW","period":period}
    return {"status":classification,"period":period,"as_of":as_of,"claim_start":str(start),"claim_end":str(end),
            "signed_calendar_days_to_end":days_remaining,"provenance":{"url":DRAW_URLS[key],"document_id":doc,"fetched_at":fetched_at,
            "raw_sha256":snapshot,"calendar_locator":draw["calendar_locator"]},
            "evidence_time":evidence_time(cutoff,raw_dir),
            "scope":"Archived published calendar in Taiwan; no invoice number, eligibility, cutoff hour or payment determination"}


def check_number(c,period,number,as_of=None,*,snapshot=None,known_at=None,raw_dir=None):
    """Read a single published draw; never retain/echo the input or assert eligibility."""
    if not isinstance(period,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}/[0-9]{2}",period):
        raise ValueError("explicit draw period required (YYYY-MM/MM)")
    if not isinstance(number,str) or not re.fullmatch(r"[0-9]{8}",number):
        raise ValueError("invoice number must contain exactly eight ASCII digits")
    if as_of is not None and (not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of)):
        raise ValueError("as-of must be YYYY-MM-DD")
    cut=date.fromisoformat(as_of) if as_of is not None else datetime.now(ZoneInfo("Asia/Taipei")).date()
    cutoff=knowledge_cutoff(known_at,raw_dir)
    if snapshot is None and raw_dir is not None:raise ValueError("raw verification requires an explicit draw SHA-256 (--snapshot)")
    if snapshot is not None:
        found,error=exact_archived_draw(c,snapshot,period,cutoff=cutoff,raw_dir=raw_dir)
        if error:return {"status":error,"period":period}
        doc_id,key,archived,fetched_at,captured=found
        raw_hash=snapshot
    else:
        doc=c.execute("""SELECT d.id,d.raw_sha256,d.fetched_at,d.sha256,d.source_id,d.metadata
            FROM documents d JOIN sources s ON s.id=d.source_id
            WHERE d.source_id IN (?,?) AND d.external_id='draw' AND s.status='FETCHED'
              AND d.system_to IS NULL""",(KEY,PRIOR_KEY)).fetchall()
        doc=[row for row in doc if draw_header_matches(row[5],row[4],period)]
        if len(doc)!=1:
            return {"status":"DRAW_UNAVAILABLE","period":period}
        doc_id,raw_hash,fetched_at,archive_hash,key,_=doc[0]
        loaded=load_draw(c,doc_id,raw_hash,archive_hash,period)
        if loaded is None:
            return {"status":"DRAW_UNAVAILABLE","period":period}
        archived,_=loaded
    loc,ordered=archived["calendar_locator"],archived["tiers"]
    cal={k:archived[k] for k in ("period","claim_start","claim_end")}
    start,end=(date.fromisoformat(cal[k]) for k in ("claim_start","claim_end"))
    n,conditions,face=draw_model(ordered)
    s=z3.Solver();s.set(timeout=1500);s.add(n==int(number))
    if cutoff is not None:
        facts,eligible=knowledge_model(captured,cutoff)
        s.add(*facts,eligible)
    if s.check()!=z3.sat:
        return {"status":"UNDETERMINED","period":period}
    m=s.model()
    matches=next((i for i,rule in enumerate(conditions) if z3.is_true(m.eval(rule))),None)
    return {"status":"MATCH" if matches is not None else "NO_MATCH","period":period,
            "tier":TIERS[matches] if matches is not None else None,
            "face_value_twd":m.eval(face).as_long(),
            "published_window":{**cal,"as_of":cut.isoformat(),"within":start<=cut<=end},
            "evidence_time":evidence_time(cutoff,raw_dir),
            "provenance":{"url":DRAW_URLS[key],"document_id":doc_id,"raw_sha256":raw_hash,
                          "fetched_at":fetched_at,"calendar_locator":loc,
                          "tier_locator":ordered[matches]["locator"] if matches is not None else None,
                          "number_locator":ordered[min(matches,2)]["locator"] if matches is not None else None},
            "scope":"ordinary published numbers and face value only; no claim, eligibility, cloud prize, withholding or payment determination"}
