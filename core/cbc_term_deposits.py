"""Source-linked ordinary time-deposit reference, not interest cash flow."""
from collections import defaultdict
from datetime import datetime
from fractions import Fraction
import json
from zoneinfo import ZoneInfo
import z3
from core.db import canonical,digest,evidence
from core.official_finance import locator,snapshot_version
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


def compare_institutions(c,run,day,groups,record):
    """Exact published term-band comparisons, not estimated interest payments."""
    buckets=defaultdict(list)
    for (kind,mode),rows in groups.items():
        for row,ref in rows:
            key=(kind,mode,row["term_start_field"],row["term_end_field"],row["term_label"])
            buckets[key].append((row,ref))
    facts=[];models=[]
    for (kind,mode,lo,hi,label),items in sorted(buckets.items()):
        if len({r["bank_code"] for r,_ in items})<2:continue
        low=min(Fraction(r["annual_rate"]) for r,_ in items)
        high=max(Fraction(r["annual_rate"]) for r,_ in items)
        def witnesses(value):
            return [{"bank_code":r["bank_code"],"bank_name":r["bank_name"],"evidence":e}
                for r,e in sorted(items,key=lambda p:(p[0]["bank_code"],p[1])) if Fraction(r["annual_rate"])==value]
        facts.append({"observation_date":day,"kind":kind,"rate_mode":mode,"term_label":label,
            "term_start_field":lo,"term_end_field":hi,"institutions":len({r["bank_code"] for r,_ in items}),
            "lowest_annual_rate":str(low),"highest_annual_rate":str(high),
            "annual_rate_gap_percentage_points":str(100*(high-low)),
            "lowest":witnesses(low),"highest":witnesses(high)})
        models.append((low,high,items))
    checks=[]
    scope="Same dated CBC product, rate mode and exact published term band; not net interest, contract comparability or guaranteed return"
    for start in range(0,len(models),64):
        batch=models[start:start+64]
        selected=z3.Int("term_band")
        low,high=z3.Reals("lowest_rate highest_rate")
        terms=z3.Or(*[z3.And(selected==i,low==q(a),high==q(b)) for i,(a,b,_) in enumerate(batch)])
        wrong=[]
        for i,(_,_,items) in enumerate(batch):
            rates=[q(Fraction(r["annual_rate"])) for r,_ in items]
            wrong.append(z3.And(selected==i,z3.Or(high<low,
                z3.Not(z3.Or(*[low==r for r in rates])),z3.Not(z3.Or(*[high==r for r in rates])),
                *[z3.Or(r<low,r>high) for r in rates])))
        for tag,condition,want in (("observed_range",z3.BoolVal(True),"SAT"),("incorrect_range",z3.Or(*wrong),"UNSAT")):
            solver=z3.Solver();solver.set(timeout=10000);solver.add(terms,condition)
            checks.append(record(c,run,"cbc_institution_comparison",f"{day}:{start}:{tag}",solver,want,
                [ref for _,_,items in batch for _,ref in items],scope))
    status=("DIAGNOSTIC_Z3" if all(x["matched"] for x in checks) else "FAILED") if checks else "NO_MODEL"
    # Preserve inventory and failed evidence, but do not publish a ranking
    # assembled from any batch whose minimum/maximum proof did not match.
    ranked=sorted(facts,key=lambda x:(-Fraction(x["annual_rate_gap_percentage_points"]),
        x["kind"],x["rate_mode"],x["term_start_field"],x["term_end_field"],x["term_label"]))[:20] if status=="DIAGNOSTIC_Z3" else []
    return {"status":status,"comparable_bands":len(facts),"single_institution_bands":len(buckets)-len(facts),
        "top_rate_gaps":ranked,"checks":checks,"scope":scope}

def validated_snapshot(c,receipt):
    """Read exactly the receipt-bound, normalized set of source rows."""
    sha=receipt.get("raw_sha256"); count=receipt.get("rows")
    if receipt.get("status")!="OBSERVED" or not isinstance(sha,str) or type(count) is not int or count<1:
        return None
    wanted_doc=receipt.get("document_id")
    if not isinstance(wanted_doc,str) or not wanted_doc:return None
    entry=c.execute("""SELECT id,metadata,sha256,fetched_at FROM documents WHERE source_id='bank_deposit_cbc'
      AND external_id='snapshot' AND raw_sha256=? AND id=?""",
      (sha,wanted_doc)).fetchone()
    if not entry:return None
    doc,metadata,version,fetched_at=entry
    archived=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY locator",(doc,)).fetchall()
    try:
        meta=json.loads(metadata)
        if meta.get("rows")!=count or len(archived)!=count:return None
        indexed=[(sec,loc,raw,json.loads(raw)) for sec,loc,raw in archived]
        if any(loc!=locator(item) for _,loc,_,item in indexed):return None
        if digest(snapshot_version(sha,[item for _,_,_,item in indexed]))!=version:return None
    except (AttributeError,KeyError,TypeError,ValueError):
        return None
    return doc,fetched_at,indexed


def evaluate(c,run,report,record,latest,*,as_of=None):
    if as_of is None:as_of=datetime.now(ZoneInfo("Asia/Taipei")).date()
    snap=validated_snapshot(c,report.get("bank_deposit_cbc",{}))
    if snap is None:return {"status":"FAILED","missing":"complete official CBC snapshot matching the source receipt"}
    doc,_,indexed=snap
    rows=[]
    for sec,loc,raw,item in indexed:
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
    institutions=compare_institutions(c,run,day,groups,record)
    return {"status":"DIAGNOSTIC_Z3" if checked and all(x["matched"] for x in checked+overlaps["checks"]+pairs["checks"]+institutions["checks"]) else "FAILED",
      "observation_date":day,"freshness":"TODAY" if day==as_of.isoformat() else "HISTORICAL",
      "rows_by_kind_and_mode":{":".join(k):len(v) for k,v in sorted(groups.items())},
      "institutions":len({row["bank_code"] for group in groups.values() for row,_ in group}),
      "checks":checked,"term_overlap":overlaps,"published_mode_comparison":pairs,"institution_comparison":institutions,"missing":"actual account eligibility, exact interest accrual, payout schedule, early withdrawal penalties, fees and tax"}
