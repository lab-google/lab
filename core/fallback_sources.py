"""Alternative public source adapters; stale observations stay historical."""
import re
from fractions import Fraction as F
from datetime import date
from bs4 import BeautifulSoup

def historical_crop(raw):
    soup=BeautifulSoup(raw,"html.parser")
    text=" ".join(soup.stripped_strings)
    m=re.search(r"資料截至日\s*(\d{4}-\d{2}-\d{2})",text)
    origin=re.search(r"snapshot[：:]\s*sha256:([0-9a-f]{64})",text,re.I)
    if not m or not origin or "農業部農產品交易行情" not in text:
        raise ValueError("missing historical source provenance")
    dt=date.fromisoformat(m.group(1)).isoformat()
    rows=[]
    for table in soup.select("table"):
        header=None
        for tr in table.select("tr"):
            cs=[x.get_text(" ",strip=True) for x in tr.find_all(["th","td"],recursive=False)]
            if {"市場","原始代碼","原始名稱","平均價","交易量","狀態"}.issubset(cs):header=cs;continue
            if header is None or len(cs)!=len(header):continue
            r=dict(zip(header,cs))
            if r["狀態"]!="有效":continue
            market=re.search(r"[（(](\d+)[）)]",r["市場"])
            price=re.fullmatch(r"NT\$\s*([\d,.]+)/kg",r["平均價"])
            quantity=re.fullmatch(r"([\d,.]+)\s*kg",r["交易量"])
            if not (market and price and quantity and r["原始代碼"]):continue
            p=price.group(1).replace(",","");q=quantity.group(1).replace(",","")
            if min(F(p),F(q))<=0:continue
            rows.append({"交易日期":dt,"作物代號":r["原始代碼"],"作物名稱":r["原始名稱"],"市場代號":market.group(1),
                         "平均價":p,"交易量":q,"status":"HISTORICAL_THIRD_PARTY","origin_snapshot":origin.group(1)})
    if not rows:raise ValueError("no historical observation rows")
    return rows

def deposit_rows(raw):
    soup=BeautifulSoup(raw,"html.parser");text=" ".join(soup.stripped_strings)
    normalized=re.sub(r"\s+","",text)
    m=re.search(r"(?:QuotedDate|QuotedTime|掛牌日期|掛牌時間)[：:]?(20\d{2}[/.-]\d{1,2}[/.-]\d{1,2})",normalized,re.I)
    if not m:raise ValueError("no quote date")
    dt=date(*map(int,re.split(r"[/.-]",m.group(1)))).isoformat()
    wanted={"Demand Deposits":"demand","Demand Savings Deposits":"savings","活期存款":"demand","活期儲蓄存款":"savings","活期存款利率":"demand","活期儲蓄存款利率":"savings"}
    out={}
    for tr in soup.select("tr"):
        cs=[re.sub(r"\s+"," ",x.get_text(" ",strip=True)).strip() for x in tr.find_all(["th","td"],recursive=False)]
        cs=[x for x in cs if x]
        if len(cs)<2 or cs[0] not in wanted:continue
        vals=[x for x in cs[1:] if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?%?",x)]
        if len(set(vals))!=1:continue
        rate=F(vals[0].replace("%",""))/100
        if not 0<=rate<=1:raise ValueError("invalid rate")
        kind=wanted[cs[0]]
        if kind in out and out[kind]["annual_rate"]!=str(rate):raise ValueError("conflicting rates")
        out[kind]={"kind":kind,"annual_rate":str(rate),"quoted_date":dt,"original_cells":cs}
    if not out:raise ValueError("no deposit rows")
    return list(out.values())
