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
from core import diagnostic_receipt

def record(c,run,domain,name,solver,expected,ev,interpretation):
    result=solver.check()
    status=str(result).upper()
    outcome={"domain":domain,"name":name,"status":status,"expected":expected,"matched":status==expected,
             "evidence":ev,"scope":interpretation,"executable_profit":False}
    if result==z3.sat:outcome["witness"]=str(solver.model())
    if result==z3.unknown:outcome["reason"]=solver.reason_unknown()
    rid=diagnostic_receipt.identity(run,outcome)
    smt=solver.sexpr()
    try:receipt=diagnostic_receipt.envelope(c,run,outcome,smt)
    except ValueError:
        # One untraceable diagnostic must fail closed, not discard unrelated source work.
        status="UNKNOWN"
        outcome={**outcome,"status":status,"matched":False,"reason":"unverified_diagnostic_evidence"}
        outcome.pop("witness",None);receipt=None
    stored={**outcome,diagnostic_receipt.FIELD:receipt}
    c.execute("INSERT OR REPLACE INTO solver_results VALUES(?,?,?,?,?)",(rid,run,status,smt,canonical(stored)))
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
    original=c.execute("SELECT id FROM documents WHERE source_id='lottery' AND external_id='draws' AND system_to IS NULL").fetchone()
    doc=original[0] if original else None;checks=[]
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
    historical=False
    if valid==0 and report.get("commodity_historical",{}).get("status")=="OBSERVED":
        doc=latest(c,"commodity_historical")
        for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
            try:dt,crop,market,p,v=crop_values(json.loads(raw))
            except (ValueError,KeyError,TypeError,ZeroDivisionError):continue
            ev=evidence(c,doc,loc,raw,sec);valid+=1;historical=True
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
        from core.decision import V,N,O,S,C,analyze,profit_ir
        evs=[a[2],b[2]]
        ir=profit_ir(variables={"kg":"real","cost":"real"},constraints=[
            C(O("gt",V("kg"),N(0)),assumption="positive hypothetical quantity"),
            C(O("le",V("kg"),N(min(a[1],b[1]))),evs,"historical turnover ceiling, not actual market capacity"),
            C(O("ge",V("cost"),N(0)),assumption="unknown logistics, quality, taxes and costs")],
            objective=O("sub",S(spread,V("kg")),V("cost")),evidence=evs,scope="HISTORICAL",
            missing=["executable quotes","quality equivalence","actual capacity","logistics and cost"])
        checks.extend(analyze(c,run,"commodity",str(i),ir)["checks"])
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "FAILED","valid_rows":valid,"historical_third_party_only":historical,"comparable_groups":len(comparisons),"checks":checks,"missing":"current official data if historical fallback; executable quotes, quality matching, transport, tax and capacity"}

