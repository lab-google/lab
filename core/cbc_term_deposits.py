"""Source-linked ordinary time-deposit reference, not interest cash flow."""
from collections import defaultdict
from datetime import datetime
from fractions import Fraction
import json
from zoneinfo import ZoneInfo
import z3
from core.db import canonical,evidence
from core.ir import q

KINDS=("term","term_savings")
BATCH_SIZE=128

def overlapping_rates(bucket):
    # Published terms remain in the source's numeric convention. Do not
    # assume that a nested or adjacent band overrides a different label.
    cuts=sorted({v for row,_ in bucket for v in
                 (row["term_start_field"],row["term_end_field"]+1)})
    for start,end in zip(cuts,cuts[1:]):
        matches=[(r,e) for r,e in bucket if r["term_start_field"]<=start<=r["term_end_field"]]
        if len(matches)>1:
            yield start,end-1,matches

def inspect_overlaps(c,run,day,groups,record):
    institutions=defaultdict(list)
    for (kind,mode),bucket in groups.items():
        for row,ref in bucket:institutions[row["bank_code"],kind,mode].append((row,ref))
    same_rate=0; ambiguous=[]; checks=[]
    for (bank,kind,mode),bucket in sorted(institutions.items()):
        for lo,hi,matches in overlapping_rates(bucket):
            rates=sorted({Fraction(row["annual_rate"]) for row,_ in matches})
            if len(rates)==1:
                same_rate+=1; continue
            ev=[ref for _,ref in matches]
            name=f"{day}:{bank}:{kind}:{mode}:{lo}:{hi}"
            ambiguous.append({"status":"AMBIGUOUS_TERM_RATE","bank_code":bank,
              "kind":kind,"rate_mode":mode,"term_start_field":lo,"term_end_field":hi,
              "alternatives":[{"label":row["term_label"],"annual_rate":row["annual_rate"],
                               "evidence":ref} for row,ref in matches]})
            term=z3.Int("source_term_field")
            rate=z3.Real("candidate_annual_rate")
            rule=z3.Or(*[z3.And(term>=row["term_start_field"],term<=row["term_end_field"],
                               rate==q(Fraction(row["annual_rate"]))) for row,_ in matches])
            for i,option in enumerate(rates):
                solver=z3.Solver();solver.set(timeout=10000)
                solver.add(rule,term==lo,rate==q(option))
                checks.append(record(c,run,"cbc_term_overlap",f"{name}:{i}",solver,"SAT",ev,
                  "Alternative observed rates for the same source term; unresolved contract, no payout"))
    return {"same_rate_intervals":same_rate,"ambiguous_intervals":ambiguous,"checks":checks}

def inspect_published_pairs(c,run,day,groups,record):
    # A single CBC source row already has separate fixed and floating columns.
    # Pair the exact underlying row, never similarly named bands or branches.
    rows=defaultdict(dict)
    for (kind,mode),bucket in groups.items():
        for row,ref in bucket:
            key=(kind,canonical(row["original"]))
            rows[key][mode]=(row,ref)
    pairs=[];single=0
    counts={"FIXED_HIGHER":0,"EQUAL":0,"FLOATING_HIGHER":0}
    for key,modes in sorted(rows.items()):
        if set(modes)!={"fixed","floating"}:
            single+=1;continue
        fixed,fe=modes["fixed"]
        floating,ve=modes["floating"]
        a,b=Fraction(fixed["annual_rate"]),Fraction(floating["annual_rate"])
        delta=a-b
        counts["FIXED_HIGHER" if delta>0 else "FLOATING_HIGHER" if delta<0 else "EQUAL"]+=1
        pairs.append((a,b,delta,fe,ve))
    checks=[]
    for start in range(0,len(pairs),BATCH_SIZE):
        batch=pairs[start:start+BATCH_SIZE]
        i=z3.Int("row_index")
        fixed,floating=z3.Ints("fixed_rate_units floating_rate_units")
        # CBC publishes one thousandth of a percentage point. Encode that
        # exact unit rather than using decimals or approximate floats.
        def units(rate):
            x=rate*100000
            if x.denominator!=1:raise ValueError("CBC rate exceeds published precision")
            return x.numerator
        published=z3.Or(*[z3.And(i==n,fixed==units(a),floating==units(b)) for n,(a,b,_,_,_) in enumerate(batch)])
        deltas=z3.Or(*[z3.And(i==n,fixed-floating==units(d)) for n,(_,_,d,_,_) in enumerate(batch)])
        ev=[ref for _,_,_,fe,ve in batch for ref in (fe,ve)]
        for name,condition,want in (("reported_delta",deltas,"SAT"),("delta_disagrees",z3.Not(deltas),"UNSAT")):
            s=z3.Solver();s.set(timeout=10000)
            s.add(published,condition)
            checks.append(record(c,run,"cbc_mode_comparison",f"{day}:{start}:{name}",s,want,ev,
                "Fixed and floating observations for the identical CBC row; no forecast or interest payout"))
    return {"status":("DIAGNOSTIC_Z3" if all(x["matched"] for x in checks) else "FAILED") if checks else "NO_MODEL",
            "paired_rows":len(pairs),"unpaired_rows":single,"direction_counts":counts,"checks":checks}


