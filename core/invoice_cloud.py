"""Cross-check the Ministry of Finance cloud million-prize PDFs, not claims."""
import io,json,re
from datetime import date,datetime
from zoneinfo import ZoneInfo
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from pypdf import PdfReader
import z3
from core.db import canonical,digest,document,evidence,section
from core.invoice_draw import roc

KEY="invoice_cloud_million"
URL="https://invoice.etax.nat.gov.tw/cloudNowNumber.html"
LABELS={"sorted":"百萬元獎中獎清單PDF檔(已排序)","draw":"百萬元獎中獎清單PDF檔(依開獎順序)"}
TOKEN=r"[A-Z]{2}[0-9]{8}"

def listing(raw):
    page=BeautifulSoup(raw,"html.parser")
    text=re.sub(r"\s+","",page.get_text())
    calendar=re.findall(r"(\d{3})年(\d{2})-(\d{2})期雲端發票專屬獎[，,]領獎期間自(\d{3})年(\d{1,2})月(\d{1,2})日起至(\d{3})年(\d{1,2})月(\d{1,2})日止",text)
    if len(set(calendar))!=1:raise ValueError("ambiguous cloud redemption calendar")
    y,lo,hi,*span=calendar[0]
    if int(lo) not in range(1,12,2) or int(hi)!=int(lo)+1:raise ValueError("invalid cloud period")
    begin,end=roc(*span[:3]),roc(*span[3:])
    if begin>end:raise ValueError("invalid cloud date range")
    year=int(y)+1911
    period=f"{year:04d}-{lo}/{hi}"; code=f"{year:04d}{lo}{hi}"
    urls={}
    for key,label in LABELS.items():
        paths={a.get("href") for a in page.find_all("a") if re.sub(r"\s+","",a.get_text())==label}
        prefix="sorted_" if key=="sorted" else ""
        if len(paths)!=1:raise ValueError("ambiguous cloud PDF")
        path=paths.pop()
        if not isinstance(path,str) or not re.fullmatch(r"pdf/"+code+r"_[0-9]{14}_"+prefix+r"AI_C\.pdf",path):
            raise ValueError("unexpected official cloud PDF link")
        urls[key]=urljoin(URL,path)
    return {"period":period,"period_code":code,"claim_start":begin.isoformat(),"claim_end":end.isoformat(),"pdf_urls":urls}

def extract(raw,period_code):
    if not raw.startswith(b"%PDF-") or len(raw)>2_000_000:raise ValueError("invalid cloud PDF")
    pdf=PdfReader(io.BytesIO(raw))
    if pdf.is_encrypted or len(pdf.pages)!=1:raise ValueError("unsupported cloud PDF")
    lines=[x.strip() for x in (pdf.pages[0].extract_text() or "").splitlines() if x.strip()]
    if len(lines)<3 or lines[0]!=period_code+"期雲端發票百萬元獎中獎號碼":raise ValueError("wrong cloud period or tier")
    bound=re.fullmatch(r"第1\s*[~～]\s*([1-9][0-9]?)筆",lines[1])
    entries=" ".join(lines[2:]).split()
    if not bound or len(entries)!=int(bound.group(1)) or len(set(entries))!=len(entries) or not all(re.fullmatch(TOKEN,e) for e in entries):
        raise ValueError("cloud PDF list incomplete or malformed")
    return entries

def store(c,raw,h,fetch):
    if digest(raw)!=h:raise ValueError("cloud listing archive digest mismatch")
    meta=listing(raw)
    order={};hashes={}
    for k,url in meta["pdf_urls"].items():
        content,sha=fetch(url)
        if digest(content)!=sha:raise ValueError("cloud PDF archive digest mismatch")
        hashes[k]=sha
        order[k]=extract(content,meta["period_code"])
    if order["sorted"]!=sorted(order["sorted"]) or set(order["sorted"])!=set(order["draw"]):
        raise ValueError("cloud PDF versions disagree")
    positions={v:i for i,v in enumerate(order["draw"],1)}
    packet={**meta,"listing_sha256":h,"pdf_sha256":hashes,"tier_twd":1_000_000,
            "entry_count":len(positions),"entries_sha256":digest([[v,positions[v]] for v in order["sorted"]])}
    doc,new=document(c,KEY,"published_million",packet,hashes["sorted"],{"source_url":meta["pdf_urls"]["sorted"],**packet})
    if new:
        section(c,doc,"official_listing",canonical(packet))
        for i,serial in enumerate(order["sorted"],1):
            section(c,doc,f"sorted:page:1:entry:{i}",canonical({"serial":serial,"draw_ordinal":positions[serial]}))
    return {"status":"OBSERVED","period":meta["period"],"entries":len(positions),"document_id":doc,"listing_sha256":h}

def read_entries(c,doc):
    """Return a verified complete persisted list or fail closed."""
    receipt=c.execute("SELECT sha256,raw_sha256 FROM documents WHERE id=? AND source_id=? AND external_id='published_million'",(doc,KEY)).fetchone()
    if not receipt:raise ValueError("missing cloud document receipt")
    meta=None;winners=[];evidence_rows=[]
    for sid,loc,body in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
        obj=json.loads(body)
        if not isinstance(obj,dict):raise ValueError("invalid cloud archive section")
        evidence_rows.append((sid,loc,body))
        if loc=="official_listing":
            if meta is not None:raise ValueError("duplicate cloud listing")
            meta=obj
            continue
        m=re.fullmatch(r"sorted:page:1:entry:([1-9][0-9]?)",loc)
        if not m or not re.fullmatch(TOKEN,obj.get("serial","")) or type(obj.get("draw_ordinal")) is not int:
            raise ValueError("invalid stored cloud list entry")
        winners.append((int(m.group(1)),obj["serial"],obj["draw_ordinal"],loc))
    winners.sort()
    count=len(winners);expected=list(range(1,count+1));serials=[x[1] for x in winners]
    if not isinstance(meta,dict) or digest(meta)!=receipt[0] or meta["pdf_sha256"]["sorted"]!=receipt[1] or count<1 or meta.get("entry_count")!=count or meta.get("entries_sha256")!=digest([[x[1],x[2]] for x in winners]) or \
       [i for i,*_ in winners]!=expected or sorted(x[2] for x in winners)!=expected or serials!=sorted(set(serials)):
        raise ValueError("incomplete or unverified stored cloud list")
    return meta,winners,evidence_rows

