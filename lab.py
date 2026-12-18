import concurrent.futures
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from core.fx_quote_time import source_quote_time,source_quote_scope,quote_instant,pair_candidates,MAX_QUOTE_GAP_SECONDS

SOURCES = {
    "s01": ("BOT", "https://rate.bot.com.tw/xrt?Lang=zh-TW", "cash_first"),
    "s02": ("Fubon", "https://ebank.taipeifubon.com.tw/BFS/cdfqu/cdfqu006/CDFQU006_Home.faces", "spot_first"),
    "s03": ("LandBank", "https://rate.landbank.com.tw/zh-TW/Foreign", "spot_first"),
    "s04": ("FirstBank", "https://www.firstbank.com.tw/sites/fcb/ForexInquiry", "separate"),
    "s05": ("Energy", "https://save3000.moeaea.gov.tw/subsidy02/tips/list.aspx", "text"),
    "s06": ("Tax", "https://www.etax.nat.gov.tw/etwmain/tax-info/understanding/tax-saving-secret/qmJ2Q7p", "text"),
    "s07": ("EnergyNotice", "https://www.moeaea.gov.tw/ECW/populace/Law/Content.aspx?menu_id=21985", "text"),
}
from terms import SOURCES as TERM_SOURCES, evaluate as evaluate_terms
SOURCES.update(TERM_SOURCES)
NUM = re.compile(r"^\d+(?:\.\d+)?$")
CCY = re.compile(r"[\(（]([A-Z]{3})[\)）]")
OUT = Path("out")

def now():
    return datetime.now(timezone.utc).isoformat()

def compact(text):
    return re.sub(r"\s+", "", text).replace("，", ",").replace("－", "-")

def fetch(item):
    sid, (name, url, layout) = item
    meta = dict(id=sid, name=name, url=url, fetched_at=now(), layout=layout)
    try:
        with requests.get(url, timeout=(8, 20), stream=True,
                          headers={"User-Agent": "LAB public data research/0.1"}) as resp:
            resp.raise_for_status()
            data = bytearray()
            for chunk in resp.iter_content(65536):
                data.extend(chunk)
                if len(data) > 5_000_000:
                    raise ValueError("response exceeds limit")
            raw = bytes(data)
            meta.update(final_url=resp.url, sha256=hashlib.sha256(raw).hexdigest(),
                        fetched_at=now(), http_status=resp.status_code)
        path=OUT/"raw"/(meta["sha256"]+".html")
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(raw)
        meta["snapshot"]=str(path)
        soup = BeautifulSoup(raw, "html.parser")
        quoted = source_quote_time(sid,soup) if layout!="text" else None
        stamp = quote_instant(quoted)
        meta["source_time"] = quoted if stamp and stamp<=datetime.fromisoformat(meta["fetched_at"]) else None
        meta["status"] = "FETCHED"
        return meta, soup
    except Exception as exc:
        meta.update(status="FETCH_FAILED", error=str(exc)[:400])
        return meta, None

def decimal_value(s):
    s = s.strip().replace(",", "")
    return Decimal(s) if NUM.fullmatch(s) else None