def bank(c,run):
    import lab
    from core.fx_quote_time import archive_quotes,pair_candidates,quote_instant,quote_inventory,MAX_QUOTE_GAP_SECONDS
    from pathlib import Path
    lab.OUT=Path("out/bank")
    records=[];texts={};docs={};errors={}
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        for meta,soup in pool.map(lab.fetch,lab.SOURCES.items()):
            sid=meta["id"];key="bank:"+sid
            source(c,key,meta["url"],"bank",meta["status"])
            if soup is None:errors[sid]=meta["status"];continue
            try:
                raw=Path(meta["snapshot"]).read_bytes()
                if meta["layout"]=="text":
                    from core.benefit_bounds import BENEFIT_SOURCES,benefit_text_archive
                    if sid in BENEFIT_SOURCES:
                        doc,text=benefit_text_archive(c,sid,raw,meta["sha256"])
                    else:
                        if digest(raw)!=meta["sha256"]:raise ValueError("text snapshot bytes changed")
                        doc,new=document(c,key,"snapshot",meta["sha256"],meta["sha256"],
                                        {"source_url":meta["url"],"source_time":None,"time_parser":None})
                        text=lab.extract_text(meta,soup)
                        if new:section(c,doc,"normalized_text",text)
                    texts[sid]=text
                else:
                    doc,parsed=archive_quotes(c,key,meta,raw)
                    records.extend(parsed)
                docs[sid]=doc
            except Exception as e:
                errors[sid]=type(e).__name__
                if meta["layout"]!="text":
                    source(c,key,meta["url"],"bank","PARSE_FAILED")
    fx=lab.compare_rates(records);checks=[]
    for row in fx["results"]:
        a,b=row["buy"],row["sell"];d=F(b["bid"])-F(a["ask"])
        gain=z3.Real("difference");s=z3.Solver();s.add(gain==q(d),gain>0)
        checks.append(record(c,run,"fx",row["currency"]+":"+row["kind"],s,"SAT" if d>0 else "UNSAT",[a["evidence_id"],b["evidence_id"]],"quoted difference only; time, transfer and transaction costs unverified"))
    from core.bank_adapter import rendered_terms,parse_offer
    from pathlib import Path
    candidates={sid:lab.SOURCES[sid][1] for sid in ("s09","s10","s11","s12") if len(texts.get(sid,""))<150 or "活動期間" not in texts.get(sid,"")}
    rendered=rendered_terms(candidates,Path("out/bank/rendered"))
    for sid,r in rendered.items():
        key="bank:"+sid
        source(c,key,r["url"],"bank")
        doc,new=document(c,key,"rendered",r["sha256"],r["sha256"],{"method":r["method"]})
        texts[sid]=lab.compact(r["text"]);docs[sid]=doc
        if new:section(c,doc,"normalized_text",texts[sid])
    today=datetime.now(ZoneInfo("Asia/Taipei")).date()
    term=lab.evaluate_terms(texts,today,lab.best_choice)
    offer_checks=[];eligible=[]
    for row in term["offers"]:
        if row.get("status")!="CONDITIONAL":continue
        sid=row["source"];doc=docs[sid];text=texts[sid]
        evs=row["evidence"]
        if not all(text[e["offset"]:e["offset"]+len(e["span"])]==e["span"] for e in evs.values()):continue
        sec=c.execute("SELECT id FROM document_sections WHERE document_id=? AND locator='normalized_text'",(doc,)).fetchone()
        ev=evidence(c,doc,"normalized_text",canonical(evs),sec[0] if sec else None)
        eligible.append((row,ev))
    # A source-specific strict parser can fail while a narrower clause is still useful.
    # Preserve partial scope and unknown cost instead of manufacturing a complete offer.
    existing={r["source"] for r,_ in eligible}
    partial=[]
    for sid in ("s09","s10","s11","s12"):
        if sid in existing or sid not in docs:continue
        row=parse_offer(texts.get(sid,""),today)
        if row["status"]!="PARTIAL":continue
        text=texts[sid];doc=docs[sid]
        if not all(text[x["start"]:x["end"]]==x["text"] for x in row["spans"].values()):continue
        sec=c.execute("SELECT id FROM document_sections WHERE document_id=? AND locator='normalized_text'",(doc,)).fetchone()
        ev=partial_rule(c,doc,sec[0] if sec else None,"normalized_text","bank_offer",row,["one_time","mutually_exclusive","unknown_cost"])
        partial.append((row,ev))
        eligible.append(({"source":sid,"amount":row["amount"],"net_before_tax":None},ev))
    if eligible:
        picks=[z3.Bool("offer_"+str(i)) for i in range(len(eligible))]
        s=z3.Solver();s.add(z3.Sum([z3.If(x,1,0) for x in picks])<=1,z3.Sum([z3.If(x,1,0) for x in picks])>=2)
        offer_checks.append(record(c,run,"bank","shared_first_account_limit",s,"UNSAT",[ev for _,ev in eligible],"published mutually exclusive first-account benefits; personal eligibility unknown"))
        known=[(r,ev) for r,ev in eligible if r.get("net_before_tax") is not None]
        if known:
            flags=[z3.Bool("known_"+str(i)) for i in range(len(known))]
            s=z3.Solver();s.add(z3.Sum([z3.If(x,1,0) for x in flags])<=1,z3.Sum([z3.If(x,r["net_before_tax"],0) for x,(r,_) in zip(flags,known)])>0)
            offer_checks.append(record(c,run,"bank","positive_direct_cost_bound",s,"SAT" if max(r["net_before_tax"] for r,_ in known)>0 else "UNSAT",[ev for _,ev in known],"conditional direct-cost comparison; no confirmed net profit"))
    # Z3 consumes actual bid/ask rates and chooses the two source records itself.
    # This is a relaxed gross quoted-price model, not executable cash profit.
    grouped=defaultdict(list)
    for row in records:grouped[(row["currency"],row["kind"])].append(row)
    joint=[]
    for (currency,kind),rs in grouped.items():
        if len({r["source"] for r in rs})<2:continue
        buy,sell=z3.Ints("buy sell");quantity,gross=z3.Reals("quantity gross")
        s=z3.Solver();s.add(quantity>0,quantity<=100000)
        pairs=pair_candidates(rs)
        if not pairs:continue
        options=[];selected=set()
        for i,j in pairs:
            a,b=rs[i],rs[j]
            selected.update((i,j))
            options.append(z3.And(buy==i,sell==j,quantity*q(F(a["ask"]))<=10000,gross==quantity*q(F(b["bid"])-F(a["ask"]))))
        s.add(z3.Or(*options),gross>0)
        expected="SAT" if any(F(rs[j]["bid"])>F(rs[i]["ask"]) for i,j in pairs) else "UNSAT"
        joint.append(record(c,run,"fx_joint",currency+":"+kind,s,expected,
            [rs[i]["evidence_id"] for i in sorted(selected)],"same-day bank-published quotes within the configured gap; not simultaneous execution; transfer and fees unknown"))
    subsidy=lab.evaluate_rules(texts)
    benefits={"status":"FAILED","missing":"complete actual subsidy conditions and costs"}
    if subsidy.get("status")=="CONDITIONAL_COST_REDUCTION_BOUND" and all(k in docs for k in ("s05","s06","s07")):
        # Only the cost reduction bound and explicit compatibility are modeled.
        from core.benefit_bounds import verified_benefit_text
        evs=[]
        for sid in ("s05","s06","s07"):
            doc,txt=docs[sid],texts.get(sid)
            sec=verified_benefit_text(c,sid,doc,txt)
            if sec:evs.append(evidence(c,doc,"normalized_text",txt,sec))
        if len(evs)==3:
            a,b=subsidy["amounts_twd"];x,y=z3.Bools("subsidy tax_reduction")
            total=z3.Int("upper_bound")
            s=z3.Solver();s.add(total==z3.If(x,a,0)+z3.If(y,b,0),total>a+b)
            z=record(c,run,"government_benefits","combined_upper_bound",s,"UNSAT",evs,"genuine eligible purchase cost-reduction upper bound; no cash profit")
            benefits={"status":"PARTIAL_Z3" if z["matched"] else "FAILED","checks":[z],"missing":"actual purchase price, eligibility, available program budget and payment"}
    if not benefits.get("checks"):
        from core.benefit_bounds import subsidy_window
        fallback=subsidy_window(c,run,texts,docs,record,today)
        if fallback["status"]!="SOURCE_UNAVAILABLE":benefits=fallback
    from core.domain_actions import fx_actions
    fx_ids=fx_actions(c,records)
    return {"fx_action_ids":fx_ids,"government_benefits":benefits,"fx":{"status":"DIAGNOSTIC_Z3" if checks and joint and all(x["matched"] for x in checks+joint) else "INVENTORY_ONLY" if records and not fx["comparisons"] else "FAILED",
            "quotes":len(records),"dated_quotes":sum(quote_instant(r.get("source_time")) is not None for r in records),
            "max_time_gap_seconds":MAX_QUOTE_GAP_SECONDS,"comparisons":fx["comparisons"],"checks":checks+joint,
            "single_source_reference":quote_inventory(c,run,records,record)},
            "bank":{"status":"PARTIAL_Z3" if offer_checks and all(x["matched"] for x in offer_checks) else "FAILED","offers_parsed":len(eligible),"partial_offers":len(partial),"rendered_pages":len(rendered),"checks":offer_checks,"missing":"complete actual qualifying costs, eligibility, settlement and tax"},"source_errors":errors}

