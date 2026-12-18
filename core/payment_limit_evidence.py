"""Read-only comparison of published FSC account-limit clauses, not approval."""
from datetime import date,datetime
import gzip
from pathlib import Path
import re
import zlib

from bs4 import BeautifulSoup
import z3

from core.db import canonical,digest,document,evidence,section
from core.legal_numeric import cnint

RULE="payment_limit_regulation"
TEMPLATE="payment_limit_standard_template"
URLS={
    RULE:"https://law.fsc.gov.tw/LawContent.aspx?id=GL001538",
    TEMPLATE:"https://law.fsc.gov.tw/LawContent.aspx?id=GL003338",
}
SPECS={
    RULE:("電子支付機構身分確認機制及交易限額管理辦法",r"第\s*20\s*條",r"第\s*21\s*條","article20"),
    TEMPLATE:("電子支付機構業務定型化契約範本",r"第五條\s*（電子支付帳戶使用說明）",r"第六條\s*（儲值卡使用說明）","clause5"),
}
MAX=2_000_000
VERSION="fsc_payment_limit_v1"
STATUS="CORROBORATED_ARCHIVED_LIMITS"
SCOPE=("Archived regulator rule and standard contract template for selected scope fields. "
       "A template is not an operator contract. No present applicability, account qualification, "
       "actual balances, annual estimate for the ordinary Tier III branch, authorization, transfers or provider fees.")
NT=r"等值新[臺台]幣([一二三四五六七八九十百千萬]+)元"
PERSON=r"(?:本公司|電子支付機構)"
TRADE="每月累計代理收付實質交易款項之付款金額"


def _one(values,label):
    if len(values)!=1:
        raise ValueError("missing or ambiguous FSC "+label)
    return values[0]


def _compact(text):
    return re.sub(r"\s+","",text)


def _bound(pattern,text):
    m=_one(list(re.finditer(pattern,text)),"scoped limit")
    values=tuple(cnint(x) for x in m.groups())
    if any(not 0<x<100_000_000 for x in values):
        raise ValueError("FSC bound encoding")
    return values,m.group()


def source_tiers(key,raw):
    if key not in SPECS or len(raw)>MAX:
        raise ValueError("invalid FSC payment source")
    title,begin,end,locator=SPECS[key]
    dom=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    header="金融監督管理委員會主管法規共用系統-法規內容-"+title
    if _compact(_one(dom.select("title"),"title").get_text())!=header:
        raise ValueError("unexpected FSC payment document identity")
    root=_one(dom.select("#ctl00_cp_content_divContent .law-content-render"),"document body")
    text=root.get_text("\n",strip=True)
    b=_one(list(re.finditer(r"(?m)^"+begin,text)),"account-limit heading")
    e=_one(list(re.finditer(r"(?m)^"+end,text[b.end():])),"account-limit end")
    body=_compact(text[b.end():b.end()+e.start()])
    groups=list(re.finditer(r"([一二三])、第[一二三]類電子支付帳戶：",body))
    if [m.group() for m in groups]!=[f"{i}、第{i}類電子支付帳戶：" for i in "一二三"]:
        raise ValueError("missing, duplicate, or swapped FSC tier")
    tiers=[body[m.end():groups[i+1].start() if i<2 else None] for i,m in enumerate(groups)]
    for text in tiers:
        if re.findall(r"（([一二三])）",text)!=list("一二三") or not text.startswith("（一）"):
            raise ValueError("unexpected FSC tier clause ordering")
    dates=[]
    for tr in dom.select("table tr"):
        parsed=re.fullmatch(r"(修正日期|公發布日)：民國([0-9]{2,3})年([0-9]{1,2})月([0-9]{1,2})日",
                            _compact(tr.get_text(" ",strip=True)))
        if parsed and parsed[1]==("修正日期" if key==RULE else "公發布日"):
            dates.append(date(int(parsed[2])+1911,int(parsed[3]),int(parsed[4])).isoformat())
    edition=_one(dates,"edition date")
    return locator,edition,tiers


