"""Evidence-linked Z3 input acceptance. Diagnostic models never count as executable profit."""
import json,re
from collections import defaultdict,Counter
from fractions import Fraction as F
from datetime import datetime
from zoneinfo import ZoneInfo
import z3
from bs4 import BeautifulSoup
from core.db import canonical,digest,now,source,document,section,evidence,task
from core.ir import q,exact

def record(c,run,domain,name,solver,expected,ev,interpretation):
    result=solver.check()
    status=str(result).upper()
    outcome={"domain":domain,"name":name,"status":status,"expected":expected,"matched":status==expected,
             "evidence":ev,"scope":interpretation,"executable_profit":False}
    if result==z3.sat:outcome["witness"]=str(solver.model())
    if result==z3.unknown:outcome["reason"]=solver.reason_unknown()
    rid=digest([run,domain,name])
    c.execute("INSERT OR REPLACE INTO solver_results VALUES(?,?,?,?,?)",(rid,run,status,solver.sexpr(),canonical(outcome)))
    return outcome

def partial_rule(c,doc,sec,locator,domain,body,checks):
    sid=c.execute("SELECT source_id FROM documents WHERE id=?",(doc,)).fetchone()[0]
    ev=evidence(c,doc,locator,canonical(body),sec)
    rid=digest([doc,sec,domain,body])
    if not c.execute("SELECT 1 FROM rules WHERE id=?",(rid,)).fetchone():
        c.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,?,?)",(rid,sid,ev,"partial_policy",canonical(body),"UNKNOWN",now(),None,None,None))
        c.execute("INSERT INTO rule_conditions(rule_id,predicate,status) VALUES(?,?,?)",(rid,"full applicability, exceptions and external facts","UNKNOWN"))
        c.execute("INSERT INTO rule_restrictions(rule_id,kind,value) VALUES(?,?,?)",(rid,domain,canonical(checks)))
    return ev

def corpus(c,run,available):
    """Scan all current listed articles for candidate clauses; compile only reviewed templates."""
    report={}; flags=Counter(); per_kind=Counter()
    for kind,text in c.execute("""SELECT l.kind,s.text FROM laws l JOIN law_articles a ON a.document_id=l.latest_document_id
      JOIN document_sections s ON s.id=a.section_id WHERE l.status='LISTED'"""):
        per_kind[kind]+=1
        if re.search(r"不得|不予|禁止|不適用",text):flags["prohibition_candidates"]+=1
        if re.search(r"但書|但[，、]|但有|不在此限|除.{0,50}外",text):flags["exception_candidates"]+=1
        if re.search(r"新[臺台]幣|百分之|[0-9]+元",text):flags["numeric_candidates"]+=1
        if re.search(r"第[一二三四五六七八九十百千0-9]+條|準用",text):flags["reference_candidates"]+=1
    # Explicit narrow article adapters. Missing or changed wording fails closed.
    rules=[
      ("invoice","統一發票給獎辦法","11",[
        ("nonpositive_amount",r"無金額，或金額載明為零或負數者"),
        ("void",r"已註明作廢者"),
        ("expired",r"逾規定領獎期限未經領取獎金者")]),
      ("sports","運動彩券發行條例","13",[
        ("minor",r"不得銷售運動彩券或支付獎金予未成年人")]),
      ("lottery_eligibility","公益彩券發行條例",None,[
        ("under_18",r"不得發售公益彩券或支付獎金予未滿十八歲者")]),
    ]
    for domain,law,no,patterns in rules:
        if not available:
            report[domain]={"status":"FAILED","missing":"current statutory corpus unavailable"};continue
        rows=c.execute("""SELECT l.latest_document_id,a.section_id,a.article_no,s.text FROM laws l
        JOIN law_articles a ON a.document_id=l.latest_document_id JOIN document_sections s ON s.id=a.section_id
        WHERE l.name=? AND l.status='LISTED'""",(law,)).fetchall()
        found=[]
        for doc,sec,article,text in rows:
            if no and not re.fullmatch(r"第\s*"+no+r"\s*條",article):continue
            spans=[(key,re.search(pattern,text)) for key,pattern in patterns]
            if not all(m for _,m in spans):continue
            if domain=="invoice" and "不適用本辦法給獎" not in text:continue
            body={"law":law,"article":article,"spans":[{"predicate":key,"start":m.start(),"end":m.end(),"text":m.group()} for key,m in spans],"meaning":"necessary conditions only","status":"UNKNOWN"}
            ev=partial_rule(c,doc,sec,article,domain,body,[k for k,_ in spans])
            eligible=z3.Bool("eligible")
            facts={key:z3.Bool(key) for key,_ in spans}
            assertions=[z3.Implies(eligible,z3.Not(v)) for v in facts.values()]
            for key,v in facts.items():
                s=z3.Solver();s.add(*assertions,eligible,v)
                found.append(record(c,run,domain,article+":"+key,s,"UNSAT",[ev],"statutory exclusion; no positive entitlement proven"))
            s=z3.Solver();s.add(*assertions,eligible,*[z3.Not(v) for v in facts.values()])
            found.append(record(c,run,domain,article+":consistency",s,"SAT",[ev],"absence of these exclusions alone is insufficient"))
        report[domain]={"status":"PARTIAL_Z3" if found and all(x["matched"] for x in found) else "FAILED","checks":found,"missing":"complete eligibility, amount, dates, exceptions and all applicable rules"}
    report["coverage"]={"articles_scanned":sum(per_kind.values()),"by_kind":dict(per_kind),"keyword_candidates_not_compiled":dict(flags),"limitation":"keyword matches are not formalized law"}
    return report