def matching(rows):
    serial=z3.String("cloud_invoice_serial")
    return serial,z3.Or(*[serial==z3.StringVal(item) for item in rows])

def check_number(c,period,number,as_of=None,*,snapshot=None):
    """Look up the published million list without persisting the input or claiming."""
    if not isinstance(period,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}/[0-9]{2}",period):
        raise ValueError("explicit draw period required (YYYY-MM/MM)")
    if not isinstance(number,str) or not re.fullmatch(TOKEN,number):
        raise ValueError("expected two uppercase ASCII letters followed by eight digits")
    cut=date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo("Asia/Taipei")).date()
    unavailable={"status":"DRAW_UNAVAILABLE","period":period}
    if snapshot is None:
        docs=c.execute("""SELECT d.id,d.fetched_at,d.sha256 FROM documents d
            JOIN sources s ON s.id=d.source_id
            WHERE d.source_id=? AND d.external_id='published_million' AND s.status='FETCHED'
              AND d.system_to IS NULL AND json_extract(d.metadata,'$.period')=?""",(KEY,period)).fetchall()
    else:
        if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
            raise ValueError("explicit cloud archive SHA-256 required")
        # The document hash binds the listing, both PDFs and ordered entries.
        # Reversions can leave several copies of the same packet. Do not use
        # the current period or source status to substitute for this archive.
        docs=c.execute("""SELECT id,fetched_at,sha256 FROM documents WHERE source_id=?
            AND external_id='published_million' AND sha256=? ORDER BY fetched_at DESC,id""",
            (KEY,snapshot)).fetchall()
    if not docs or (snapshot is None and len(docs)!=1):return unavailable
    doc_id,fetched,archive_hash=docs[0]
    try:
        meta,rows,_=read_entries(c,doc_id)
        if meta["period"]!=period:return unavailable
        start,end=(date.fromisoformat(meta[x]) for x in ("claim_start","claim_end"))
        hashes,urls=meta["pdf_sha256"],meta["pdf_urls"]
    except (ValueError,TypeError,KeyError):
        return unavailable
    serial,rule=matching([x[1] for x in rows])
    solver=z3.Solver();solver.set(timeout=1500);solver.add(serial==z3.StringVal(number),rule)
    result=solver.check()
    if result==z3.unknown:return {"status":"UNDETERMINED","period":period}
    match=next((row for row in rows if row[1]==number),None) if result==z3.sat else None
    if result==z3.sat and match is None:return unavailable
    return {"status":"MATCH_MILLION" if match else "NO_MATCH_MILLION","period":period,
            "listed_face_value_twd":1_000_000 if match else None,
            "window":{"start":start.isoformat(),"end":end.isoformat(),"as_of":cut.isoformat(),"within":start<=cut<=end},
            "provenance":{"listing_url":URL,"listing_sha256":meta["listing_sha256"],"pdf_urls":urls,"pdf_sha256":hashes,
                          "document_id":doc_id,"archive_sha256":archive_hash,"fetched_at":fetched,"sorted_locator":match[3] if match else None,
                          "draw_ordinal":match[2] if match else None},
            "scope":"published cloud million-prize list only; no determination of other awards, carrier, eligibility or payment"}

def evaluate(c,run,report,record):
    expected=report.get(KEY,{})
    if expected.get("status")!="OBSERVED":return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    # The observed input may have been superseded before this run reads SQLite.
    # Verify the exact receipt instead of substituting the newest draw.
    doc=expected.get("document_id")
    try:
        if not isinstance(doc,str) or not re.fullmatch(r"[a-f0-9]{64}",doc):
            raise ValueError("invalid cloud document receipt")
        meta,verified,evidence_rows=read_entries(c,doc)
        count=expected.get("entries")
        if (meta["listing_sha256"]!=expected.get("listing_sha256") or meta["period"]!=expected.get("period")
                or type(count) is not int or len(verified)!=count):
            raise ValueError("cloud run receipt mismatch")
    except (ValueError,TypeError,KeyError):
        return {"status":"FAILED","checks":[]}
    rows=[x[1] for x in verified]
    refs=[evidence(c,doc,loc,body,sid) for sid,loc,body in evidence_rows]
    serial,full=matching(rows)
    same_digits=z3.Or(*[z3.SuffixOf(z3.StringVal(item[2:]),serial) for item in rows])
    accepted=z3.Bool("matches_official_full_track_and_number")
    checks=[]
    for name,clause,expected in (
        ("one_published_match",accepted,"SAT"),
        ("digits_only_not_enough",z3.And(same_digits,z3.Not(full),accepted),"UNSAT"),
        ("unlisted_serial_cannot_match",z3.And(z3.Not(full),accepted),"UNSAT"),
    ):
        s=z3.Solver();s.set(timeout=5000);s.add(accepted==full,clause)
        checks.append(record(c,run,KEY,name,s,expected,refs,
            "Million-prize published serial identity only; no eligibility, assertion of a claim or other award tiers"))
    return {"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in checks) else "FAILED",
            "period":meta["period"],"entries":len(rows),"archive_sha256":digest(meta),"checks":checks}