def stock(c,run,source_report):
    from core.twse_observations import evaluate,evaluate_turnover
    out=evaluate(c,run,source_report,record,latest)
    out["turnover_scope_reference"]=evaluate_turnover(c,run,source_report,record,latest)
    return out


def procurement(c,run):
    from research.mvp import BASE,TODAY,get,brief,amount
    from datetime import timedelta
    import time
    from pathlib import Path
    import gzip
    checks=[];rows_seen=0;usable=0;errors=[]
    # One bounded day at a time; no retry against an explicit rate limit.
    for delta in range(1,4):
        day=TODAY()-timedelta(days=delta)
        url=BASE+"/api/listbydate?date="+day.strftime("%Y%m%d")
        key="procurement:"+str(day)
        try:
            data,h=get(url);rows=data["records"]
            if not isinstance(rows,list):raise ValueError("records")
            source(c,key,url,"procurement")
            doc,new=document(c,key,"notices",h,h,{"count":len(rows)})
            rows_seen+=len(rows)
            for i,row in enumerate(rows):
                if not isinstance(row,dict):continue
                title,kind=brief(row);budget=amount(row.get("budget_amount"))
                if not budget or not title or not re.search("招標|公開取得",kind) or re.search("決標|撤銷|取消|無法",kind):continue
                usable+=1
                if new:section(c,doc,str(i),canonical(row))
                if len(checks)>=12:continue
                sec=c.execute("SELECT id,text FROM document_sections WHERE document_id=? AND locator=?",(doc,str(i))).fetchone()
                if not sec:continue
                ev=evidence(c,doc,str(i),sec[1],sec[0])
                from core.decision import V,N,O,C,analyze,profit_ir
                constraints=[C(O("ge",V("revenue"),N(0)),assumption="nonnegative hypothetical payment"),
                    C(O("le",V("revenue"),N(budget)),[ev],"scenario bounded by announced budget, not guaranteed award"),
                    C(O("ge",V("cost"),N(0)),assumption="actual delivery costs unknown and unbounded")]
                ir=profit_ir(variables={"revenue":"real","cost":"real"},constraints=constraints,objective=O("sub",V("revenue"),V("cost")),evidence=[ev],scope="CONDITIONAL",missing=["award","eligibility","actual delivery cost","payment terms"])
                checks.extend(analyze(c,run,"procurement",key+":"+str(i),ir)["checks"])
            time.sleep(1)
        except Exception as exc:
            status=getattr(getattr(exc,"response",None),"status_code",None)
            errors.append({"date":str(day),"type":type(exc).__name__,"http_status":status})
            source(c,key,url,"procurement","FAILED")
            if status in (403,429):break
    return {"status":"PARTIAL_Z3" if checks and all(x["matched"] for x in checks) else "FAILED","rows":rows_seen,"budget_rows":usable,"checks":checks,"errors":errors,"missing":"official detail, verified open deadline, award eligibility, delivery cost, actual payment"}

