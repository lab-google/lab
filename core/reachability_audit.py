"""Explain the current action graph without inventing transfers or legal permissions."""
from collections import Counter
from fractions import Fraction
from core.planner import input_keys,output_keys,amount,qualification,reachability

def diagnose(actions,cash,groups,policies=(),facts=None,policy_facts=None):
    facts=facts or {}
    domain=groups.get("domain_groups",{})
    origins=groups.get("source_groups",{})
    def group(a):return domain.get(a.id,a.domain)
    status={a.id:qualification(a,facts,policies,policy_facts) for a in actions}
    out={}
    for strict in (True,False):
        eligible=[a for a in actions if status[a.id]=="TRUE" or (not strict and status[a.id]=="UNKNOWN")]
        reachable=reachability(eligible,{cash:Fraction(1)})
        ids={a.id for a in reachable}
        available={cash}|{k for a in reachable for k in output_keys(a)}
        unreachable=[a for a in eligible if a.id not in ids]
        missing=Counter()
        blocked=Counter()
        for a in unreachable:
            required={k for k in input_keys(a) if amount(a,k,a.minimum)>0}
            absent=required-available
            for k in absent:missing[k]+=1
            if absent:blocked[group(a)]+=1
        domains=sorted({group(a) for a in reachable})
        hosts=sorted({g for a in reachable for g in origins.get(a.id,())})
        out["strict" if strict else "conditional"]={
            "eligible_actions":len(eligible),"reachable_actions":len(reachable),
            "reachable_domains":domains,"reachable_source_hosts":hosts,
            "unreachable_actions":len(unreachable),"blocked_domains":dict(sorted(blocked.items())),
            "missing_input_resources":[{"resource":k,"blocked_action_count":n}
                for k,n in sorted(missing.items(),key=lambda x:(-x[1],x[0]))],
            "cross_domain_minimum_met":len(domains)>=2 and len(hosts)>=3,
            "policy_excluded_actions":len(actions)-len(eligible)}
    return {"starting_resource":cash,"qualification_counts":dict(Counter(status.values())),
            **out,"scope":"Optimistic resource reachability ignores quantities, timing and limits. Missing inputs identify research gaps only, never permission or a suggested transfer."}


def qualification_audit(actions, policies=(), facts=None, policy_facts=None):
    """Count affected actions once per reason, independent of starting assets."""
    from core.planner import qualification_detail
    counts = Counter()
    reasons = Counter()
    rows = []
    for action in sorted(actions, key=lambda a: a.id):
        detail = qualification_detail(action, facts or {}, policies, policy_facts)
        counts[detail["status"]] += 1
        reasons.update({(b["status"], b["kind"], b["key"]) for b in detail["blockers"]})
        rows.append({"id": action.id, "domain": action.domain, **detail})
    return {
        "counts": dict(counts),
        "reasons": [{"status": status, "kind": kind, "key": key, "actions": count}
                    for (status, kind, key), count in sorted(
                        reasons.items(), key=lambda item: (-item[1], item[0]))],
        "actions": rows,
    }
