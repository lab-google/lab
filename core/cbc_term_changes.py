"""Compare date-stamped CBC term-rate publications without predicting payouts."""
from collections import Counter
from fractions import Fraction

import z3

from core.db import evidence
from core.ir import q
from core.official_finance import locator


def compare(c, run, older, newer, record):
    """Use exact product, institution, mode and band in two verified snapshots."""
    def version(source):
        row_locations={}
        dates={row["quoted_date"] for row, _ in source}
        if len(dates)!=1:
            raise ValueError("CBC comparison requires exactly one publication day per snapshot")
        rows={}
        for row, ref in source:
            key=(row["bank_code"],row["kind"],row["rate_mode"],row["term_label"],
                 row["term_start_field"],row["term_end_field"])
            if not ref or key in rows:
                raise ValueError("ambiguous CBC term observation")
            rows[key]=(Fraction(row["annual_rate"]),ref)
            row_locations[key]=locator(row)
        return dates.pop(),rows,row_locations

    then,a,a_loc=version(older)
    now,b,b_loc=version(newer)
    if then>=now:
        raise ValueError("CBC comparison requires two strictly ordered publication days")
    both=sorted(a.keys()&b.keys())
    entries=[(*a[k],*b[k]) for k in both]
    changes=Counter("increased" if before<after else "decreased" if before>after else "unchanged"
                    for before,_,after,_ in entries)
    checks=[]
    for start in range(0,len(entries),128):
        batch=entries[start:start+128]
        i=z3.Int("published_row")
        before,after,delta=z3.Reals("older_rate newer_rate signed_delta")
        observed=z3.Or(*[z3.And(i==n,before==q(x),after==q(y)) for n,(x,_,y,_) in enumerate(batch)])
        signed=z3.Or(*[z3.And(i==n,delta==q(y-x)) for n,(x,_,y,_) in enumerate(batch)])
        refs=[ref for _,old,_,new in batch for ref in (old,new)]
        for name,condition,want in (("observed_delta",signed,"SAT"),("incorrect_delta",z3.Not(signed),"UNSAT")):
            solver=z3.Solver()
            solver.set(timeout=10000)
            solver.add(observed,delta==after-before,condition)
            checks.append(record(c,run,"cbc_term_changes",f"{then}:{now}:{start}:{name}",solver,want,refs,
                "Same dated published term band across CBC snapshots; differences are not realized interest."))
    ok=bool(checks) and all(x["matched"] for x in checks)
    changed=[]
    if ok:
        for key in both:
            old,old_ref=a[key]
            new,new_ref=b[key]
            if old==new:continue
            bank,kind,mode,band,start,end=key
            changed.append({"bank_code":bank,"kind":kind,"rate_mode":mode,"term_label":band,
                            "term_start_field":start,"term_end_field":end,"older_annual_rate":str(old),
                            "newer_annual_rate":str(new),"signed_percentage_point_change":str(100*(new-old)),
                            "older_evidence_id":old_ref,"newer_evidence_id":new_ref,
                            "older_locator":a_loc[key],"newer_locator":b_loc[key]})
    return {"status":"DIAGNOSTIC_Z3" if ok else "FAILED" if checks else "NO_MODEL",
            "older_date":then,"newer_date":now,"paired_rows":len(both),
            "older_only":len(a.keys()-b.keys()),"newer_only":len(b.keys()-a.keys()),
            "directions":{k:changes[k] for k in ("increased","decreased","unchanged")} if ok else {},
            "changed_rows":changed[:100],"additional_changed_rows":max(0,len(changed)-100),
            "checks":checks,"scope":"historical published ordinary term-rate changes; no payout or recommendation"}