def latest(c,key):
    row=c.execute("SELECT id FROM documents WHERE source_id=? AND system_to IS NULL ORDER BY fetched_at DESC LIMIT 1",(key,)).fetchone()
    return row[0] if row else None

def lottery(c,run,observations):
    doc=latest(c,"lottery");checks=[]
    if not doc:return {"status":"FAILED","missing":"draw data"}
    for row in observations:
        locator=row["game"]+":"+row["issue"]
        sec=c.execute("SELECT id,text FROM document_sections WHERE document_id=? AND locator=?",(doc,locator)).fetchone()
        if not sec:continue
        ev=evidence(c,doc,locator,sec[1],sec[0])
        values=[int(t["winning_tickets"])*int(t["award_per_ticket"]) for t in row["tiers"]]
        payout=z3.Int("payout");s=z3.Solver();s.add(payout==z3.Sum(values),payout!=int(row["awarded_before_tax"]))
        checks.append(record(c,run,"lottery",locator,s,"UNSAT",[ev],"historical payout arithmetic only, not expected return"))
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "FAILED","checks":checks,"missing":"official probability/prize schedule, variable pool and carryover rules, costs and tax"}

def crop_parse(raw):
    soup=BeautifulSoup(raw,"html.parser");header=None;rows=[]
    for tr in soup.select("tr"):
        cells=[x.get_text(" ",strip=True) for x in tr.find_all(["th","td"],recursive=False)]
        if {"交易日期","作物代號","市場代號"}.issubset(cells):header=cells;continue
        if header and len(cells)==len(header):rows.append(dict(zip(header,cells)))
    return rows

def crop_values(row):
    def get(*keys):
        for key in keys:
            if row.get(key) is not None and str(row[key]).strip():return str(row[key]).strip()
        raise ValueError("missing field")
    dt=get("交易日期","TransDate");crop=get("作物代號","CropCode");market=get("市場代號","MarketCode")
    if not re.fullmatch(r"\d{2,4}[./-]\d{1,2}[./-]\d{1,2}",dt):raise ValueError("date")
    price=F(get("平均價","平均價(元_公斤)","平均價(元/公斤)","Avg_Price").replace(",",""))
    qty=F(get("交易量","交易量(公斤)","交易量_公斤","Trans_Quantity").replace(",",""))
    if min(price,qty)<=0:raise ValueError("nonpositive")
    return dt,crop,market,price,qty

