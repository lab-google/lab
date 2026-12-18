"""Compare date-stamped CBC term-rate publications without predicting payouts."""
from collections import Counter
from fractions import Fraction
from datetime import datetime
import json,re
from zoneinfo import ZoneInfo

import z3

from core.db import evidence
from core.cbc_term_deposits import KINDS,capture_day_iso,validated_snapshot
from core.ir import q
from core.official_finance import URL,locator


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
    changes=Counter()
    directions=("increased","decreased","unchanged")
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
        # Bind a separate solver value on both dates for every physical
        # pair before proving the direction totals used by the report.
        pairs=[z3.Reals(f"older_{n} newer_{n}") for n in range(len(batch))]
        source=[value==q(rate) for (a,b),(x,_,y,_) in zip(pairs,batch) for value,rate in ((a,x),(b,y))]
        totals=[sum(test(x,y) for x,_,y,_ in batch) for test in
                (lambda x,y:x<y, lambda x,y:x>y, lambda x,y:x==y)]
        changes.update(dict(zip(directions,totals)))
        indicators=[[z3.If(cond,1,0) for cond in seq] for seq in
                    ([x<y for x,y in pairs],[x>y for x,y in pairs],[x==y for x,y in pairs])]
        solver=z3.Solver()
        solver.set(timeout=10000)
        solver.add(*source,z3.Or(*[z3.Sum(group)!=count for group,count in zip(indicators,totals)]))
        checks.append(record(c,run,"cbc_term_changes",f"{then}:{now}:{start}:direction_totals",solver,"UNSAT",refs,
            "Direction counts, tied to both published snapshots; nominal rate observations only."))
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
            "directions":{k:changes[k] for k in directions} if ok else {},
            "changed_rows":changed[:100],"additional_changed_rows":max(0,len(changed)-100),
            "checks":checks,"scope":"historical published ordinary term-rate changes; no payout or recommendation"}

def compare_with_archive(c, run, report, record, *, as_of=None):
    """Compare this run's CBC receipt with the latest validated earlier feed date."""
    today=(as_of or datetime.now(ZoneInfo("Asia/Taipei")).date()).isoformat()
    receipt=report.get("bank_deposit_cbc",{})
    current=validated_snapshot(c,receipt)
    if not current:
        return {"status":"SOURCE_UNAVAILABLE","reason":"current_snapshot_receipt_mismatch"}
    doc, fetched, rows=current
    def terms(indexed):
        return [item for item in indexed if item[3].get("kind") in KINDS]
    def single_day(items):
        days={row["quoted_date"] for _,_,_,row in items}
        return next(iter(days)) if len(days)==1 else None
    rows=terms(rows)
    now=single_day(rows)
    capture=capture_day_iso(fetched)
    if not capture or not now or now>min(today,capture):
        return {"status":"NO_MODEL","reason":"current_publication_day_missing_ambiguous_or_future"}
    earlier={}
    ignored=0
    candidates=c.execute("""
        SELECT id,raw_sha256,metadata FROM documents WHERE source_id='bank_deposit_cbc'
          AND external_id='snapshot' AND id<>? AND fetched_at<=?
        ORDER BY fetched_at DESC,id DESC LIMIT 8
        """,(doc,fetched)).fetchall()
    for old_id,old_sha,metadata in candidates:
        try:
            count=json.loads(metadata).get("rows")
        except (AttributeError,ValueError,TypeError):
            ignored+=1
            continue
        old=validated_snapshot(c,{"status":"OBSERVED","document_id":old_id,"raw_sha256":old_sha,"rows":count})
        if not old:
            ignored+=1
            continue
        oldrows=terms(old[2])
        day=single_day(oldrows)
        old_capture=capture_day_iso(old[1])
        if day and old_capture and day<=old_capture and day<now:
            earlier.setdefault(day,{}).setdefault(old_sha,(old_id,oldrows))
    if not earlier:
        return {"status":"NO_MODEL","reason":"no_valid_earlier_archive_in_last_eight","ignored_archives":ignored}
    past=earlier[max(earlier)]
    if len(past)!=1:
        return {"status":"NO_MODEL","reason":"competing_archives_for_prior_day","older_date":max(earlier)}
    old_sha,(old_doc,old_rows)=next(iter(past.items()))
    def bound(d, items):
        return [(row,evidence(c,d,loc,raw,sec)) for sec,loc,raw,row in items]
    try:
        return {**compare(c,run,bound(old_doc,old_rows),bound(doc,rows),record),
                "older_sha256":old_sha,"newer_sha256":receipt["raw_sha256"],"ignored_archives":ignored}
    except ValueError:
        return {"status":"NO_MODEL","reason":"ambiguous_term_rows"}

