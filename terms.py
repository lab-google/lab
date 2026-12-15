"""Bounded evaluation of public offer terms; never executes transactions."""
import re
from datetime import date
from itertools import combinations

SOURCES = {
    "s08": ("CampaignIndex","https://www.rakuten-bank.com.tw/portal/campaign/overview","text"),
    "s09": ("CampaignA","https://www.rakuten-bank.com.tw/portal/campaign/SOGO","text"),
    "s10": ("CampaignB","https://www.rakuten-bank.com.tw/portal/campaign/mgm","text"),
    "s11": ("CampaignC","https://www.rakuten-bank.com.tw/portal/campaign/koboplus","text"),
    "s12": ("CampaignD","https://www.rakuten-bank.com.tw/portal/campaign/panda","text"),
}

D = r"20\d{2}/\d{1,2}/\d{1,2}"
SEP = r"[~～\-－至]"
N = r"[0-9,]+"

def parse_date(s):
    return date(*map(int,s.split("/")))

def evidence(t,p):
    m=re.search(p,t,re.I)
    return None if m is None else {"span":m.group(0),"offset":m.start(),"groups":list(m.groups())}

def number(ev):
    return int(ev["groups"][0].replace(",",""))

def evaluate(texts, today, solve):
    patterns={
        "s09": {
            "period":r"活動期間[:：]("+D+")"+SEP+"("+D+")",
            "amount":r"新戶禮NT\$("+N+")",
            "task":r"不限金額成功付款1次",
            "unique":r"不得與其他樂天國際銀行新戶活動併用",
            "payout":r"("+D+")"+SEP+"("+D+")首次成功開戶.{0,160}?("+D+").{0,100}?("+D+").{0,12}?前回饋",
            "cash":r"(?:NTD[0-9,]+現金好禮|現金回饋)",
            "first":r"首次成功開立樂天帳戶",
            "code":r"推薦序號【SOGO】",
            "exclusion":r"成功付款次數不包含「儲值」、「提領」",
            "account":r"帳戶異常或失效",
        },
        "s10": {
            "period":r"活動期間[:：]("+D+")"+SEP+"("+D+")",
            "amount":r"新戶可獲得新[臺台]幣("+N+")元回饋金",
            "referrer":r"推薦人可獲得新[臺台]幣("+N+")元交友獎勵金",
            "task":r"不限金額成功付款一次",
            "unique":r"不得與其他樂天國際銀行新戶活動併用",
            "cash":r"回饋至邀請人和受邀人之本行存款帳戶",
            "first":r"首次成功開戶",
            "exclusion":r"成功付款次數不包含「儲值」、「提領」",
            "account":r"皆須持有本行有效存款帳戶",
        },
        "s11": {
            "period":r"活動期間[:：]("+D+")"+SEP+"("+D+")",
            "amount":r"愛讀書獎勵金新[臺台]幣("+N+")元",
            "task":r"成功扣款([0-9]+)次",
            "cost":r"KoboPlus暢讀計畫[:：]新[臺台]幣("+N+")元",
            "cost_alt":r"KoboPlus暢聽計畫[:：]新[臺台]幣("+N+")元",
            "unique":r"每人僅能輸入一次推薦序號",
            "cash":r"回饋金將依活動時程匯入得獎者於本行之存款帳戶",
            "first":r"首次成功開立樂天帳戶",
            "code":r"推薦序號【KOBOPLUS】",
            "email":r"電子郵件信箱需與Kobo帳戶相同",
            "trial":r"([0-9]+)天試用期",
            "account":r"存款帳戶不得為警示戶或已銷戶",
            "payout":r"(2026/10/1)"+SEP+r"(2026/12/31)(2026/10/1)"+SEP+r"(2027/3/31)(2027/4/30)",
        },
        "s12": {
            "period":r"活動期間[:：]("+D+")"+SEP+"("+D+")",
            "amount":r"新[臺台]幣("+N+")元現金回饋",
            "task":r"不限金額成功付款1次",
            "unique":r"不得與其他樂天國際銀行新戶活動併用",
            "cash":r"回饋金將依回饋時間匯入得獎者於本行之存款帳戶",
            "first":r"首次成功開戶",
            "code":r"推薦序號填入「PANDA」",
            "exclusion":r"成功付款次數不包含「儲值」、「提領」",
            "account":r"存款帳戶不得為警示戶或已銷戶",
            "gift_exclusion":r"不得要求更換或轉售或將贈獎商品兌換為現金",
        },
    }
    rows=[]
    for sid, rules in patterns.items():
        t=texts.get(sid,"")
        ev={k:evidence(t,p) for k,p in rules.items()}
        missing=[k for k,v in ev.items() if not v]
        row={"source":sid,"evidence":ev,"missing":missing}
        if missing:
            row["status"]="UNKNOWN"
            rows.append(row)
            continue
        start,end=map(parse_date,ev["period"]["groups"])
        if not start<=today<=end:
            row["status"]="OUTSIDE_PERIOD"
            rows.append(row)
            continue
        amount=number(ev["amount"])
        row.update(status="CONDITIONAL",amount=amount,opens_until=str(end),exclusive_group="issuer:first_account",
                   max_uses=1,cost=None,net_before_tax=None,
                   unknowns=["individual eligibility","actual fees/tax","future approval and payment"],
                   required_steps=["genuine first account","complete published conditions","retain valid account"])
        if sid=="s11":
            count=number(ev["task"])
            monthly=min(number(ev["cost"]),number(ev["cost_alt"]))
            row.update(cost=count*monthly,net_before_tax=amount-count*monthly,paid_subscriptions=count,
                       unit_cost=monthly,payment_deadline="2027-03-31",payout_deadline="2027-04-30",
                       trial_days=number(ev["trial"]))
        else:
            row["break_even_cost_before_tax"]=amount
            row["unknowns"].append("actual qualifying payment amount")
        if sid=="s10":
            row["separate_referrer_amount"]=number(ev["referrer"])
            row["unknowns"].append("real eligible referrer required; do not combine two persons' amounts")
        rows.append(row)
    eligible=[r for r in rows if r["status"]=="CONDITIONAL"]
    # At most one first-account offer. Unknown cost is NOT imputed as zero.
    # Gross ranking and fully specified direct-cost ranking are separate.
    options=[((),0)]+[((r["source"],),r["amount"]) for r in eligible]
    c=solve([v for _,v in options])
    known=[r for r in eligible if r["net_before_tax"] is not None]
    opts=[((),0)]+[((r["source"],),r["net_before_tax"]) for r in known]
    k=solve([v for _,v in opts])
    return {"as_of":str(today),"status":"CONDITIONAL" if eligible else "UNKNOWN",
            "offer_count":len(eligible),"offers":rows,"gross_options":len(options),
            "gross_selection":None if "index" not in c else {"sources":options[c["index"]][0],"amount":c["value"],"oracle":c["oracle"]},
            "known_direct_cost_selection":None if "index" not in k else {"sources":opts[k["index"]][0],"amount":k["value"],"oracle":k["oracle"]},
            "limitations":["source-specific adapters; not autonomous semantic discovery",
                           "one issuer; no cross-issuer claims combined",
                           "unknown fees, tax, account approval and future receipt not certified"]}