def commodity(c,run,report):
    groups=defaultdict(dict);valid=0
    for key in ("commodity","commodity_csv","commodity_page"):
        if report.get(key,{}).get("status")!="OBSERVED":continue
        doc=latest(c,key)
        for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
            try:dt,crop,market,p,v=crop_values(json.loads(raw))
            except (ValueError,KeyError,TypeError,ZeroDivisionError):continue
            ev=evidence(c,doc,loc,raw,sec);valid+=1
            # Do not combine conflicting duplicate observations into a fake price.
            g=groups[(dt,crop)]
            if market not in g:g[market]=(p,v,ev)
            elif g[market] and g[market][:2]!=(p,v):g[market]=None
    comparisons=[]
    for group,markets in groups.items():
        markets={k:v for k,v in markets.items() if v is not None}
        if len(markets)<2:continue
        lo=min(markets,key=lambda k:markets[k][0]);hi=max(markets,key=lambda k:markets[k][0])
        a,b=markets[lo],markets[hi]
        if lo==hi:continue
        comparisons.append((b[0]-a[0],group,a,b))
    checks=[]
    for i,(spread,group,a,b) in enumerate(sorted(comparisons,key=lambda x:x[0],reverse=True)[:10]):
        kg=z3.Real("kg");difference=z3.Real("historical_difference")
        s=z3.Solver();s.add(kg==1,difference==kg*q(b[0]-a[0]),difference>0)
        checks.append(record(c,run,"commodity",str(i),s,"SAT" if spread>0 else "UNSAT",[a[2],b[2]],"historical same-date exact-code average price difference; not executable bids or asks"))
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "FAILED","valid_rows":valid,"comparable_groups":len(comparisons),"checks":checks,"missing":"executable quotes, quality matching, transport, tax and capacity"}

def bank(c,run):
    import lab
    from pathlib import Path
    lab.OUT=Path("out/bank")
    records=[];texts={};docs={};errors={}
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        for meta,soup in pool.map(lab.fetch,lab.SOURCES.items()):
            sid=meta["id"];key="bank:"+sid
            source(c,key,meta["url"],"bank",meta["status"])
            if soup is None:errors[sid]=meta["status"];continue
            raw=Path(meta["snapshot"]).read_bytes()
            doc,new=document(c,key,"snapshot",meta["sha256"],meta["sha256"],{"source_time":meta.get("source_time")})
            docs[sid]=doc
            try:
                if meta["layout"]=="text":
                    text=lab.extract_text(meta,soup);texts[sid]=text
                    if new:section(c,doc,"normalized_text",text)
                else:
                    parsed=lab.quotes(meta,soup)
                    if not parsed:raise ValueError("no quotes")
                    for x in parsed:
                        loc=x["currency"]+":"+x["kind"]
                        if new:section(c,doc,loc,canonical(x))
                        sec=c.execute("SELECT id FROM document_sections WHERE document_id=? AND locator=?",(doc,loc)).fetchone()
                        x["evidence_id"]=evidence(c,doc,loc,canonical(x),sec[0] if sec else None)
                    records.extend(parsed)
            except Exception as e:errors[sid]=type(e).__name__
    fx=lab.compare_rates(records);checks=[]
    for row in fx["results"]:
        a,b=row["buy"],row["sell"];d=F(b["bid"])-F(a["ask"])
        gain=z3.Real("difference");s=z3.Solver();s.add(gain==q(d),gain>0)
        checks.append(record(c,run,"fx",row["currency"]+":"+row["kind"],s,"SAT" if d>0 else "UNSAT",[a["evidence_id"],b["evidence_id"]],"quoted difference only; time, transfer and transaction costs unverified"))
    term=lab.evaluate_terms(texts,datetime.now(ZoneInfo("Asia/Taipei")).date(),lab.best_choice)
    offer_checks=[];eligible=[]
    for row in term["offers"]:
        if row.get("status")!="CONDITIONAL":continue
        sid=row["source"];doc=docs[sid];text=texts[sid]
        evs=row["evidence"]
        if not all(text[e["offset"]:e["offset"]+len(e["span"])]==e["span"] for e in evs.values()):continue
        sec=c.execute("SELECT id FROM document_sections WHERE document_id=? AND locator='normalized_text'",(doc,)).fetchone()
        ev=evidence(c,doc,"normalized_text",canonical(evs),sec[0] if sec else None)
        eligible.append((row,ev))
    if eligible:
        picks=[z3.Bool("offer_"+str(i)) for i in range(len(eligible))]
        s=z3.Solver();s.add(z3.Sum([z3.If(x,1,0) for x in picks])<=1,z3.Sum([z3.If(x,1,0) for x in picks])>=2)
        offer_checks.append(record(c,run,"bank","shared_first_account_limit",s,"UNSAT",[ev for _,ev in eligible],"published mutually exclusive first-account benefits; personal eligibility unknown"))
        known=[(r,ev) for r,ev in eligible if r.get("net_before_tax") is not None]
        if known:
            flags=[z3.Bool("known_"+str(i)) for i in range(len(known))]
            s=z3.Solver();s.add(z3.Sum([z3.If(x,1,0) for x in flags])<=1,z3.Sum([z3.If(x,r["net_before_tax"],0) for x,(r,_) in zip(flags,known)])>0)
            offer_checks.append(record(c,run,"bank","positive_direct_cost_bound",s,"SAT" if max(r["net_before_tax"] for r,_ in known)>0 else "UNSAT",[ev for _,ev in known],"conditional direct-cost comparison; no confirmed net profit"))
    return {"fx":{"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "FAILED","quotes":len(records),"comparisons":fx["comparisons"],"checks":checks},
            "bank":{"status":"PARTIAL_Z3" if offer_checks and all(x["matched"] for x in offer_checks) else "FAILED","offers_parsed":len(eligible),"checks":offer_checks,"missing":"complete actual qualifying costs, eligibility, settlement and tax"},"source_errors":errors}

def stock(c,run,source_report):
    if source_report.get("status")!="OBSERVED":return {"status":"FAILED","missing":"stock rows"}
    doc=latest(c,"stock");valid=bad=0;sample=[]
    for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
        try:
            row=json.loads(raw)
            a,b,h,l=[F(str(row[k]).replace(",","")) for k in ("OpeningPrice","ClosingPrice","HighestPrice","LowestPrice")]
            if min(a,b,h,l)<=0 or not l<=a<=h or not l<=b<=h:raise ValueError("OHLC")
        except (ValueError,KeyError,TypeError,ZeroDivisionError):bad+=1;continue
        valid+=1
        if len(sample)<20:sample.append((sec,loc,raw,a,b,h,l))
    checks=[]
    for sec,loc,raw,a,b,h,l in sample:
        ev=evidence(c,doc,loc,raw,sec);opening,closing=z3.Reals("open close");s=z3.Solver()
        s.add(opening==q(a),closing==q(b),z3.Or(opening<q(l),opening>q(h),closing<q(l),closing>q(h)))
        checks.append(record(c,run,"stock",loc,s,"UNSAT",[ev],"OHLC consistency only; no trade or return model"))
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "FAILED","valid_rows":valid,"rejected_rows":bad,"checks":checks,"missing":"executable order prices, trading rules, fees, settlement, corporate actions"}