def explicit_terms(c,run,domain,source_key,pattern,predicates):
    doc=latest(c,source_key)
    source_status=c.execute("SELECT status FROM sources WHERE id=?",(source_key,)).fetchone()
    if not doc or not source_status or source_status[0]!="FETCHED":return {"status":"FAILED","missing":"fresh source"}
    row=c.execute("SELECT id,text FROM document_sections WHERE document_id=? AND locator='body'",(doc,)).fetchone()
    if not row:return {"status":"FAILED","missing":"source text"}
    sec,text=row;match=re.search(pattern,text)
    if not match:return {"status":"FAILED","missing":"exact clause not found"}
    body={"domain":domain,"span":{"start":match.start(),"end":match.end(),"text":match.group()},"predicates":predicates,"status":"UNKNOWN"}
    ev=partial_rule(c,doc,sec,"body",domain,body,predicates)
    allowed=z3.Bool("authorized_claim")
    facts=[z3.Bool(x) for x in predicates]
    checks=[]
    for name,fact in zip(predicates,facts):
        s=z3.Solver();s.add(z3.Implies(allowed,z3.Not(fact)),allowed,fact)
        checks.append(record(c,run,domain,name,s,"UNSAT",[ev],"narrow explicit published restriction; no affirmative eligibility"))
    return {"status":"PARTIAL_Z3" if all(x["matched"] for x in checks) else "FAILED","checks":checks,"missing":"full contract and current qualification, exact costs and all exceptions"}

