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
    from core.twse_observations import company,company_code,company_identity,quote,quote_code,quote_identity,read,current_day,source_document,latest_observed_trade_day,snapshot_capture_date
    company_doc=source_document(c,report["stock_company"],"stock_company")
    stocks=source_document(c,report["stock"])
    if company_doc is None or stocks is None:
        return {"status":"FAILED","missing":"verified TWSE market and company snapshot receipts"}
    market_capture=snapshot_capture_date(c,stocks)
    directory_capture=snapshot_capture_date(c,company_doc)
    if market_capture is None or directory_capture is None:
        return {"status":"FAILED","missing":"timezone-bound capture dates for both TWSE snapshots","checks":[]}
    today=current_day()
    # Select the market day independently. An older directory must not shift
    # the requested scenario to an earlier day on which the join would work.
    market_cutoff=min(today,market_capture)
    directory_cutoff=min(today,directory_capture)
    bounds={"market_capture_date_taipei":str(market_capture),"directory_capture_date_taipei":str(directory_capture)}
    directory,directory_rejected=read(c,company_doc,company,company_identity,directory_cutoff,code_only=company_code)
    prices,price_rejected=read(c,stocks,quote,quote_identity,market_cutoff,code_only=quote_code)
    day=latest_observed_trade_day(c,stocks,market_cutoff)
    members={r[0]["code"]:r[1:] for r in directory if r[0]["directory_date"]==day}
    values=[]
    for row,sec,loc,raw in prices:
        code=row["code"]
        if row["trading_date"]!=day or code not in members:continue
        a,b=row["open"],row["close"]
        delta=b*(1-tax["rate"])-a
        values.append((code,a,b,delta,sec,loc,raw))
    if not values:return {"status":"FAILED","missing":"same trading-date company identity and completed prices",
                          **bounds,"trading_date":str(day) if day else None,"directory_rejections":directory_rejected}
    # Use all joined observations; symbolic fee budget and share count.
    # Only retrospective upper bound at two historical prices, ordinary tax case.
    # No assumption that these trades were executable or qualified for reduced tax.
    results=[]
    for offset in range(0,len(values),128):
        from core.decision import V,N,O,S,C,analyze,profit_ir
        subset=values[offset:offset+128];evs=[tax["evidence"]];options=[]
        for i,(code,a,b,delta,sec,loc,raw) in enumerate(subset):
            ms,ml,mr=members[code]
            evs.extend([evidence(c,stocks,loc,raw,sec),evidence(c,company_doc,ml,mr,ms)])
            options.append(O("and",O("eq",V("selection"),N(i)),O("le",S(a,V("shares")),N(10000)),
                O("eq",V("net"),O("sub",S(delta,V("shares")),V("cost")))))
        ir=profit_ir(variables={"selection":"int","shares":"int","cost":"real","net":"real"},constraints=[
            C(O("ge",V("shares"),N(1)),assumption="hypothetical positive integer shares"),
            C(O("ge",V("cost"),N(0)),assumption="actual costs not established"),
            C(O("or",*options),evs,"dated open-close quotes and conditional ordinary sale-tax reference; scenario principal 10000 TWD")],
            objective=V("net"),evidence=evs,scope="HISTORICAL",
            missing=["actual execution","trade eligibility","fee schedule","historical tax version and exceptions","settlement"])
        results.extend(analyze(c,run,"stock_tax_join",str(offset//128),ir)["checks"])
    return {"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in results) else "FAILED",
            **bounds,"exact_company_market_joins":len(values),"trading_date":day.isoformat(),
            "invalid_price_rows":sum(price_rejected.values()),"directory_rejections":directory_rejected,"checks":results,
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
