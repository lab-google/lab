"""Typed three-valued policy interpretation.
Evidence review remains a separate gate. Unresolved applicability is not permission.
"""
from fractions import Fraction as F

TRUE,FALSE,UNKNOWN="TRUE","FALSE","UNKNOWN"
def negate(v):return {TRUE:FALSE,FALSE:TRUE,UNKNOWN:UNKNOWN}[v]
def conjunction(values):
    values=list(values)
    return FALSE if FALSE in values else UNKNOWN if UNKNOWN in values else TRUE
def disjunction(values):
    values=list(values)
    return TRUE if TRUE in values else UNKNOWN if UNKNOWN in values else FALSE

def evaluate(expr,facts):
    if not isinstance(expr,dict):raise ValueError("expression")
    op=expr["op"]
    if op=="const":
        if type(expr["value"]) is not bool:raise ValueError("boolean required")
        return TRUE if expr["value"] else FALSE
    if op=="fact":
        value=facts.get(expr["name"])
        if value is None:return UNKNOWN
        if type(value) is not bool:raise ValueError("fact type")
        return TRUE if value else FALSE
    if op in ("and","or"):
        values=[evaluate(x,facts) for x in expr["args"]]
        return conjunction(values) if op=="and" else disjunction(values)
    if op=="not":return negate(evaluate(expr["arg"],facts))
    if op in ("le","lt","ge","gt","eq"):
        raw=facts.get(expr["name"])
        if raw is None:return UNKNOWN
        if isinstance(raw,(bool,float)):raise ValueError("exact numeric type required")
        x,y=F(raw),F(expr["value"])
        value={"le":x<=y,"lt":x<y,"ge":x>=y,"gt":x>y,"eq":x==y}[op]
        return TRUE if value else FALSE
    raise ValueError("unsupported predicate")

def assess(policies,action_id,facts):
    """Relevant scope must be explicit, and exceptions attach only to their own restriction.
    No inferred priority between independent policies. Unknown blocks strict execution.
    """
    traces=[];status=[]
    for p in policies:
        if action_id not in p["applies_to"]:continue
        if not p.get("evidence"):raise ValueError("missing policy evidence")
        active=evaluate(p["when"],facts)
        exception=disjunction(evaluate(x,facts) for x in p.get("exceptions",[]))
        effective=conjunction([active,negate(exception)])
        effect=p["effect"]
        if effect=="deny":decision=negate(effective)
        elif effect=="require":
            required=evaluate(p["predicate"],facts)
            decision=disjunction([negate(effective),required])
        else:raise ValueError("unknown policy effect")
        if not p.get("reviewed",False) and decision==TRUE:decision=UNKNOWN
        status.append(decision);traces.append({"id":p["id"],"status":decision,"applicability":effective})
    return {"status":conjunction(status),"traces":traces}
