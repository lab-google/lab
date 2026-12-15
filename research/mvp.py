"""LAB v0.1: bounded, evidence-linked opportunity report. No transactions."""
import concurrent.futures as cf
import gzip
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

import requests
import z3

ROOT=Path("out")
BASE="https://pcc-api.openfun.app"
TODAY=lambda:datetime.now(ZoneInfo("Asia/Taipei")).date()
def dump(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
def read(path):
    try:return json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError):return {}
def get(url):
    if urlsplit(url).scheme!="https" or urlsplit(url).hostname!="pcc-api.openfun.app":
        raise ValueError("unexpected procurement host")
    with requests.get(url,timeout=(8,25),stream=True,headers={"User-Agent":"LAB public data research/0.4"},allow_redirects=False) as r:
        r.raise_for_status()
        data=bytearray()
        for chunk in r.iter_content(65536):
            data.extend(chunk)
            if len(data)>30_000_000:raise ValueError("response too large")
    raw=bytes(data);h=hashlib.sha256(raw).hexdigest()
    p=ROOT/"raw"/(h+".gz");p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(gzip.compress(raw,mtime=0))
    return json.loads(raw),h
def amount(x):
    try:
        v=Decimal(str(x).replace(",",""))
        return int(v) if v.is_finite() and v>0 and v==int(v) else None
    except (InvalidOperation,ValueError,OverflowError):return None
def brief(row):
    b=row.get("brief")
    if not isinstance(b,dict):return "",""
    return str(b.get("title") or b.get("name") or ""),str(b.get("type") or b.get("announcement_type") or "")
def procurement():
    dates=[TODAY()-timedelta(days=i) for i in range(1,8)]
    def day(d):
        url=BASE+"/api/listbydate?date="+d.strftime("%Y%m%d")
        try:
            obj,h=get(url);rows=obj["records"]
            if not isinstance(rows,list):raise ValueError("invalid records")
            return {"date":str(d),"url":url,"hash":h,"rows":len(rows)},rows
        except Exception as e:return {"date":str(d),"url":url,"error":str(e)[:180]},[]
    with cf.ThreadPoolExecutor(max_workers=4) as p:days=list(p.map(day,dates))
    sources=[m for m,rows in days]
    counts=Counter(); candidates={};awards={}
    for m,rows in days:
        for row in rows:
            if not isinstance(row,dict):continue
            title,kind=brief(row);counts[kind or "UNKNOWN"]+=1
            unit=str(row.get("unit_id") or "")
            key=(unit,str(row.get("job_number") or ""))
            if not all(key):continue
            val=amount(row.get("budget_amount"));award=amount(row.get("award_amount"))
            if award and "決標" in kind and "無法" not in kind:
                awards.setdefault((unit,title),{})[key]=award
            if not title or not re.search("招標|徵求|公開取得",kind) or re.search("決標|取消|撤銷|無法",kind):continue
            if not re.search("系統|軟體|網站|資訊|數位|程式|資料庫|平台|網頁",title):continue
            if not val:continue
            item=dict(title=title,kind=kind,unit=row.get("unit_name") or row.get("dept_name"),
                       job=key[1],budget_twd=val,notice_date=m["date"],source_hash=m["hash"],
                       url=row.get("url") or row.get("source_url"),detail_url=row.get("tender_api_url"),
                       status="NEEDS_OPEN_STATUS_AND_COST_REVIEW",profit_twd=None,
                       unknowns=["current bid deadline and eligibility","scope and actual delivery cost","bid competition","actual award amount"])
            candidates.setdefault(key,item)
    picks=sorted(candidates.values(),key=lambda x:x["budget_twd"],reverse=True)[:10]
    for item in picks:
        matched=[v for (unit,title),vs in awards.items() if title==item["title"] for v in vs.values()]
        # Identical titles across agencies are only rough observations, not comparable contracts.
        item["same_title_recent_award_observations"]=matched
        url=item.get("detail_url")
        if isinstance(url,str):
            try:
                parsed=urlsplit(url)
                if parsed.scheme=="http" and parsed.hostname=="pcc-api.openfun.app":
                    url="https://"+parsed.netloc+parsed.path+("?" + parsed.query if parsed.query else "")
                data,h=get(url);item["detail_hash"]=h
                item["detail_keys"]=list(data)[:20] if isinstance(data,dict) else []
            except Exception as e:item["detail_error"]=str(e)[:150]
    return dict(sources=sources,rows=sum(m.get("rows",0) for m in sources),types=dict(counts),
                candidate_count=len(candidates),ranking="IT-related tender notices with published budget, descending budget; not profit ranking",
                candidates=picks,confirmed=0,limitation="Seven-day scan; no historical cost model or verified open deadline")
def offers():
    import lab
    lab.OUT=ROOT/"bank"
    try:lab.run()
    except SystemExit:pass
    return read(lab.OUT/"result.json")