def parse(key,raw):
    locator,edition,tiers=source_tiers(key,raw)
    agency="電子支付機構" if key==RULE else "本公司"
    agreement=_one(re.findall(r"（一）每月累計代理收付實質交易款項之收款及付款金額，由"+agency+r"與使用者約定之。",tiers[0]),
                   "tier-one agreement scope")
    sector2,sector2_text=_bound(r"（一）每月累計收款及付款金額，分別以"+NT+r"為限。",tiers[1])
    # Keep both conditional limits inseparable from the exact discretion wording.
    risk="其風險" if key==RULE else "風險"
    tier3,tier3_text=_bound(r"（一）"+TRADE+r"，以"+NT+r"為限。"+agency+r"得視"+risk+
         r"承擔能力或使用者實際需要，提高"+TRADE+r"，但"+TRADE+r"，不得超過"+NT+
         r"，且每年累計代理收付實質交易款項之付款金額，以"+NT+r"為限。",tiers[2])
    if not tier3[0]<tier3[1]<tier3[2]:
        raise ValueError("invalid FSC tier-three limit ordering")
    fragments=[
        ("tier1:monthly-real-trade",{"published_fixed_twd":None,"requires_operator_contract":True},agreement),
        ("tier2:monthly-separate",{"monthly_receipts_twd":sector2[0],"monthly_payments_twd":sector2[0]},sector2_text),
        ("tier3:monthly-and-enhanced-annual",{"ordinary_monthly_real_trade_payment_twd":tier3[0],
         "enhanced_monthly_real_trade_payment_twd":tier3[1],"enhanced_annual_real_trade_payment_twd":tier3[2],
         "enhancement_is_not_automatic":True},tier3_text),
    ]
    for i,tier in enumerate(tiers,1):
        values,fragment=_bound(r"（二）儲值餘額以"+NT+r"為限。",tier)
        fragments.append((f"tier{i}:stored-balance",{"published_stored_balance_twd":values[0]},fragment))
    return [{"locator":locator+":"+loc,"field":loc,"edition_date":edition,"values":output,"excerpt":fragment}
            for loc,output,fragment in fragments]


def version(key,sha,rows):
    return [VERSION,key,sha,rows]


def metadata(key):
    return {"source_url":URLS[key],"parser":VERSION}


def store(c,key,raw,sha):
    if digest(raw)!=sha:
        raise ValueError("FSC raw digest mismatch")
    rows=parse(key,raw)
    doc,new=document(c,key,"snapshot",version(key,sha,rows),sha,metadata(key))
    if new:
        for r in rows:
            section(c,doc,r["locator"],canonical(r))
    from core.payment_remittance import store_if_supported
    remit=store_if_supported(c,key,raw,sha)
    return {"status":"OBSERVED","document_id":doc,"raw_sha256":sha,"rows":len(rows),"remittance":remit}


def verified(c,raw_dir,key,sha):
    with gzip.open(Path(raw_dir)/(sha+".gz"),"rb") as archive:
        raw=archive.read(MAX+1)
    if digest(raw)!=sha:
        raise ValueError("FSC raw digest mismatch")
    rows=parse(key,raw)
    found=c.execute("""SELECT d.id,d.sha256,d.fetched_at,d.metadata FROM documents d
        JOIN sources s ON s.id=d.source_id AND s.url=?
        WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=?
        ORDER BY d.fetched_at DESC,d.id LIMIT 1""",(URLS[key],key,sha)).fetchone()
    if not found:
        raise ValueError("FSC archive not in SQLite")
    doc,fp,stamp,meta=found
    if (fp!=digest(version(key,sha,rows)) or datetime.fromisoformat(stamp).utcoffset() is None
            or meta!=canonical(metadata(key))):
        raise ValueError("FSC SQLite archive header mismatch")
    sections=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if sections!=sorted((digest([doc,r["locator"]]),r["locator"],canonical(r)) for r in rows):
        raise ValueError("FSC SQLite clause mismatch")
    return {"source_url":URLS[key],"document_id":doc,"raw_sha256":sha,"fetched_at":stamp,
            "edition_date":rows[0]["edition_date"],"sections":[{**r,"id":digest([doc,r["locator"]])} for r in rows]}