def lookup_change(c,older_sha,newer_sha,bank,kind,mode,lower,upper,label):
    """Verify a single exact ordinary term band across two archived CBC releases."""
    if any(not isinstance(h,str) or not re.fullmatch(r"[0-9a-f]{64}",h) for h in (older_sha,newer_sha)) or older_sha==newer_sha:
        raise ValueError("two distinct CBC SHA-256 values are required")
    if not isinstance(bank,str) or not re.fullmatch(r"[0-9]{7}",bank) or kind not in KINDS or mode not in ("fixed","floating"):
        raise ValueError("invalid published bank, deposit product or mode")
    if (type(lower) is not int or type(upper) is not int or not 1<=lower<=upper<=99999
        or not isinstance(label,str) or not label or label.strip()!=label or len(label)>100):
        raise ValueError("exact published term bounds and label are required")

    def exact(sha):
        docs=c.execute("""SELECT id,sha256,metadata FROM documents WHERE source_id='bank_deposit_cbc'
            AND external_id='snapshot' AND raw_sha256=? ORDER BY fetched_at DESC,id""",(sha,))
        valid={}
        for doc,version,header in docs:
            try:
                meta=json.loads(header)
                if meta.get("locator_scheme")!="csv-physical-lines-and-rate-mode-v1":continue
                snap=validated_snapshot(c,{"status":"OBSERVED","document_id":doc,"raw_sha256":sha,"rows":meta.get("rows")})
                if snap is None:continue
                stamp=datetime.fromisoformat(snap[1])
                if stamp.utcoffset() is None:continue
                terms=[item for item in snap[2] if item[3].get("kind") in KINDS]
                days={row["quoted_date"] for _,_,_,row in terms}
                if len(days)!=1:continue
                day=days.pop()
                if day>stamp.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat():continue
                valid.setdefault(version,(doc,day,terms))
            except (AttributeError,KeyError,TypeError,ValueError):continue
        return next(iter(valid.values())) if len(valid)==1 else None

    a,b=exact(older_sha),exact(newer_sha)
    if a is None or b is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    if a[1]>=b[1]:return {"status":"NOT_STRICTLY_ORDERED"}
    def row_matches(rows):
        return [(sec,loc,row) for sec,loc,_,row in rows if
                (row["bank_code"],row["kind"],row["rate_mode"],row["term_start_field"],row["term_end_field"],row["term_label"])
                ==(bank,kind,mode,lower,upper,label)]
    ra,rb=row_matches(a[2]),row_matches(b[2])
    if len(ra)>1 or len(rb)>1:return {"status":"AMBIGUOUS_OBSERVATION"}
    if not ra or not rb:return {"status":"NO_MATCHING_BAND"}
    (sa,la,old),(sb,lb,new)=ra[0],rb[0]
    x,y=Fraction(old["annual_rate"]),Fraction(new["annual_rate"])
    points=100*(y-x)
    before,after,delta=z3.Reals("cbc_exact_older_rate cbc_exact_newer_rate cbc_exact_percentage_point_delta")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(before==q(x),after==q(y),delta==100*(after-before))
    if solver.check(delta==q(points))!=z3.sat or solver.check(delta!=q(points))!=z3.unsat:
        return {"status":"UNVERIFIED_OBSERVATION"}
    return {"status":"VERIFIED_HISTORICAL_CHANGE","bank_code":bank,"kind":kind,"rate_mode":mode,
            "term_start_field":lower,"term_end_field":upper,"term_label":label,
            "older":{"date":a[1],"annual_rate":str(x),"url":URL,"raw_sha256":older_sha,
                     "document_id":a[0],"section_id":sa,"locator":la},
            "newer":{"date":b[1],"annual_rate":str(y),"url":URL,"raw_sha256":newer_sha,
                     "document_id":b[0],"section_id":sb,"locator":lb},
            "signed_percentage_point_change":str(points),
            "direction":"increased" if points>0 else "decreased" if points<0 else "unchanged",
            "scope":"Archived nominal quote difference for the identical source band; not realized interest, eligibility or advice"}
