"""Cross-check the Ministry of Finance cloud million-prize PDFs, not claims."""
import io,json,re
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
    packet={**meta,"listing_sha256":h,"pdf_sha256":hashes,"tier_twd":1_000_000}
    doc,new=document(c,KEY,"published_million",packet,hashes["sorted"],{"source_url":meta["pdf_urls"]["sorted"],**packet})
    if new:
        section(c,doc,"official_listing",canonical(packet))
        for i,serial in enumerate(order["sorted"],1):
            section(c,doc,f"sorted:page:1:entry:{i}",canonical({"serial":serial,"draw_ordinal":positions[serial]}))
    return {"status":"OBSERVED","period":meta["period"],"entries":len(positions)}

def evaluate(c,run,report,latest,record):
    if report.get(KEY,{}).get("status")!="OBSERVED":return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    doc=latest(c,KEY)
    rows=[];refs=[]
    for sid,loc,body in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
        refs.append(evidence(c,doc,loc,body,sid))
        if loc!="official_listing":rows.append(json.loads(body)["serial"])
    if not rows or len(rows)!=len(set(rows)):return {"status":"FAILED","checks":[]}
    serial=z3.String("cloud_invoice_serial")
    full=z3.Or(*[serial==z3.StringVal(item) for item in rows])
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
            "entries":len(rows),"checks":checks}