def proof(values):
    group=values["tier3:monthly-and-enhanced-annual"]
    monthly=z3.Int("tier3_monthly_real_trade_payment_ntd")
    annual=z3.Int("tier3_annual_real_trade_payment_ntd")
    enhanced=z3.Bool("archive_model_conditional_enhancement")
    receipts,payments=z3.Ints("tier2_monthly_receipt_ntd tier2_monthly_payment_ntd")
    ordinary=group["ordinary_monthly_real_trade_payment_twd"]
    bigger=group["enhanced_monthly_real_trade_payment_twd"]
    yearly=group["enhanced_annual_real_trade_payment_twd"]
    other=values["tier2:monthly-separate"]
    inbound=other["monthly_receipts_twd"];outbound=other["monthly_payments_twd"]
    s=z3.Solver()
    s.set(timeout=5000)
    s.add(monthly>=0,annual>=monthly,monthly<=z3.If(enhanced,bigger,ordinary),
          z3.Implies(enhanced,annual<=yearly),receipts>=0,payments>=0,receipts<=inbound,payments<=outbound)
    checks=[
        ("ordinary_monthly_overflow","UNSAT",z3.And(z3.Not(enhanced),monthly>ordinary)),
        ("enhanced_distinct_ceiling_witness","SAT",z3.And(enhanced,monthly==bigger,annual==yearly)),
        ("enhanced_monthly_overflow","UNSAT",z3.And(enhanced,monthly>bigger)),
        ("enhanced_annual_overflow","UNSAT",z3.And(enhanced,monthly==ordinary,annual>yearly)),
        ("separate_tier2_directional_bounds","UNSAT",z3.Or(receipts>inbound,payments>outbound)),
    ]
    return s,checks


def lookup(c,raw_dir,rule_sha,template_sha):
    if any(not isinstance(h,str) or not re.fullmatch(r"[a-f0-9]{64}",h) for h in (rule_sha,template_sha)):
        raise ValueError("two exact lowercase FSC SHA-256 values required")
    try:
        sources={k:verified(c,raw_dir,k,h) for k,h in zip(URLS,(rule_sha,template_sha),strict=True)}
    except (OSError,EOFError,ValueError,zlib.error):
        return {"status":"ARCHIVE_UNAVAILABLE"}
    values={k:{r["field"]:r["values"] for r in p["sections"]} for k,p in sources.items()}
    if values[RULE]!=values[TEMPLATE]:
        return {"status":"SOURCE_DISAGREEMENT"}
    solver,checks=proof(values[RULE])
    if any(str(solver.check(predicate)).upper()!=wanted for _,wanted,predicate in checks):
        return {"status":"PROOF_UNVERIFIED"}
    return {"status":STATUS,"covered_fields":values[RULE],"source_roles":{RULE:"regulation_article_20",TEMPLATE:"unsigned_public_contract_template_clause_5"},
            "provenance":sources,"scope":SCOPE}


def audit(c,run,report,raw_dir,record):
    if not all(report.get(k,{}).get("status")=="OBSERVED" for k in URLS):
        return {"status":"SOURCE_UNAVAILABLE","missing":[k for k in URLS if report.get(k,{}).get("status")!="OBSERVED"]}
    found=lookup(c,raw_dir,*(report[k]["raw_sha256"] for k in URLS))
    if found["status"]!=STATUS:
        return found
    s,checks=proof(found["covered_fields"])
    proof_results=[]
    for label,wanted,predicate in checks:
        prefix="tier2:" if label.startswith("separate_tier2") else "tier3:"
        refs=[evidence(c,p["document_id"],r["locator"],canonical(r),r["id"])
              for p in found["provenance"].values() for r in p["sections"] if r["field"].startswith(prefix)
              and not r["field"].endswith("stored-balance")]
        s.push()
        s.add(predicate)
        proof_results.append(record(c,run,"fsc_payment_limit_diagnostic",label,s,wanted,refs,SCOPE))
        s.pop()
    return {"status":STATUS if all(r["matched"] for r in proof_results) else "PROOF_UNVERIFIED","checks":proof_results,
            "covered_fields":found["covered_fields"],"source_roles":found["source_roles"],"scope":SCOPE}
