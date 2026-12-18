"""Point-in-time historical award references from the MOF published registers."""
from collections import Counter,defaultdict
from datetime import date
from fractions import Fraction
from statistics import median
import z3

def eligible_award_observations(rows,as_of,*,require_budget=True):
    """Missing, conflicting or future publication evidence cannot be read as-of."""
    cut=date.fromisoformat(as_of)
    grouped=defaultdict(list); withheld=Counter()
    for row in rows:
        if not row.get("award_sequence") or not row.get("evidence_id"):
            withheld["unknown_identity_or_evidence"]+=1
            continue
        # A known future notice cannot create a conflict in an earlier view.
        # Unknown publication dates still participate in ambiguity checks.
        try:
            published=date.fromisoformat(row.get("publication_date") or "")
        except (ValueError,TypeError):
            published=None
        if published and published>cut:
            withheld["published_after_cutoff"]+=1
            continue
        # Titles and award dates can change in corrections. Without a validated
        # supersession chain, do not count several versions of a case sequence.
        identity=(row["agency"],row["case"],row["award_sequence"])
        grouped[identity].append(row)
    valid=[]
    for identity,observations in sorted(grouped.items()):
        versions={(r.get("title"),r.get("award_date"),r.get("publication_date"),r.get("budget_twd"),r.get("award_twd"),r.get("reserve_price_twd")) for r in observations}
        if len(versions)!=1:
            withheld["ambiguous"]+=len(observations)
            continue
        _,award_date,publication,budget,award,reserve=next(iter(versions))
        try:notice_date=date.fromisoformat(publication or "")
        except (TypeError,ValueError):
            withheld["missing_publication_date"]+=len(observations);continue
        try:awarded=date.fromisoformat(award_date)
        except (ValueError,TypeError):
            withheld["missing_award_date"]+=len(observations);continue
        if notice_date<awarded:
            withheld["publication_before_award"]+=len(observations);continue
        if type(award) is not int or award<=0 or (require_budget and (type(budget) is not int or budget<=0)):
            withheld["missing_amounts"]+=len(observations);continue
        valid.append({"notice":notice_date.toordinal(),"award_date":awarded.toordinal(),
                      "budget":budget,"award":award,"reserve":reserve,
                      "refs":sorted({ref for r in observations for ref in (r["evidence_id"],*r.get("related_evidence",()))})})
    return valid,dict(withheld)

def evaluate(c,run,rows,as_of,record):
    eligible,excluded=eligible_award_observations(rows,as_of)
    if not eligible:
        return {"status":"NO_MODEL","as_of":as_of,"records":0,"excluded":excluded}
    checks=[]
    bucket_counts=Counter()
    lag_counts=Counter()
    windows=(("same_day",0,0),("1_to_7_days",1,7),("8_to_30_days",8,30),("31_days_or_more",31,None))
    for start in range(0,len(eligible),128):
        batch=eligible[start:start+128]
        selected,known_day,award_day,budget,award,gap,publication_day,lag=z3.Ints(
            "award_row known_day award_day published_budget published_award budget_minus_award publication_day publication_lag_days")
        ratio=z3.Real("published_award_divided_by_budget")
        choices=[];ev=[]
        row_gaps=[z3.Int(f"award_budget_gap_{i}") for i in range(len(batch))]
        row_lags=[z3.Int(f"award_publication_lag_{i}") for i in range(len(batch))]
        lags=[r["notice"]-r["award_date"] for r in batch]
        lag_summary={label:sum(lo<=d and (hi is None or d<=hi) for d in lags) for label,lo,hi in windows}
        lag_counts.update(lag_summary)
        wrong_lag_count=[z3.Sum([z3.If(d>=lo if hi is None else z3.And(d>=lo,d<=hi),1,0)
                                 for d in row_lags])!=lag_summary[label] for label,lo,hi in windows]
        totals={"below":sum(r["award"]<r["budget"] for r in batch),
                "equal":sum(r["award"]==r["budget"] for r in batch),
                "above":sum(r["award"]>r["budget"] for r in batch)}
        bucket_counts.update(totals)
        predicates={"below":lambda g:g>0,"equal":lambda g:g==0,"above":lambda g:g<0}
        wrong_total=[z3.Sum([z3.If(pred(g),1,0) for g in row_gaps])!=totals[k]
                     for k,pred in predicates.items()]
        for i,observed in enumerate(batch):
            ev.extend(observed["refs"])
            choices.append(z3.And(selected==i,
                publication_day==observed["notice"],award_day==observed["award_date"],
                budget==observed["budget"],award==observed["award"],
                ratio==z3.RealVal(Fraction(observed["award"],observed["budget"]))))
        terms=[z3.Or(*choices),known_day>=publication_day,known_day<=date.fromisoformat(as_of).toordinal(),
               gap==budget-award,lag==publication_day-award_day,
               *[g==r["budget"]-r["award"] for g,r in zip(row_gaps,batch)],
               *[d==r["notice"]-r["award_date"] for d,r in zip(row_lags,batch)],
               z3.Or(*[z3.And(selected==i,gap==g,lag==d) for i,(g,d) in enumerate(zip(row_gaps,row_lags))])]
        scope="historical published amounts and notice dates only; not cash received, savings, live bidding or profit"
        for k,query,want in (
          ("published_to_cutoff",z3.BoolVal(True),"SAT"),
          ("before_publication",known_day<publication_day,"UNSAT"),
          ("mixed_budget_and_award",z3.Or(*wrong_total,*wrong_lag_count,*[z3.And(selected==i,z3.Or(gap!=r["budget"]-r["award"],
                ratio*r["budget"]!=r["award"],lag!=r["notice"]-r["award_date"],lag<0))
                for i,r in enumerate(batch)]),"UNSAT")):
            s=z3.Solver();s.set(timeout=10000);s.add(*terms,query)
            checks.append(record(c,run,"procurement_mof_publication",f"{as_of}:{start}:{k}",s,want,ev,scope))
    lags=[r["notice"]-r["award_date"] for r in eligible]
    matched=all(k["matched"] for k in checks)
    ratios=[Fraction(r["award"],r["budget"]) for r in eligible]
    return {"status":"DIAGNOSTIC_Z3" if matched else "FAILED","as_of":as_of,
        "award_to_budget_ratio":{"min":str(min(ratios)),"median":str(median(ratios)),"max":str(max(ratios))} if matched else None,
        "records":len(eligible),"excluded":excluded,"publication_lag_days":{"min":min(lags),"max":max(lags)} if matched else None,
        "publication_lag_distribution":dict(lag_counts) if matched else None,
        "publication_lag_median_days":str(median([Fraction(x) for x in lags])) if matched else None,
        "award_vs_budget":dict(bucket_counts) if matched else None,
        "unknown_reserve_price":sum(r["reserve"] is None for r in eligible),"checks":checks,
        "missing":"effective contract changes, qualification, actual payment timing and delivery costs"}
