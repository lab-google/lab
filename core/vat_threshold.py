"""Cross-check the published small-business VAT threshold arithmetic only."""
from datetime import date, datetime
from fractions import Fraction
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
FIELDS = ("order","order_date","effective_from","group_2_ntd","group_3_ntd",
          "mixed_inclusive","group_2_industries","group_3_industries")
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


def _archived(c,key,sha,doc=None):
    """Read one exact compiled version; never reinterpret an altered section."""
    query="""SELECT id,sha256,metadata FROM documents
             WHERE source_id=? AND external_id=? AND raw_sha256=?"""
    args=(key,ORDER,sha)
    if doc is not None:
        query+=" AND id=?"
        args+=(doc,)
    candidates=c.execute(query+" ORDER BY fetched_at DESC,id",args).fetchall()
    loc="order:"+ORDER+":points-2-5"
    verified={}
    for did,h,header in candidates:
        expected_header=canonical({"source_url":URLS[key],"order_date":"2024-12-12","parser_version":PARSER_VERSION})
        if header!=expected_header:continue
        sections=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(did,)).fetchall()
        if len(sections)!=1 or sections[0][1]!=loc:continue
        sec,_,text=sections[0]
        try:
            data=json.loads(text)
            if (not isinstance(data,dict) or canonical(data)!=text or any(k not in data for k in FIELDS)
                or digest([PARSER_VERSION,sha,data])!=h):
                continue
        except (TypeError,ValueError):
            continue
        verified.setdefault(h,(did,sec,loc,text,data))
    return ("OBSERVED",next(iter(verified.values()))) if len(verified)==1 else (
        "SOURCE_INCOMPLETE" if candidates else "SOURCE_UNAVAILABLE",None)


def _threshold_model(data):
    a,b=z3.Reals("monthly_group_two_ntd monthly_group_three_ntd")
    x,y=data["group_2_ntd"],data["group_3_ntd"]
    return a,b,a/x+b/y,a*y+b*x>=x*y


def calculate(c,law_sha,gazette_sha,as_of,group_2,group_3):
    """Replay one explicitly named historical edition, without deciding tax liability."""
    from core.ir import q
    if any(not isinstance(h,str) or not re.fullmatch(r"[0-9a-f]{64}",h) for h in (law_sha,gazette_sha)):
        raise ValueError("two exact authority SHA256 hashes required")
    day=date.fromisoformat(as_of)
    if any(type(v) is not int or not 0<=v<=10**15 for v in (group_2,group_3)):
        raise ValueError("nonnegative whole TWD amounts from 0 to 10^15 required")
    refs={}
    data={}
    for key,sha in ((LAW,law_sha),(GAZETTE,gazette_sha)):
        status,row=_archived(c,key,sha)
        if row is None:return {"status":status,"source":key,"scope":SCOPE}
        doc,sec,loc,_,data[key]=row
        refs[key]={"url":URLS[key],"raw_sha256":sha,"document_id":doc,"section_id":sec,"locator":loc}
    policy=data[LAW]
    conflicts=[k for k in FIELDS if policy[k]!=data[GAZETTE][k]]
    if conflicts:return {"status":"SOURCE_CONFLICT","conflicting_fields":conflicts,"scope":SCOPE}
    if day<date.fromisoformat(policy["effective_from"]):
        return {"status":"BEFORE_EFFECTIVE_DATE","effective_from":policy["effective_from"],"scope":SCOPE}
    a,b,expression,threshold=_threshold_model(policy)
    ratio=Fraction(group_2,policy["group_2_ntd"])+Fraction(group_3,policy["group_3_ntd"])
    sol=z3.Solver()
    sol.add(a>=0,b>=0,a==group_2,b==group_3)
    if sol.check()!=z3.sat:return {"status":"UNDETERMINED","scope":SCOPE}
    sol.add(z3.Or(expression!=q(ratio),z3.Xor(threshold,z3.BoolVal(ratio>=1))))
    if sol.check()!=z3.unsat:return {"status":"UNDETERMINED","scope":SCOPE}
    return {"status":"OBSERVED_FORMULA","order":ORDER,"as_of":day.isoformat(),
            "effective_from":policy["effective_from"],"published_formula_ratio":str(ratio),
            "comparison":"AT_OR_ABOVE" if ratio>=1 else "BELOW","provenance":refs,"scope":SCOPE}


def evaluate(c, run, report, record, *, as_of=None):
    fields=FIELDS
    rows={}
    gazette_available=report.get(GAZETTE,{}).get("status")=="OBSERVED"
    copy_available=report.get(COPY,{}).get("status")=="OBSERVED"
    keys=(LAW,COPY,GAZETTE) if gazette_available and copy_available else ((LAW,GAZETTE) if gazette_available else (LAW,COPY))
    for key in keys:
        item=report.get(key,{})
        if item.get("status") != "OBSERVED":
            return {"status":"SOURCE_UNAVAILABLE","checks":[]}
        if type(item.get("rows")) is not int or item["rows"]!=1 or not item.get("document_id"):
            return {"status":"SOURCE_INCOMPLETE","checks":[]}
        status,row=_archived(c,key,item.get("raw_sha256"),item["document_id"])
        if row is None:return {"status":status,"checks":[]}
        rows[key]=row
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
    a,b,ratio,integer_inequality=_threshold_model(one)
    x,y=one["group_2_ntd"],one["group_3_ntd"]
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
