"""Cross-check the published small-business VAT threshold arithmetic only."""
from datetime import date, datetime
import json
from io import BytesIO
import re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import z3

from core.db import canonical, digest, document, evidence, section

LAW = "mof_vat_threshold_order"
COPY = "mof_vat_threshold_etax"
GAZETTE = "mof_vat_threshold_gazette"
URLS = {LAW: "https://law-out.mof.gov.tw/LawContent.aspx?id=FL006090&media=print",
        COPY: "https://www.etax.nat.gov.tw/etwmain/tax-info/network-transaction-taxtation-area/regulation",
        GAZETTE: "https://gazette.nat.gov.tw/EG_FileManager/eguploadpub/eg030233/ch04/type1/gov30/num8/Eg.pdf"}
ORDER = "台財稅字第11304677940號"
PARSER_VERSION = 4
SCOPE = ("Historical MOF order and exact monthly threshold arithmetic for its two specified categories; "
         "not individual tax liability, registration advice, effective amendments, or a profit model")


def _gazette_text(raw):
    from pypdf import PdfReader
    if not raw.startswith(b"%PDF-") or len(raw) > 2_000_000:
        raise ValueError("unverified VAT gazette PDF")
    try:
        reader = PdfReader(BytesIO(raw), strict=True)
        if reader.is_encrypted or len(reader.pages) != 1:
            raise ValueError("unverified VAT gazette PDF")
        return reader.pages[0].extract_text()
    except Exception as exc:
        raise ValueError("unverified VAT gazette PDF") from exc


def parse(raw, key):
    compact = lambda text: re.sub(r"\s+","",text)
    if key == GAZETTE:
        text = compact(_gazette_text(raw))
        if ("行政院公報第030卷第233期20241212財政經濟篇" not in text or
                "財政部令中華民國113年12月12日"+ORDER not in text or
                "小規模營業人營業稅起徵點修正規定" not in text or "≧" not in text):
            raise ValueError("unverified VAT gazette edition")
    else:
        page = BeautifulSoup(raw, "html.parser")
        if key == LAW:
            headers={}
            for r in page.select("table.tab-edit tr"):
                if not r.th or not r.td:continue
                label=compact(r.th.get_text())
                if label in headers:raise ValueError("unverified VAT order duplicate header")
                headers[label]=compact(r.td.get_text())
            issued = headers.get("修正日期：")
            if (headers.get("發文字號：") != ORDER+"令" or issued != "民國113年12月12日"
                    or not headers.get("法規名稱：","").startswith("小規模營業人營業稅起徵點")):
                raise ValueError("unverified VAT order")
            blocks = page.select(".law-content-render")
        elif key == COPY:
            blocks = [p for p in page.find_all("p") if ORDER in compact(p.get_text())
                      and "中華民國113年12月12日"+ORDER+"令" in compact(p.get_text())]
        else:
            raise ValueError("unverified VAT order")
        if len(blocks) != 1:
            raise ValueError("unverified VAT order")
        text = compact(blocks[0].get_text())
    pair = re.search(r"二、(買賣業.*?)起徵點為每月銷售額新[臺台]幣(10|十)萬元。三、(裝潢業.*?)起徵點為每月銷售額新[臺台]幣(5|五)萬元。四、",text)
    mix = re.search(r"四、(營業人如兼營前二點所列業別.*?百分比合計數達百分之一百者，應予課徵.*?)五、",text)
    eff = re.search(r"五、本令自中華民國(?:114年1月1日|一百十四年一月一日)生效。",text)
    if not (pair and mix and eff):
        raise ValueError("unverified VAT order")
    # The flattened published table has separate numerator and denominator
    # lines. Checking only that both labels occur cannot rule out crossed
    # denominators, a different operator, or altered percentage references.
    instruction=("營業人如兼營前二點所列業別之營業，其各點所列業別銷售額占各該點起徵點之"
                 "百分比合計數達百分之一百者，應予課徵，其計算公式如下：")
    formula=("第二點所列業別之銷售額前點所列業別之銷售額100"
             "＋≧第二點所列業別之起徵點前點所列業別之起徵點100")
    if not mix[1].startswith(instruction) or re.sub("─+","",mix[1][len(instruction):])!=formula:
        raise ValueError("unverified VAT order mixed formula")
    def industries(group):
        if not group.endswith("等業別之"):
            raise ValueError("unverified VAT order industry list")
        terms=re.split("[、及]",group.removesuffix("等業別之"))
        if not all(re.fullmatch(r"[\u3400-\u9fff]+業",term) for term in terms) or len(set(terms))!=len(terms):
            raise ValueError("unverified VAT order industry list")
        return terms
    group_2,group_3=industries(pair[1]),industries(pair[3])
    if set(group_2) & set(group_3):
        raise ValueError("unverified VAT order industry overlap")
    return {"order":ORDER,"order_date":"2024-12-12","effective_from":"2025-01-01",
            "group_2_industries":group_2,"group_3_industries":group_3,
            "group_2_ntd":100_000,"group_3_ntd":50_000,"mixed_inclusive":True,
            "evidence_text":[pair[0],mix[0],eff[0]]}


