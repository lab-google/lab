"""Compile source-backed exchange terms into a bounded fee and lot-size scenario.
Account funding, fee currency, rounding and settlement remain explicit unknowns.
"""
import json
from fractions import Fraction as F
from core.db import source,document,section,evidence,digest,canonical
from core.domain_actions import save

def metadata_evidence(c,venue,label,meta):
    if not meta or meta.get("status")!="PARSED" or not meta.get("sha256"):return None
    sid="market_terms:"+venue+":"+label
    source(c,sid,meta["url"],"market","FETCHED")
    body={k:v for k,v in meta.items() if k in ("evidence","fee_rate","withdrawal_fee","min_withdrawal","records")}
    doc,new=document(c,sid,label,body,meta["sha256"])
    text=canonical(body)
    sec=section(c,doc,"structured_terms",text) if new else c.execute("SELECT id FROM document_sections WHERE document_id=? AND locator='structured_terms'",(doc,)).fetchone()[0]
    return evidence(c,doc,"structured_terms",text,sec)

def size_rules(venue,md,price):
    # Published limit-order quantities, not universal market order minima.
    field="base_unit_precision" if venue=="max" else "amountPrecision"
    digits=md.get(field)
    if isinstance(digits,bool) or digits is None:raise ValueError("missing lot precision")
    digits=int(digits)
    if not 0<=digits<=18:raise ValueError("precision")
    lot=F(1,10**digits)
    minimum=md.get("min_base_amount") if venue=="max" else md.get("minLimitBaseAmount")
    if minimum is None:raise ValueError("minimum order unknown")
    minimum=F(str(minimum))
    if minimum<0:raise ValueError("minimum")
    quote=md.get("min_quote_amount") if venue=="max" else None
    quote_min=F(str(quote)) if quote is not None else F(0)
    if quote_min<0:raise ValueError("quote minimum")
    return lot,max(lot,minimum,quote_min/price)

def compile_books(c,venue,books,fee,fee_meta,withdraw_meta):
    fee_ev=next((metadata_evidence(c,venue,"fee",m) for m in fee_meta if m.get("status")=="PARSED"),None)
    wd_ev=metadata_evidence(c,venue,"withdrawal",withdraw_meta)
    if fee is None or fee_ev is None:return {"action_ids":[],"fee_terms":False,"withdrawal_terms":bool(wd_ev),"missing":"verified fee schedule"}
    fee=F(fee);ids=[];rejected=0;missing=[]
    for b,doc,book_ev in books:
        for side in ("buy","sell"):
            try:
                price,cap=b["ask"] if side=="buy" else b["bid"]
                price,cap=F(price),F(cap)
                lot,minimum=size_rules(venue,b["metadata"],price)
                if cap<minimum:raise ValueError("book below minimum")
                base=venue+":fee:"+b["base"];quote=venue+":fee:"+b["quote"]
                src,dst,inp,out=(quote,base,price,1-fee) if side=="buy" else (base,quote,F(1),price*(1-fee))
                payload={"domain":"crypto_fee_scenario","evidence":[book_ev,fee_ev],
                    "inputs":{src:str(inp)},"outputs":{dst:str(out)},
                    "minimum":str(minimum),"maximum":str(cap),"lot":str(lot),
                    "limit":{"id":digest([book_ev,side,"fee"]),"max_uses":1,"max_volume":str(cap)},
                    "opens":0,"closes":0,
                    "requires":["fee_output_deduction_mode","order_execution_and_quote_synchrony","actual_order_rounding","account_eligibility","tax_and_settlement_verified"],
                    "reviewed":False,"costs_known":False,"exceptions_resolved":False,"validity_known":False}
                ids.append(save(c,book_ev,"fee_"+side,payload))
            except (ValueError,TypeError,KeyError,ZeroDivisionError):
                rejected+=1
    # Withdrawal has a distinct terminal resource and cannot invent a deposit.
    # Its min and fee are stored, but no action is activated until debit convention is documented.
    if wd_ev is None:missing.append("verified withdrawal terms")
    missing.extend(["fee currency and rounding","bank funding and withdrawal debit convention","account eligibility and settlement"])
    return {"action_ids":ids,"fee_terms":True,"withdrawal_terms":bool(wd_ev),"rejected_orders":rejected,
            "missing":missing,"scope":"published minimum/lot and top book under explicit output fee deduction assumption"}
