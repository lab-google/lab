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