def select_offers(rows):
    known=[r for r in rows if r.get("status")=="CONDITIONAL" and isinstance(r.get("net_before_tax"),int)]
    if not known:return {"status":"NO_KNOWN_DIRECT_COST","selection":[]}
    opt=z3.Optimize();choices=[z3.Bool("offer_"+str(i)) for i in range(len(known))]
    # Existing adapter establishes all offers share one exclusive first-account group.
    opt.add(z3.Sum([z3.If(x,1,0) for x in choices])<=1)
    total=z3.Sum([z3.If(x,r["net_before_tax"],0) for x,r in zip(choices,known)])
    opt.maximize(total)
    if opt.check()!=z3.sat:return {"status":"UNKNOWN","selection":[]}
    m=opt.model();selected=[r["source"] for x,r in zip(choices,known) if z3.is_true(m.eval(x))]
    value=m.eval(total).as_long()
    assert value==max([0]+[r["net_before_tax"] for r in known])
    return {"status":"MODEL_MATCH","selection":selected,"direct_cost_surplus_before_tax":value,
            "confirmed_profit":None,"limitations":"conditional offer, eligibility, tax, payment and additional costs unverified"}
def collect():
    ROOT.mkdir(exist_ok=True)
    with cf.ThreadPoolExecutor(max_workers=2) as p:
        jobs={"procurement":p.submit(procurement),"bank":p.submit(offers)}
        results={}
        for k,f in jobs.items():
            try:results[k]=f.result()
            except Exception as e:results[k]={"status":"FAILED","error":str(e)[:200]}
    dump(ROOT/"opportunity_inputs.json",results)
def report():
    base=read(ROOT/"opportunity_inputs.json");p=base.get("procurement",{});bank=base.get("bank",{})
    terms=bank.get("terms_comparison",{});rules=bank.get("rule_comparison",{});fx=bank.get("rate_comparison",{})
    market=read(ROOT/"result.json");gov=read(ROOT/"government_discovery.json")
    venues=[]
    for v in market.get("venue_results",[]):
        d=v.get("all_observed_diagnostic",{});w=v.get("receipt_window_diagnostic",{})
        venues.append(dict(venue=v.get("venue"),books=v.get("book_count"),cycles=d.get("simple_cycles"),
                           gross_positive=d.get("gross_positive_cycles"),fresh_positive=w.get("gross_positive_cycles"),
                           best_gross_percent=d.get("best_gross_percent"),z3_statuses=[x.get("status") for x in d.get("checked",[])],
                           fee_rate=v.get("fee_rate"),confirmed=0,error=v.get("error")))
    result=dict(as_of=str(TODAY()),procurement=p,bank_offers=terms,bank_z3=select_offers(terms.get("offers",[])),
                subsidy=rules,fx=fx,crypto=venues,stock=market.get("stock_sources",{}),
                discovery={k:gov.get(k) for k in ("status","rows_scanned","unique_candidates","topic_counts")},
                confirmed_profit_count=0,scope="bounded screening; not universal discovery or validated transactions")
    dump(ROOT/"mvp_report.json",result)
    lines=["# LAB 商業機會研究 MVP "+str(TODAY()),"", "已驗證實際淨獲利：0。以下是候選及條件式分析。","",
           "## 政府標案","公告筆數："+str(p.get("rows"))+"；資訊類候選："+str(p.get("candidate_count")),""]
    for x in p.get("candidates",[]):lines.append("- "+str(x["title"])+"｜"+str(x["unit"])+"｜預算 NT$"+str(x["budget_twd"])+"｜案號 "+x["job"]+"｜實際利潤未知｜"+str(x.get("url") or ""))
    lines+=["","## 銀行回饋", "條件式活動："+str(terms.get("offer_count")),"Z3："+json.dumps(result["bank_z3"],ensure_ascii=False),"",
            "## 法規補助","狀態："+str(rules.get("status"))+"；合計減少支出上限 NT$"+str(rules.get("maximum_combined_twd"))+"，非獲利。",
            "","## 外匯","比較組合："+str(fx.get("comparisons"))+"；正價差組："+str(fx.get("positive_groups")),
            "","## 交易市場",json.dumps(venues,ensure_ascii=False),"","## 限制","標案成本、法律語義、跨機構優惠相容性及股票執行模型尚未完成；未知成本不得視為零。"]
    (ROOT/"mvp_report.md").write_text("\n".join(lines),encoding="utf-8")
    summary=dict(procurement={k:p.get(k) for k in ("rows","candidate_count","candidates","types")},
                 bank_offers=[{k:r.get(k) for k in ("source","status","amount","cost","net_before_tax","missing","opens_until")} for r in terms.get("offers",[])],
                 bank_z3=result["bank_z3"],subsidy={k:rules.get(k) for k in ("status","maximum_combined_twd","missing")},
                 fx={k:fx.get(k) for k in ("comparisons","positive_groups")},crypto=venues,
                 stock=market.get("stock_sources",{}).get("observations"),discovery=result["discovery"],confirmed=0)
    print("MVP_SUMMARY "+json.dumps(summary,ensure_ascii=False,separators=(",",":")),flush=True)
if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="report":report()
    else:collect()