def quotes(meta, soup):
    records = {}
    if soup is None:
        return []
    layout = meta["layout"]
    scope = source_quote_scope(meta.get("id"),soup)
    if scope is None:return []
    for row in scope.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in row.find_all("td", recursive=False)]
        if not cells:
            continue
        name = CCY.search(" ".join(cells[:2]))
        if not name:
            continue
        ccy = name.group(1)
        if layout == "separate":
            if len(cells) < 4 or cells[1] not in ("即期", "現鈔", "現金"):
                continue
            pairs = [(("spot" if cells[1] == "即期" else "cash"), cells[2:4])]
        else:
            # Preserve the four displayed columns, including unsupported cells.
            # BOT repeats the mobile columns later; never fill a missing rate
            # from another direction, quote kind or duplicate mobile field.
            start = next((i for i, c in enumerate(cells[:2]) if CCY.search(c)), None)
            if start is None:
                continue
            vals = cells[start+1:start+5]
            if len(vals) != 4:
                continue
            kinds = ("cash", "spot") if layout == "cash_first" else ("spot", "cash")
            pairs = list(zip(kinds, [vals[:2], vals[2:4]]))
        for kind, pair in pairs:
            bid, ask = map(decimal_value, pair)
            if bid is None or ask is None or not (0 < bid <= ask):
                continue
            key = (ccy, kind)
            candidate = dict(source=meta["id"], currency=ccy, kind=kind,
                             bid=str(bid), ask=str(ask), source_time=meta["source_time"],
                             evidence=" | ".join(cells[:6]))
            previous = records.get(key)
            if previous:
                # Compare the exact rates, not trailing zeros in the display.
                # Retain the first source row as evidence for equivalent values.
                if (Decimal(previous["bid"]), Decimal(previous["ask"])) != (bid, ask):
                    raise ValueError("conflicting duplicate quote")
                continue
            records[key] = candidate
    return list(records.values())

def best_choice(values):
    """Legacy baseline; direct selection, not symbolic search."""
    if not values:
        return None
    if any(abs(v) >= 10**12 for v in values):
        raise ValueError("coefficient outside MVP bound")
    i = max(range(len(values)), key=values.__getitem__)
    return {"index":i,"value":values[i],"solver_status":"ENUMERATED","oracle":"DIRECT"}

def compare_rates(records):
    groups = {}
    for r in records:
        groups.setdefault((r["currency"],r["kind"]),[]).append(r)
    results = []
    examined = 0
    for (ccy, kind), rs in sorted(groups.items()):
        if len({r["source"] for r in rs}) < 2:
            continue
        pairs = []
        for i,j in pair_candidates(rs):
            buy,sell=rs[i],rs[j]
            d = Decimal(sell["bid"]) - Decimal(buy["ask"])
            pairs.append((d,buy,sell))
        if not pairs:continue
        examined += len(pairs)
        scale = max(0, max(-p[0].as_tuple().exponent for p in pairs))
        coeff = [int(p[0] * 10**scale) for p in pairs]
        choice = best_choice(coeff)
        if "index" not in choice:
            results.append(dict(currency=ccy,kind=kind,**choice))
            continue
        d,buy,sell = pairs[choice["index"]]
        results.append(dict(currency=ccy,kind=kind,buy=buy,sell=sell,
                            difference_per_unit=str(d),solver_status=choice["solver_status"],
                            oracle=choice["oracle"],
                            status="CONDITIONAL" if d>0 else "NO_POSITIVE_QUOTED_DIFFERENCE",
                            limitations=["not simultaneous executable quotes", "transfer/transaction costs and eligibility not verified",
                                         "no transaction performed"]))
    return {"comparisons":examined,"groups":len(results),"max_time_gap_seconds":MAX_QUOTE_GAP_SECONDS,
            "positive_groups":sum(r.get("status")=="CONDITIONAL" for r in results),"results":results}

def extract_text(meta, soup):
    if soup is None:
        return ""
    return compact(soup.get_text(" ", strip=True))

def evidence_snippet(t, pattern):
    m = re.search(pattern,t)
    return None if not m else {"text":m.group(0),"normalized_offset":m.start()}