def futures(c,run,report):
    from core.taifex_observations import evaluate,evaluate_option_pairs,as_of_day
    from core.taifex_public_costs import evaluate as evaluate_costs
    cutoff=as_of_day()
    history=evaluate(c,run,report,record,latest,as_of=cutoff)
    history["dated_option_pairs"]=evaluate_option_pairs(c,run,report,record,latest,as_of=cutoff)
    history["published_cost_inputs"]=evaluate_costs(c,run,report,record,latest)
    from core.taifex_contract_links import evaluate as evaluate_links
    history["dated_margin_reference"]=evaluate_links(c,run,report,history["published_cost_inputs"],record,latest,as_of=cutoff)
    return history


def deposit(c,run,report,*,as_of=None):
    from core.cbc_term_deposits import capture_day_iso,validated_snapshot as validated_cbc
    from core.deposit_source import validated_html_snapshot,today as taipei_today
    keys=[k for k in ("bank_deposit","bank_deposit_en","bank_deposit_dated","bank_deposit_cbc") if report.get(k,{}).get("status")=="OBSERVED"]
    if not keys:return {"status":"FAILED","missing":"deposit quote rows in language and dated official versions"}
    today=(as_of or taipei_today()).isoformat()
    candidates={};observed_dates=set();unverified=[];post_capture=0
    for key in keys:
        if key=="bank_deposit_cbc":
            snapshot=validated_cbc(c,report[key])
            archived=(snapshot[0],snapshot[2]) if snapshot else None
        else:
            archived=validated_html_snapshot(c,key,report[key])
        if archived is None:
            unverified.append(key);continue
        d,rows=archived
        stored=c.execute("SELECT fetched_at FROM documents WHERE id=?",(d,)).fetchone()
        captured=capture_day_iso(stored[0]) if stored else None
        if captured is None:
            unverified.append(key);continue
        for sec,loc,raw,row in rows:
            if row.get("kind") not in ("demand","savings"):continue
            quoted=row.get("quoted_date")
            if not quoted:continue
            if quoted>captured:
                post_capture+=1;continue
            if quoted>today:continue
            observed_dates.add(quoted)
            bank=row.get("bank_code","004")
            if len(bank)==7 and bank.endswith("0000"):bank=bank[:3]
            identity=(bank,row["kind"],row.get("rate_mode","unspecified"),quoted)
            candidates.setdefault(identity,[]).append((key,d,sec,loc,raw,row))
    checks=[];conflicts=[]
    latest_date=max(observed_dates,default=None)
    for kind,items in candidates.items():
        if kind[-1]!=latest_date:continue
        if len({i[5]["annual_rate"] for i in items})!=1:
            conflicts.append(kind);continue
        key,doc,sec,loc,raw,row=items[0]
        rate=F(row["annual_rate"])
        ev=evidence(c,doc,loc,raw,sec)
        from core.decision import V,N,O,S,C,analyze,profit_ir
        ir=profit_ir(variables={"principal":"real","cost":"real"},constraints=[
            C(O("eq",V("principal"),N(10000)),assumption="illustrative 10000 TWD principal"),
            C(O("ge",V("cost"),N(0)),assumption="unknown withholding and charges")],
            objective=O("sub",S(rate,V("principal")),V("cost")),evidence=[ev],scope="CONDITIONAL" if latest_date==today else "HISTORICAL",
            missing=["actual deposit eligibility","interest convention","future rate","tax and fees"])
        checks.extend(analyze(c,run,"bank_deposit",":".join(kind),ir)["checks"])
    return {"status":"PARTIAL_Z3" if checks and not conflicts and all(x["matched"] for x in checks) else "FAILED","checks":checks,"sources":[key for key in keys if key not in unverified],"unverified_sources":unverified,"post_capture_rows_excluded":post_capture,"conflicts":conflicts,"quoted_date":latest_date,"current_date":today,"freshness":"TODAY" if latest_date==today else "HISTORICAL","missing":"actual account eligibility, daily interest convention, future rate, fees and tax"}

