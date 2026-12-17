"""Evidence-linked dates and ceilings, not benefit approval or available funding."""
from datetime import date
import re

import z3

from core.db import canonical, digest, document, evidence, section

ROC = r"([0-9]{2,3})年([0-9]{1,2})月([0-9]{1,2})日"
SHORT = r"([0-9]{2,3})/([0-9]{1,2})/([0-9]{1,2})"
AMOUNT = r"([1-9][0-9]{0,5}|[1-9][0-9]{0,2},[0-9]{3})(?![0-9,])"


def unique(text, pattern):
    matches = list(re.finditer(pattern, text))
    if not matches or len({m.groups() for m in matches}) != 1:
        raise ValueError("missing or conflicting published terms")
    first = matches[0]
    return first.groups(), {"offset":first.start(), "text":first[0]}


def window(text, pattern):
    groups, span = unique(text, pattern)
    year, month, day, end_year, end_month, end_day = map(int, groups)
    first, last = date(year+1911, month, day), date(end_year+1911, end_month, end_day)
    if first > last:
        raise ValueError("inverted period")
    return (first, last), span


BENEFIT_SOURCES=("s05","s06","s07")
ARCHIVE="official_benefit_normalized_v1"


def benefit_text_archive(c,sid,raw,raw_hash):
    from bs4 import BeautifulSoup
    from lab import SOURCES,extract_text
    if sid not in BENEFIT_SOURCES or digest(raw)!=raw_hash:
        raise ValueError("benefit snapshot raw identity mismatch")
    url=SOURCES[sid][1]
    text=extract_text({"id":sid},BeautifulSoup(raw,"html.parser"))
    if not text:
        raise ValueError("benefit snapshot has no text")
    meta={"source_url":url,"parser":ARCHIVE}
    doc,new=document(c,"bank:"+sid,"snapshot",[ARCHIVE,raw_hash,meta,text],raw_hash,meta)
    if new:section(c,doc,"normalized_text",text)
    if verified_benefit_text(c,sid,doc,text) is None:
        raise ValueError("benefit snapshot text mismatch")
    return doc,text


def verified_benefit_text(c,sid,doc,text):
    from lab import SOURCES
    if sid not in BENEFIT_SOURCES or not doc or not isinstance(text,str) or not text:
        return None
    header=c.execute("""SELECT d.metadata,d.raw_sha256,d.sha256
        FROM documents d JOIN sources s ON s.id=d.source_id
        WHERE d.id=? AND d.source_id=? AND d.external_id='snapshot' AND d.system_to IS NULL
          AND s.status='FETCHED' AND s.url=?""",(doc,"bank:"+sid,SOURCES[sid][1])).fetchone()
    meta={"source_url":SOURCES[sid][1],"parser":ARCHIVE}
    if not header or not isinstance(header[1],str) or not re.fullmatch(r"[a-f0-9]{64}",header[1]):
        return None
    if header!=(canonical(meta),header[1],digest([ARCHIVE,header[1],meta,text])):
        return None
    rows=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
    sec=digest([doc,"normalized_text"])
    return sec if rows==[(sec,"normalized_text",text)] else None


def subsidy_window(c,run,texts,docs,record,as_of):
    """A standalone public Energy Agency bound if a separate tax source is unavailable."""
    unavailable={"status":"SOURCE_UNAVAILABLE","checks":[],
                 "missing":"independently matching Energy Agency program notice and public terms"}
    stored={}
    for k in ("s05","s07"):
        doc,txt=docs.get(k),texts.get(k)
        sec=verified_benefit_text(c,k,doc,txt)
        if sec is None:return unavailable
        stored[k]=(doc,sec)
    try:
        t,n=texts["s05"],texts["s07"]
        purchase, ps=window(n,r"補助購買期間[:：]自"+ROC+"起至"+ROC+"止")
        application, aps=window(n,r"受理申請期間[:：]自"+ROC+"起至"+ROC+"止")
        purchase_t, pts=window(t,r"發票日期[:：]"+SHORT+r"[～~至]"+SHORT)
        application_t, apts=window(t,r"申請期間[:：]"+SHORT+r"[～~至]"+SHORT)
        amount, ms=unique(t,r"每[台臺]補助金額[:：](?:NT\$)?"+AMOUNT)
        _, category=unique(t,r"補助項目[:：]冷氣[、,]冰箱")
        _, efficiency=unique(t,r"能源效率分級標示[:：]1級")
        _, quota=unique(t,r"經費用罄將提前截止")
        ceiling=int(amount[0].replace(",",""))
        if purchase!=purchase_t or application!=application_t:return unavailable
    except ValueError:
        return unavailable
    calendar={"published_purchase_window":list(map(str,purchase)),
              "published_application_window":list(map(str,application)),
              "published_per_device_ceiling_twd":ceiling,"tax_refund_included":False,"as_of":str(as_of),
              "missing":"early closure, available funds, individual eligibility, documentation, approval and purchase costs"}
    if as_of<application[0]:return {**calendar,"status":"INVENTORY_ONLY","checks":[]}
    refs=[]
    for k,spans in (("s05",[pts,apts,ms,category,efficiency,quota]),("s07",[ps,aps])):
        doc,sec=stored[k]
        refs.append(evidence(c,doc,"normalized_text",canonical(spans),sec))
    purchased,applied,amount_z3=z3.Ints("published_purchase_date published_application_date eligible_amount_upper_bound")
    p0,p1=(v.toordinal() for v in purchase);a0,a1=(v.toordinal() for v in application)
    constraints=(purchased>=p0,purchased<=p1,applied>=a0,applied<=a1,applied<=as_of.toordinal(),
                 applied>=purchased,amount_z3>=0,amount_z3<=ceiling)
    checks=[]
    for name,claim,want in (
        ("published_window_witness",z3.BoolVal(True),"SAT"),
        ("outside_published_window",z3.Or(purchased<p0,purchased>p1,applied<a0,applied>a1,applied<purchased),"UNSAT"),
        ("above_published_ceiling",amount_z3>ceiling,"UNSAT")):
        solver=z3.Solver();solver.set(timeout=5000);solver.add(*constraints,claim)
        checks.append(record(c,run,"government_benefits","energy_only:"+name,solver,want,refs,
                      "Archived publication bounds only; no tax refund, cash eligibility, available funding or purchase"))
    return {**calendar,"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in checks) else "FAILED","checks":checks}