def evaluate_rules(texts):
    a,b,c=(texts.get(x,"") for x in ("s05","s06","s07"))
    patterns = [
        ("amount_a",a,r"每[台臺]補助金額[:：]?(?:NT\$)?([0-9,]+)"),
        ("compatibility",a,r"除可申請退還減徵貨物稅外,?不得申請其他機關補助"),
        ("eligibility_a",a,r"能源效率分級標示[:：]?1級"),
        ("category_a",a,r"補助項目[:：]?冷氣[、,]冰箱"),
        ("quota",a,r"經費用罄將提前截止"),
        ("amount_b",b,r"退還(?:5百|500)元至(?:2千|2,000|2000)元"),
        ("eligibility_b",b,r"申請減徵貨物稅的電器不得銷售"),
        ("date_b",b,r"118年12月31日"),
        ("date_a",c,r"補助購買期間[:：]自112年1月1日起至115年12月31日止"),
        ("application_a",c,r"受理申請期間[:：]自112年2月1日起至116年1月31日止"),
        ("application_b",b,r"次日起6個月內提出申請"),
    ]
    ev={key:evidence_snippet(t,p) for key,t,p in patterns}
    if not all(ev.values()):
        return {"status":"UNKNOWN","missing":[k for k,v in ev.items() if not v],"evidence":ev}
    amount_a=int(re.search(r"([0-9,]+)$",ev["amount_a"]["text"]).group(1).replace(",",""))
    amount_b=2000  # upper bound, extracted from source wording 2千/2000, not a model-specific amount
    today=datetime.now(ZoneInfo("Asia/Taipei")).date()
    if not datetime(2023,1,1).date()<=today<=datetime(2026,12,31).date():
        return {"status":"STALE","evidence":ev,"as_of":str(today)}
    # Enumerate all subsets of two compatible public rules. Upper-bound goal only.
    sets=[((),0), (("s05",),amount_a), (("s06",),amount_b), (("s05","s06"),amount_a+amount_b)]
    choice=best_choice([v for _,v in sets])
    if "index" not in choice:
        return {"status":"UNKNOWN",**choice,"evidence":ev}
    picked,total=sets[choice["index"]]
    return {"status":"CONDITIONAL_COST_REDUCTION_BOUND","sources":list(picked),
            "as_of":str(today),"amounts_twd":[amount_a,amount_b],
            "maximum_combined_twd":total,"solver_status":choice["solver_status"],
            "oracle":choice["oracle"],"evidence":ev,
            "unknowns":["actual eligible product and tax tier","actual purchase and replacement evidence",
                        "remaining program budget and approval","purchase price and related costs"],
            "restrictions":["no resale","no other agency subsidy apart from specified tax refund","no actual claim made"],
            "interpretation":"Upper bound for an eligible genuine purchase, not net cash result."}

def run():
    OUT.mkdir(exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        fetched=list(pool.map(fetch,SOURCES.items()))
    records=[]; texts={}; metas=[]
    for meta,soup in fetched:
        metas.append(meta)
        if soup is None:
            continue
        try:
            if meta["layout"]=="text":
                texts[meta["id"]]=extract_text(meta,soup)
                meta["status"]="PARSED_TEXT"
            else:
                rows=quotes(meta,soup)
                if not rows:
                    raise ValueError("no quote rows parsed")
                records.extend(rows)
                meta.update(status="PARSED_QUOTES",rows=len(rows))
        except Exception as exc:
            meta.update(status="PARSE_FAILED",error=str(exc)[:400])
    result={"generated_at":now(),"scope":"bounded public observations; not execution",
            "sources":metas,"quotes":records,"rate_comparison":compare_rates(records),
            "rule_comparison":evaluate_rules(texts),
            "terms_comparison":evaluate_terms(texts, datetime.now(ZoneInfo("Asia/Taipei")).date(), best_choice)}
    (OUT/"result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    # Only public-source technical data; no account or private data.
    print("RESULT_JSON "+json.dumps(result,ensure_ascii=False,separators=(",",":")),flush=True)
    print("SUMMARY",json.dumps({"sources":[(m["id"],m["status"],m.get("rows")) for m in metas],
                              "comparisons":result["rate_comparison"]["comparisons"],
                              "positive_groups":result["rate_comparison"]["positive_groups"],
                              "rule_status":result["rule_comparison"]["status"],
                              "combined_bound":result["rule_comparison"].get("maximum_combined_twd")},ensure_ascii=False))
    if not records and result["rule_comparison"]["status"]=="UNKNOWN":
        sys.exit("No usable source results")

if __name__=="__main__":
    run()
