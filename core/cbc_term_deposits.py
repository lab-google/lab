"""Source-linked ordinary time-deposit reference, not interest cash flow."""
from collections import defaultdict
from datetime import datetime
from fractions import Fraction
import json
from zoneinfo import ZoneInfo
import z3
from core.db import evidence
from core.ir import q

KINDS=("term","term_savings")
BATCH_SIZE=128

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
    return {"status":"DIAGNOSTIC_Z3" if checked and all(x["matched"] for x in checked) else "FAILED",
      "observation_date":day,"freshness":"TODAY" if day==as_of.isoformat() else "HISTORICAL",
      "rows_by_kind_and_mode":{":".join(k):len(v) for k,v in sorted(groups.items())},
      "institutions":len({row["bank_code"] for group in groups.values() for row,_ in group}),
      "checks":checked,"missing":"actual account eligibility, exact interest accrual, payout schedule, early withdrawal penalties, fees and tax"}