def card_notice(c,run):
    doc=latest(c,"credit_notice")
    st=c.execute("SELECT status FROM sources WHERE id='credit_notice'").fetchone()
    if not doc or not st or st[0]!="FETCHED":return {"status":"FAILED","missing":"current issuer notice"}
    row=c.execute("SELECT id,text FROM document_sections WHERE document_id=? AND locator='body'",(doc,)).fetchone()
    if not row:return {"status":"FAILED","missing":"issuer notice text"}
    sec,text=row
    # General non-reward policy only; do not infer exception treatment for specific cards.
    compact=re.sub(r"\s+","",text)
    dm=re.search(r"公告日期[：:]?(\d{4})年(\d{1,2})月(\d{1,2})日",compact)
    clause=re.search(r"上述項目皆不提供玉山epoint、現金回饋",compact,re.I)
    exclusions={"cash_advance":r"各類預借現金","electronic_payment_topup":r"電子支付儲值[（(]含自動儲值[）)]儲值金"}
    if not dm or not clause or "一般消費項目不包含" not in compact:return {"status":"FAILED","missing":"dated exclusion policy"}
    found={k:re.search(v,compact) for k,v in exclusions.items()}
    if not all(found.values()):return {"status":"FAILED","missing":"exact excluded categories"}
    from datetime import date
    announced=date(*map(int,dm.groups()))
    if announced>datetime.now(ZoneInfo("Asia/Taipei")).date():return {"status":"FAILED","missing":"future notice"}
    # Store original source section and exact normalized spans, never treat missing
    # card-specific exception as permission or as proof of no exception.
    body={"normalized_spans":{k:m.group() for k,m in found.items()},"scope":clause.group(),"published":str(announced),"status":"UNKNOWN"}
    ev=partial_rule(c,doc,sec,"body","credit_general_reward_exclusion",body,list(found))
    checks=[]
    for k in found:
        excluded=z3.Bool(k);reward=z3.Real("general_reward")
        s=z3.Solver();s.add(reward>=0,z3.Implies(excluded,reward==0),excluded,reward>0)
        checks.append(record(c,run,"credit_card",k,s,"UNSAT",[ev],"issuer general reward policy only; card-specific exceptions and full terms still unknown"))
    return {"status":"PARTIAL_Z3" if all(x["matched"] for x in checks) else "FAILED","checks":checks,"missing":"full current card-specific terms, qualification, exclusions and costs"}

