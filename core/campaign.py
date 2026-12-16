"""Source-grounded consumption benefit constraints. Not cash-profit or advice."""
import re
from datetime import date,datetime
from fractions import Fraction as F
from zoneinfo import ZoneInfo
import z3
from core.db import evidence
from core.ir import q

def parse_richart(text,today):
    compact=re.sub(r"\s+","",text)
    D=r"20\d{2}年\d{1,2}月\d{1,2}日"
    patterns={
        "age_and_new_account":r"本活動限18歲[~～至]26歲用戶[^。]{0,250}尚未申辦Richart數位存款帳戶[^。]{0,150}始符合活動資格",
        "payment":r"使用RichartMastercard簽帳金融卡[^。]{0,150}於LINEPay綁定消費[^。]{0,30}始符合活動資格",
        "bonus":r"加碼權益([0-9]+(?:\.[0-9]+)?)%[，,]每人每期加碼回饋上限([0-9,]+)元",
        "total_quota":r"活動期間最高每人享最高([0-9,]+)元現金回饋[，,]每期回饋人數限量([0-9,]+)名",
        "dates":r"消費日於("+D+r")至("+D+r")[，,]且商店請款入帳日於("+D+r")前",
        "rounding":r"以消費金額乘以回饋比率[，,]四捨五入計算至整數位",
        "approval":r"本活動各符合回饋資格名單依照台新銀行審核或公告為準",
        "active_card":r"參加者於活動獎項發放前[，,]需持台新銀行有效RichartMastercard簽帳金融卡",
        "truthfulness":r"參加者應保證所有填寫或提出之資料均為真實且正確",
    }
    found={k:re.search(p,compact) for k,p in patterns.items()}
    if not all(found.values()):return {"status":"FAILED","missing":[k for k,v in found.items() if not v]}
    def dt(s):
        return date(*map(int,re.findall(r"\d+",s)))
    start,end,posted=map(dt,found["dates"].groups())
    if not start<=today<=end or posted<end:return {"status":"FAILED","missing":["active period"]}
    rate=F(found["bonus"].group(1))/100;cap=int(found["bonus"].group(2).replace(",",""))
    total,quota=[int(x.replace(",","")) for x in found["total_quota"].groups()]
    if not 0<rate<1 or not 0<cap<=total or quota<=0:raise ValueError("invalid terms")
    aggregate = list(re.finditer(
        r"當期符合條件之消費金額合併後[，,]以消費金額乘以回饋比率[，,]四捨五入計算至整數位", compact))
    unique = all(len(list(re.finditer(p, compact))) == 1 for p in patterns.values())
    span = None
    if len(aggregate) == 1 and unique:
        m = aggregate[0]
        span = {"start": m.start(), "end": m.end(), "text": m.group()}
    return {"status":"PARTIAL","aggregate_span":span,"rate":str(rate),"period_cap":cap,"total_reported_cap":total,"quota":quota,
            "start":str(start),"end":str(end),"posting_deadline":str(posted),
            "spans":{k:{"start":m.start(),"end":m.end(),"text":m.group()} for k,m in found.items()},
            "applicability":"UNKNOWN","cost_scope":"ordinary consumption; no positive cash profit implied"}

def compute(c,run,report,record,latest,partial_rule):
    if report.get("bank_richart",{}).get("status")!="FETCHED_ENTRY_ONLY":
        return {"status":"FAILED","missing":"fresh official campaign terms"}
    doc=latest(c,"bank_richart")
    row=c.execute("SELECT id,text FROM document_sections WHERE document_id=? AND locator='body'",(doc,)).fetchone()
    if not row:return {"status":"FAILED","missing":"campaign text"}
    sec,text=row;obj=parse_richart(text,datetime.now(ZoneInfo("Asia/Taipei")).date())
    if obj["status"]!="PARTIAL":return obj
    compact=re.sub(r"\s+","",text)
    assert all(compact[v["start"]:v["end"]]==v["text"] for v in obj["spans"].values())
    ev=partial_rule(c,doc,sec,"body","bank_consumption_bonus",obj,["eligible","genuine_purchase","account_active","quota_available","period_cap"])
    # Symbolic actual purchase amount; award is zero unless all external conditions hold.
    # Model the incremental bonus alone, not base rewards, deposits, or other products.
    spend=z3.Int("ordinary_spend_twd");rounded=z3.Int("rounded_bonus");bonus=z3.Int("bonus_twd")
    eligible,valid_payment,active,quota,posted=z3.Bools("eligible valid_payment active_card quota_available posted_on_time")
    qualified=z3.And(eligible,valid_payment,active,quota,posted)
    rate=F(obj["rate"]);cap=obj["period_cap"]
    nominal=q(rate)*spend
    base=[spend>=0,rounded>=0,2*rounded<=2*nominal+1,2*rounded>2*nominal-1,
          bonus==z3.If(qualified,z3.If(rounded<=cap,rounded,cap),0)]
    checks=[]
    for name,test,expected in (
        ("period_cap",bonus>cap,"UNSAT"),
        ("missing_quota",z3.And(z3.Not(quota),bonus>0),"UNSAT"),
        ("ineligible",z3.And(z3.Not(eligible),bonus>0),"UNSAT"),
        ("no_valid_payment",z3.And(z3.Not(valid_payment),bonus>0),"UNSAT"),
        ("ordinary_consumption_bound",bonus>spend,"UNSAT"),
        ("conditional_calculation",z3.And(qualified,spend==1000),"SAT"),
    ):
        s=z3.Solver();s.add(*base,test)
        checks.append(record(c,run,"bank_richart",name,s,expected,[ev],"consumption bonus subject to published eligibility, quota, posting and genuine payment; no guaranteed profit"))
    from core.campaign_ir import inspect
    aggregate = {"status": "UNSUPPORTED", "reason": "missing or ambiguous period aggregation"}
    if obj.get("aggregate_span"):
        try:
            aggregate = inspect(c, run, obj, ev)
        except ValueError as error:
            return {"status": "FAILED", "missing": str(error), "checks": checks}
    from core.domain_actions import campaign_action
    aid=campaign_action(c,ev,obj)
    return {"status":"PARTIAL_Z3" if all(x["matched"] for x in checks) else "FAILED","checks":checks,"action_ids":[aid],
            "aggregate_bonus":aggregate,"source_rule_count":1,"missing":"individual approval, current quota availability, full underlying card/account terms and tax"}