def store(c, key, raw, sha):
    if digest(raw) != sha:
        raise ValueError("unverified VAT order raw checksum")
    data = parse(raw,key)
    doc,new = document(c,key,ORDER,[PARSER_VERSION,sha,data],sha,{"source_url":URLS[key],"order_date":data["order_date"],"parser_version":PARSER_VERSION})
    if new:
        section(c,doc,"order:"+ORDER+":points-2-5",canonical(data))
    return {"status":"OBSERVED","document_id":doc,"raw_sha256":sha,"rows":1,"semantic_rules":0}


def evaluate(c, run, report, record, *, as_of=None):
    fields = ("order","order_date","effective_from","group_2_ntd","group_3_ntd","mixed_inclusive","group_2_industries","group_3_industries")
    rows={}
    gazette_available=report.get(GAZETTE,{}).get("status")=="OBSERVED"
    copy_available=report.get(COPY,{}).get("status")=="OBSERVED"
    keys=(LAW,COPY,GAZETTE) if gazette_available and copy_available else ((LAW,GAZETTE) if gazette_available else (LAW,COPY))
    for key in keys:
        item=report.get(key,{})
        if item.get("status") != "OBSERVED":
            return {"status":"SOURCE_UNAVAILABLE","checks":[]}
        row=c.execute("""SELECT d.id,s.id,s.locator,s.text,d.sha256 FROM documents d
            JOIN document_sections s ON s.document_id=d.id
            WHERE d.id=? AND d.source_id=? AND d.raw_sha256=? AND s.locator=?""",
            (item.get("document_id"),key,item.get("raw_sha256"),"order:"+ORDER+":points-2-5")).fetchone()
        if not row:
            return {"status":"SOURCE_UNAVAILABLE","checks":[]}
        doc,sec,loc,text,archive_digest=row
        try:
            parsed=json.loads(text)
            raw_sha=item.get("raw_sha256")
            if (type(item.get("rows")) is not int or item["rows"] != 1 or
                not isinstance(parsed,dict) or digest([PARSER_VERSION,raw_sha,parsed])!=archive_digest):
                raise ValueError("invalid receipt or archive")
        except (TypeError,ValueError):
            return {"status":"SOURCE_INCOMPLETE","checks":[]}
        rows[key]=(doc,sec,loc,text,parsed)
    one=rows[LAW][-1]
    secondary=rows[COPY][-1] if COPY in rows else None
    if any(k not in one for k in fields):
        return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    def conflicts_with(other):
        return [k for k in fields if k not in other or one[k]!=other[k]]
    conflicts=conflicts_with(secondary) if secondary is not None else []
    comparisons={}
    if gazette_available:
        original_conflicts=conflicts_with(rows[GAZETTE][-1])
        if original_conflicts:
            refs=[evidence(c,doc,loc,text,sec) for doc,sec,loc,text,_ in rows.values()]
            return {"status":"SOURCE_CONFLICT","conflicting_fields":original_conflicts,
                    "comparison":"ministry_order_vs_promulgated_gazette","evidence":refs,"checks":[]}
        comparisons={"authority_pair":"ministry_order_and_promulgated_gazette",
                     "secondary_copy_status":"OBSERVED" if secondary is not None else "UNAVAILABLE",
                     "secondary_copy_conflicting_fields":conflicts}
    elif conflicts:
        refs=[evidence(c,doc,loc,text,sec) for doc,sec,loc,text,_ in rows.values()]
        return {"status":"SOURCE_CONFLICT","conflicting_fields":conflicts,"evidence":refs,"checks":[]}
    day=date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo("Asia/Taipei")).date()
    if day<date.fromisoformat(one["effective_from"]):
        return {"status":"BEFORE_EFFECTIVE_DATE","checks":[]}
    references={key:evidence(c,doc,loc,text,sec) for key,(doc,sec,loc,text,_) in rows.items()}
    refs=list(references.values())
    proof_refs=[references[LAW],references[GAZETTE]] if gazette_available else refs
    a,b=z3.Reals("monthly_group_two_ntd monthly_group_three_ntd")
    x,y=one["group_2_ntd"],one["group_3_ntd"]
    ratio=a/x+b/y
    integer_inequality=(a*y+b*x>=x*y)
    checks=[]
    # Exact proof over nonnegative monthly sales, not cases with real taxpayers.
    for label, conditions, expected in (
        ("formula_equivalence",(z3.Xor(ratio>=1,integer_inequality),),"UNSAT"),
        ("mixed_exact_boundary",(a==x//2,b==y//2,ratio>=1),"SAT"),
        ("mixed_boundary_not_below",(a==x//2,b==y//2,ratio<1),"UNSAT"),
        ("both_under_can_meet",(a<x,b<y,ratio>=1),"SAT"),
        ("one_ntd_under_exact_boundary",(a==x//2-1,b==y//2,ratio>=1),"UNSAT")):
        s=z3.Solver()
        s.add(a>=0,b>=0,*conditions)
        checks.append(record(c,run,LAW,label,s,expected,proof_refs,SCOPE))
    return {"status":"DIAGNOSTIC_Z3" if all(k["matched"] for k in checks) else "FAILED",
            **{k:one[k] for k in fields},**comparisons,"as_of":str(day),"checks":checks,"scope":SCOPE,
            **({"comparison_evidence":refs} if gazette_available else {})}