def evaluate(c,run,report,record,latest,*,as_of=None):
    if as_of is None:as_of=datetime.now(ZoneInfo("Asia/Taipei")).date()
    if report.get("bank_deposit_cbc",{}).get("status")!="OBSERVED":
        return {"status":"FAILED","missing":"official CBC 9464 observation"}
    doc=latest(c,"bank_deposit_cbc")
    rows=[]
    for sec,loc,raw in c.execute(
            "SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY locator",(doc,)):
        item=json.loads(raw)
        if item.get("kind") not in KINDS or item["quoted_date"]>as_of.isoformat():continue
        rows.append((sec,loc,raw,item))
    if not rows:return {"status":"FAILED","missing":"valid dated ordinary term-deposit rows"}
    day=max(r[3]["quoted_date"] for r in rows)
    groups=defaultdict(list)
    for sec,loc,raw,row in rows:
        if row["quoted_date"]!=day:continue
        groups[row["kind"],row["rate_mode"]].append((row,evidence(c,doc,loc,raw,sec)))
    checked=[]
    for (kind,mode),bucket in sorted(groups.items()):
        for start in range(0,len(bucket),BATCH_SIZE):
            batch=bucket[start:start+BATCH_SIZE]
            selection=z3.Int("selected_quote")
            term=z3.Int("published_term_field")
            rate=z3.Real("published_annual_rate_fraction")
            choices=[]
            for i,(row,_) in enumerate(batch):
                choices.append(z3.And(selection==i,
                  term>=row["term_start_field"],term<=row["term_end_field"],
                  rate==q(Fraction(row["annual_rate"]))))
            bounds=z3.Or(*choices)
            max_rate=max(Fraction(row["annual_rate"]) for row,_ in batch)
            ev=[ref for _,ref in batch]
            scope="official CBC ordinary time deposit snapshot; nominal reference only, no actual eligibility, payout, fees or future rate"
            for op,query,want in (
              ("exact_observed_rate",rate==q(max_rate),"SAT"),
              ("above_observed_rate",rate>q(max_rate),"UNSAT"),
              ("outside_selected_term",z3.Or(*[
                  z3.And(selection==i,z3.Or(term<row["term_start_field"],term>row["term_end_field"]))
                  for i,(row,_) in enumerate(batch)]),"UNSAT")):
                solver=z3.Solver();solver.set(timeout=10000)
                solver.add(bounds,query)
                checked.append(record(c,run,"cbc_term_reference",f"{day}:{kind}:{mode}:{start}:{op}",solver,want,ev,scope))
    overlaps=inspect_overlaps(c,run,day,groups,record)
    pairs=inspect_published_pairs(c,run,day,groups,record)
    return {"status":"DIAGNOSTIC_Z3" if checked and all(x["matched"] for x in checked+overlaps["checks"]+pairs["checks"]) else "FAILED",
      "observation_date":day,"freshness":"TODAY" if day==as_of.isoformat() else "HISTORICAL",
      "rows_by_kind_and_mode":{":".join(k):len(v) for k,v in sorted(groups.items())},
      "institutions":len({row["bank_code"] for group in groups.values() for row,_ in group}),
      "checks":checked,"term_overlap":overlaps,"published_mode_comparison":pairs,"missing":"actual account eligibility, exact interest accrual, payout schedule, early withdrawal penalties, fees and tax"}