def audit(c,run,report):
    result=corpus(c,run,all(report.get(k,{}).get("status")=="IMPORTED" for k in ("law","order")))
    result["lottery_draws"]=lottery(c,run,report.get("lottery",{}).get("observations",[]))
    result["commodity"]=commodity(c,run,report)
    result["stock"]=stock(c,run,report.get("stock",{}))
    try:
        data=bank(c,run);result.update(data)
    except Exception as e:
        result["bank"]={"status":"FAILED","error":type(e).__name__};result["fx"]={"status":"FAILED","error":type(e).__name__}
    for key in ("procurement","government_benefits","credit_card","payment","points","futures"):
        result[key]={"status":"FAILED","missing":"complete domain-specific source-to-constraint adapter not implemented"}
    # No domain is certified completely usable by the partial diagnostic models.
    statuses={k:v.get("status","INVENTORY_ONLY") for k,v in result.items() if isinstance(v,dict) and k!="source_errors"}
    result["acceptance"]={"domain_status":statuses,"fully_usable_domains":0,"partial_or_diagnostic_domains":sum(v in ("PARTIAL_Z3","DIAGNOSTIC_Z3") for v in statuses.values()),"failed_domains":sum(v=="FAILED" for v in statuses.values()),"criterion":"actual evidence-linked solver check plus complete decision-relevant terms required; partial models are not acceptance"}
    task(c,run,"z3_input_acceptance","INCOMPLETE",result["acceptance"])
    return result
