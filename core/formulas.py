"""Typed nonnegative monotone amount formulas, exact Python and SMT evaluation."""
from fractions import Fraction as F
import z3
from core.ir import q

def validate(node,depth=0):
    if depth>12 or not isinstance(node,dict):raise ValueError("formula")
    op=node.get("op")
    if op=="qty" and set(node)=={"op"}:return
    if op=="const" and set(node)=={"op","value"}:
        if isinstance(node["value"],(float,bool)) or not 0<=F(node["value"])<=10**18:raise ValueError("constant")
        return
    if op in ("add","min","max") and set(node)=={"op","args"}:
        if not isinstance(node["args"],list) or not 1<=len(node["args"])<=12:raise ValueError("arity")
        for a in node["args"]:validate(a,depth+1)
        return
    if op=="scale" and set(node)=={"op","factor","arg"}:
        if isinstance(node["factor"],(float,bool)) or not 0<=F(node["factor"])<=10**18:raise ValueError("factor")
        validate(node["arg"],depth+1);return
    if op in ("floor","ceil","half_up") and set(node)=={"op","arg","unit"}:
        if isinstance(node["unit"],(float,bool)) or not 0<F(node["unit"])<=10**18:raise ValueError("unit")
        validate(node["arg"],depth+1);return
    raise ValueError("unsupported formula")

def calc(n,x):
    op=n["op"]
    if op=="qty":return F(x)
    if op=="const":return F(n["value"])
    if op=="scale":return F(n["factor"])*calc(n["arg"],x)
    if op in ("add","min","max"):
        vals=[calc(a,x) for a in n["args"]]
        return {"add":sum,"min":min,"max":max}[op](vals)
    unit=F(n["unit"]);v=calc(n["arg"],x)/unit
    if op=="floor":return (v.numerator//v.denominator)*unit
    if op=="ceil":return (-(-v.numerator//v.denominator))*unit
    if op=="half_up":
        v+=F(1,2);return (v.numerator//v.denominator)*unit
    raise ValueError("unsupported formula")

def smt(n,x):
    op=n["op"]
    if op=="qty":return x
    if op=="const":return q(n["value"])
    if op=="scale":return q(n["factor"])*smt(n["arg"],x)
    if op in ("add","min","max"):
        vals=[smt(a,x) for a in n["args"]]
        if op=="add":return z3.Sum(vals)
        y=vals[0]
        for v in vals[1:]:y=z3.If(y<=v if op=="min" else y>=v,y,v)
        return y
    unit=q(n["unit"]);v=smt(n["arg"],x)/unit
    if op=="floor":return z3.ToInt(v)*unit
    if op=="ceil":return -z3.ToInt(-v)*unit
    if op=="half_up":return z3.ToInt(v+q(F(1,2)))*unit
    raise ValueError("unsupported formula")
