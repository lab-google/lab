"""Evidence-linked dates and ceilings, not benefit approval or available funding."""
from datetime import date
import json
import re

import z3

from core.db import canonical, digest, evidence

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


def subsidy_window(c,run,texts,docs,record,as_of):
    """A standalone public Energy Agency bound if a separate tax source is unavailable."""
    from lab import SOURCES
    unavailable={"status":"SOURCE_UNAVAILABLE","checks":[],
                 "missing":"independently matching Energy Agency program notice and public terms"}
    stored={}
    for k in ("s05","s07"):
        doc,txt=docs.get(k),texts.get(k)
        if not doc or not txt:return unavailable
        meta=c.execute("SELECT metadata,raw_sha256,sha256 FROM documents WHERE id=? AND source_id=? AND external_id='snapshot'",
                       (doc,"bank:"+k)).fetchone()
        rows=c.execute("SELECT id,text FROM document_sections WHERE document_id=? AND locator='normalized_text'",(doc,)).fetchall()
        try:
            valid=meta and json.loads(meta[0]).get("source_url")==SOURCES[k][1] and re.fullmatch(r"[a-f0-9]{64}",meta[1]) and digest(meta[1])==meta[2]
        except (AttributeError,TypeError,ValueError):
            valid=False
        if not valid or rows!=[(digest([doc,"normalized_text"]),txt)]:return unavailable
        stored[k]=(doc,rows[0][0])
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