def audit(c,run,report):
    fresh_laws=all(report.get(k,{}).get("status")=="IMPORTED" for k in ("law","order"))
    cached_laws=all(c.execute("SELECT 1 FROM laws WHERE kind=? AND status=\'LISTED\' LIMIT 1",(k,)).fetchone() for k in ("law","order"))
    result=corpus(c,run,fresh_laws or cached_laws)
    result["statutory_source_freshness"]={"status":"FRESH" if fresh_laws else ("CACHED_UNVERIFIED" if cached_laws else "FAILED"),"scope":"cached previously ingested articles may be used only for historical/conditional analysis"}
    from core.gazette_calendar import evaluate as gazette_calendar
    try:gazette=gazette_calendar(c,run,report,record)
    except (ValueError,KeyError,TypeError) as e:gazette={"status":"FAILED","error":type(e).__name__}
    result["gazette_publication_calendar"]=gazette
    from core.ndc_rules import evaluate as ndc_coverage
    result["ndc_administrative_rule_coverage"]=ndc_coverage(c,run,report,record)
    from core.local_ordinance import evaluate as local_ordinance
    try:local=local_ordinance(c,run,report,record)
    except (ValueError,KeyError,TypeError) as e:local={"status":"FAILED","error":type(e).__name__}
    result["local_ordinance"]=local
    from core.vat_threshold import evaluate as vat_threshold
    try:vat=vat_threshold(c,run,report,record)
    except (ValueError,KeyError,TypeError) as e:vat={"status":"FAILED","error":type(e).__name__}
    result["vat_threshold"]=vat
    for k in ("invoice","sports","lottery_eligibility"):
        if k in result:result[k]["freshness_verified"]=fresh_laws
    from core.invoice_draw import PRIOR_KEY,evaluate as invoice_draw
    result["invoice"]["official_draw_table"]=invoice_draw(c,run,report,record)
    result["invoice"]["official_prior_draw_table"]=invoice_draw(c,run,report,record,key=PRIOR_KEY)
    from core.invoice_cloud import evaluate as invoice_cloud
    result["invoice"]["cloud_million_prize"]=invoice_cloud(c,run,report,record)
    result["lottery_draws"]=lottery(c,run,report.get("lottery",{}).get("observations",[]))
    result["commodity"]=commodity(c,run,report)
    from core.agri_trace import evaluate as agri_trace
    try:trace=agri_trace(c,run,report,latest,record)
    except (ValueError,KeyError,TypeError) as e:trace={"status":"FAILED","error":type(e).__name__}
    result["commodity"]["official_trace_observations"]=trace
    result["commerce"]=report.get("commerce",{"status":"FAILED","missing":"retail product observations"})
    result["stock"]=stock(c,run,report.get("stock",{}))
    try:
        data=bank(c,run);result.update(data)
    except Exception as e:
        result["bank"]={"status":"FAILED","error":type(e).__name__};result["fx"]={"status":"FAILED","error":type(e).__name__}
    try:result["procurement"]=procurement(c,run)
    except Exception as e:result["procurement"]={"status":"FAILED","error":type(e).__name__}
    from core.official_procurement import evaluate as official_procurement
    try:official=official_procurement(c,run,report,latest)
    except (ValueError,KeyError,TypeError) as e:official={"status":"FAILED","error":type(e).__name__,"missing":"official notice schema or data"}
    result["procurement"]["official_agency_source"]=official
    if result["procurement"]["status"]=="FAILED" and official["status"] in ("PARTIAL_Z3","INVENTORY_ONLY"):
        result["procurement"]={"status":official["status"],"official_agency_source":official,"legacy_source_failure":result["procurement"],"missing":"nationwide coverage, official full tender terms, verified eligibility, costs and award"}
    from core.sme_award_pairs import evaluate as sme_award_pairs
    try:pairs=sme_award_pairs(c,run,report,latest,record)
    except (ValueError,KeyError,TypeError) as e:pairs={"status":"FAILED","error":type(e).__name__}
    result["procurement"]["sme_award_pairs"]=pairs
    from core.procurement_history import evaluate as historical_procurement
    try:history=historical_procurement(c,run,report,latest,record)
    except (ValueError,KeyError,TypeError) as e:history={"status":"FAILED","error":type(e).__name__,"missing":"official historical schema or data"}
    result["procurement"]["historical_award_source"]=history
    result["procurement"]["live_status"]=result["procurement"]["status"]
    if result["procurement"]["status"] in ("FAILED","INVENTORY_ONLY") and (history["status"]=="DIAGNOSTIC_Z3" or official.get("historical_status")=="DIAGNOSTIC_Z3"):
        result["procurement"]["status"]="DIAGNOSTIC_Z3"
        result["procurement"]["missing"]="live nationwide tender data, full qualification, real costs and payment; historical analysis is not an active tender"
    result["points"]=explicit_terms(c,run,"points","points_terms",r"不得轉讓於任何人，且兌換人不得要求本公司將積點折換現金或其他非回饋項目之給付",["transfer_to_another_person","cash_redemption_request"])
    result["payment"]=explicit_terms(c,run,"payment","payment_law",r"對於以信用卡儲值之款項，限供代理收付實質交易款項使用，不得進\s*行國內外小額匯兌、提領、借貸款項及繳納信用卡帳款",["credit_funded_withdrawal","credit_funded_remittance","credit_funded_lending","credit_funded_card_payment"])
    result["credit_card"]=card_notice(c,run)
    result["bank_deposit"]=deposit(c,run,report)
    from core.cbc_term_deposits import evaluate as cbc_term_deposits
    result["bank_deposit"]["cbc_term_reference"]=cbc_term_deposits(c,run,report,record,latest)
    from core.cbc_term_changes import compare_with_archive as cbc_term_changes
    result["bank_deposit"]["cbc_term_changes"]=cbc_term_changes(c,run,report,record)
    from core.campaign import compute as campaign
    alternative=campaign(c,run,report,record,latest,partial_rule)
    result["bank_alternative"]=alternative
    if result.get("bank",{}).get("status")=="FAILED" and alternative["status"]=="PARTIAL_Z3":
        result["bank"]={"status":"PARTIAL_Z3","legacy_source_failure":result["bank"],"alternative":"Richart published consumption reward","checks":alternative["checks"],"missing":"broader bank activity coverage, actual qualification and conditions"}
    result["futures"]=futures(c,run,report)
    from core.legal_numeric import store_caps,evaluate_caps
    from core.cross_source import stock_tax,invoice_face_values
    fresh_laws=all(report.get(k,{}).get("status")=="IMPORTED" for k in ("law","order"))
    if fresh_laws or cached_laws:
        result["legal_numeric_inventory"]=store_caps(c,run)
        result["legal_numeric"]=evaluate_caps(c,run,record)
        result["stock_tax_join"]=stock_tax(c,run,report,record,latest)
        result["invoice_schedule"]=invoice_face_values(c,run,record)
        for key in ("legal_numeric","stock_tax_join","invoice_schedule"):
            result[key]["freshness_verified"]=fresh_laws
    else:
        for k in ("legal_numeric","stock_tax_join","invoice_schedule"):
            result[k]={"status":"FAILED","missing":"fresh statutory corpus"}
    result.setdefault("government_benefits",{"status":"FAILED","missing":"complete eligibility, current benefit funding, cost and repayment rules"})
    markets=report.get("markets",{})
    for venue in ("max","bitopro"):
        m=markets.get(venue,{})
        usable=any(x.get("status") in ("SAT","UNSAT") for x in m.get("checks",[]) if not x.get("strict"))
        result["market_"+venue]={"status":"PARTIAL_Z3" if usable else "FAILED","rules":m.get("rules",0),"stored_rules_loaded":m.get("stored_rules_loaded",0),"checks":m.get("checks",[]),"missing":"complete fees, lot precision, applicable law, bank cash settlement and synchronous prices"}
    # No domain is certified completely usable by the partial diagnostic models.
    statuses={k:v.get("status","INVENTORY_ONLY") for k,v in result.items() if isinstance(v,dict) and k not in ("source_errors","legal_numeric_inventory","statutory_source_freshness","bank_alternative")}
    result["acceptance"]={"domain_status":statuses,"fully_usable_domains":sum(v=="FULL_Z3" for v in statuses.values()),"partial_or_diagnostic_domains":sum(v in ("PARTIAL_Z3","DIAGNOSTIC_Z3") for v in statuses.values()),"failed_domains":sum(v=="FAILED" for v in statuses.values()),"criterion":"actual evidence-linked solver check plus complete decision-relevant terms required; partial models are not acceptance"}
    task(c,run,"z3_input_acceptance","INCOMPLETE",result["acceptance"])
    return result
