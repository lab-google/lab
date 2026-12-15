"""Exact finite distribution accounting. Never assumes missing probabilities.
A historical prize count is not an outcome probability.
"""
from fractions import Fraction as F

def evaluate(outcomes,price):
    price=F(price)
    if price<0 or not outcomes:raise ValueError("price/outcomes")
    vals=[]
    for o in outcomes:
        if not o.get("evidence"):raise ValueError("missing probability/prize evidence")
        p,g,c=(F(o[k]) for k in ("probability","payout","cost"))
        if min(p,g,c)<0 or p>1:raise ValueError("invalid outcome")
        vals.append((p,g-c-price))
    if sum((p for p,_ in vals),F(0))!=1:raise ValueError("probabilities must sum to one")
    mean=sum((p*x for p,x in vals),F(0))
    variance=sum((p*(x-mean)**2 for p,x in vals),F(0))
    loss=sum((p for p,x in vals if x<0),F(0))
    return {"expected_net":str(mean),"variance":str(variance),"loss_probability":str(loss),
            "minimum_net":str(min(x for p,x in vals if p>0)),"maximum_net":str(max(x for p,x in vals if p>0)),
            "classification":"RANDOM_OUTCOME","confirmed_profit":False}
