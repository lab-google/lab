"""Official dated interest-rate snapshots, with explicit parsing diagnostics."""
from datetime import datetime,date
from zoneinfo import ZoneInfo
import re
from bs4 import BeautifulSoup
from core.fallback_sources import deposit_rows

def today():
    return datetime.now(ZoneInfo("Asia/Taipei")).date()

def dated_url(day=None):
    day=day or today()
    return "https://rate.bot.com.tw/twd/"+day.isoformat()+"?Lang=zh-TW"

def inspect(raw):
    # Diagnostic only: record the presence/absence of expected public markers,
    # not page text, cookies, session IDs, or response headers.
    soup=BeautifulSoup(raw,"html.parser")
    text=" ".join(soup.stripped_strings)
    title=soup.title.get_text(" ",strip=True) if soup.title else ""
    return {"bytes":len(raw),"detected_encoding":soup.original_encoding,
        "has_official_title":bool(re.search(r"牌告利率|Interest Rates",title,re.I)),
        "has_quote_label":bool(re.search(r"掛牌日期|掛牌時間|Quoted\s*Date|Quoted\s*Time",text,re.I)),
        "has_demand_label":bool(re.search(r"活期存款|Demand Deposits",text,re.I)),
        "tables":len(soup.select("table")),"inputs":len(soup.select("input")),
        "is_error_page":bool(re.search(r"access denied|request rejected|service unavailable|系統忙碌",text[:3000],re.I))}

def parse(raw):
    # UTF-8 decoding first only if strict and the expected Chinese label is
    # found. Preserve bytes and fall back to BeautifulSoup's declared encoding.
    candidates=[]
    for encoding in ("utf-8-sig","cp950"):
        try:
            text=raw.decode(encoding)
        except UnicodeDecodeError:continue
        if re.search(r"掛牌日期|掛牌時間|Quoted\s*Date|Quoted\s*Time",text,re.I):
            candidates.append(text)
    if not candidates:candidates=[raw]
    results=[]
    for data in candidates:
        try:results.append(deposit_rows(data))
        except ValueError:continue
    if not results:return deposit_rows(raw)
    # Never choose one of conflicting interpretations.
    if any(r!=results[0] for r in results[1:]):raise ValueError("conflicting decoded rows")
    return results[0]


HTML_KEYS=frozenset(("bank_deposit","bank_deposit_en","bank_deposit_dated"))


def archive_payload(key,sha,rows):
    return ["bot_demand_v1",key,sha,rows]


def validated_html_snapshot(c,key,receipt):
    """Use the exact original receipt and all normalized ordered rows."""
    import json
    from core.db import digest
    if key not in HTML_KEYS or not isinstance(receipt,dict) or receipt.get("status")!="OBSERVED":
        return None
    doc,sha,count=(receipt.get(k) for k in ("document_id","raw_sha256","rows"))
    if (not isinstance(doc,str) or not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{64}",sha)
            or type(count) is not int or not 1<=count<=20):return None
    found=c.execute("""SELECT sha256,metadata FROM documents WHERE id=? AND source_id=?
                       AND external_id='snapshot' AND raw_sha256=?""",(doc,key,sha)).fetchone()
    if not found:return None
    try:
        meta=json.loads(found[1])
        if type(meta["rows"]) is not int or meta["rows"]!=count:return None
        rows=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
        if len(rows)!=count:return None
        by_position={}
        for sec,where,raw in rows:
            if not re.fullmatch(r"0|[1-9][0-9]*",where) or sec!=digest([doc,where]):return None
            i=int(where)
            if i in by_position:return None
            value=json.loads(raw)
            if not isinstance(value,dict):return None
            by_position[i]=(sec,where,raw,value)
        ordered=[by_position[i] for i in range(count)]
        if digest(archive_payload(key,sha,[row[3] for row in ordered]))!=found[0]:return None
    except (AttributeError,KeyError,TypeError,ValueError):return None
    return doc,ordered
