"""Real cross-source historical scenario. No real trades or recommendations."""
import json
from fractions import Fraction as F
import z3
from core.db import evidence
from core.ir import q
from core.legal_numeric import tax_rule,invoice_schedule

def stock_tax(c,run,report,record,latest):
    tax=tax_rule(c)
    if not tax or any(report.get(k,{}).get("status")!="OBSERVED" for k in ("stock","stock_company")):
        return {"status":"FAILED","missing":"fresh tax text, company directory and market rows"}
    company=latest(c,"stock_company");stocks=latest(c,"stock")
    members={}
    for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(company,)):
        row=json.loads(raw);code=str(row.get("公司代號") or row.get("CompanyCode") or "")
        if code:members[code]=(sec,loc,raw)
    values=[];ignored=0
    for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(stocks,)):
        row=json.loads(raw);code=str(row.get("Code") or row.get("證券代號") or "")
        if code not in members:continue
        try:
            a,b=[F(str(row[k]).replace(",","")) for k in ("OpeningPrice","ClosingPrice")]
            if min(a,b)<=0:raise ValueError()
        except (ValueError,KeyError,TypeError,ZeroDivisionError):ignored+=1;continue
        delta=b*(1-tax["rate"])-a
        values.append((code,a,b,delta,sec,loc,raw))
    if not values:return {"status":"FAILED","missing":"no exact code joins"}
    # Use all joined observations; symbolic fee budget and share count.
    # Only retrospective upper bound at two historical prices, ordinary tax case.
    # No assumption that these trades were executable or qualified for reduced tax.
    results=[]
    for offset in range(0,len(values),128):
        subset=values[offset:offset+128];sel=z3.Int("stock");shares=z3.Int("shares")
        cost=z3.Real("other_cost");net=z3.Real("net")
        s=z3.Solver();s.set(timeout=10000)
        s.add(shares>=1,cost>=0,net>0)
        options=[];evs=[tax["evidence"]]
        for i,(code,a,b,delta,sec,loc,raw) in enumerate(subset):
            ms,ml,mr=members[code]
            evs.extend([evidence(c,stocks,loc,raw,sec),evidence(c,company,ml,mr,ms)])
            options.append(z3.And(sel==i,shares*q(a)<=10000,net==shares*q(delta)-cost))
        s.add(z3.Or(*options))
        expected="SAT" if any(a<=10000 and d>0 for _,a,_,d,*_ in subset) else "UNSAT"
        results.append(record(c,run,"stock_tax_join",str(offset//128),s,expected,evs,
           "historical open-close ordinary tax scenario, other costs nonnegative but unknown, no executable return"))
    return {"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in results) else "FAILED",
            "exact_company_market_joins":len(values),"invalid_price_rows":ignored,"checks":results,
            "missing":"actual execution, trade eligibility, fee schedule, tax exceptions, settlement and other costs"}

def invoice_face_values(c,run,record):
    rows=invoice_schedule(c)
    if not rows:return {"status":"FAILED","missing":"source-linked prize schedule"}
    s=z3.Solver();tier=z3.Int("tier");award=z3.Int("face_value")
    s.add(z3.Or(*[z3.And(tier==i,award==r["amount"]) for i,r in enumerate(rows)]))
    # This is an exact schedule lookup validity query; not probability or entitlement.
    s.add(award<0)
    test=record(c,run,"invoice_schedule","nonnegative_face_value",s,"UNSAT",[r["evidence"] for r in rows],"statutory face values, no claim eligibility or prediction")
    return {"status":"PARTIAL_Z3" if test["matched"] else "FAILED","tiers":len(rows),"checks":[test],
            "missing":"complete draw, claim eligibility, withholding, timing and anti-abuse restrictions"}
