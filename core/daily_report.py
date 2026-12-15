"""Daily decision coverage and stale-result reporting, no speculative profit claims."""
import json,os
from collections import Counter
from core.db import canonical,now
from pathlib import Path

def write(c,run,report,out):
    audit=report.get("z3_input_audit",{});planner=report.get("temporal_planner",{})
    invalidated=c.execute("SELECT count(DISTINCT result_id) FROM plan_invalidation").fetchone()[0]
    fresh=c.execute("SELECT count(*) FROM opportunities WHERE run_id=? AND status='CONDITIONAL'",(run,)).fetchone()[0]
    current=c.execute("SELECT count(*) FROM rules WHERE system_to IS NULL").fetchone()[0]
    hist=c.execute("SELECT count(*) FROM rules").fetchone()[0]
    from core.opportunity_verifier import summary as opportunity_summary
    verified=opportunity_summary(c,run)
    result={"run":run,"commit":os.environ.get("GITHUB_SHA","LOCAL_UNKNOWN"),"changes":report.get("changes",{}),"evidence_gap_research":report.get("evidence_gap_research",{}),"semantic_coverage":report.get("semantic_coverage",{}),"generated_at":now(),"status":"INCOMPLETE","confirmed_real_profit":0,"verified_bounded_models":verified["verified_bounded_models"],
            "conditional_candidates_this_run":fresh,"invalidated_query_count":invalidated,
            "active_rule_records":current,"historical_rule_records":hist,
            "source_coverage":report.get("source_coverage",{}),"domain_status":audit.get("acceptance",{}).get("domain_status",{}),
            "planner":planner,"semantic_extraction":{k:v for k,v in report.get("semantic_extraction",{}).items() if k!="checks"},"missing":{k:v.get("missing") for k,v in audit.items() if isinstance(v,dict) and v.get("missing")},
            "model_reload":report.get("stored_models_reload",{}),
            "disclaimer":"Verified bounded models, conditional witnesses and actual transactions are separate. No real transaction is executed."}
    out=Path(out);out.mkdir(exist_ok=True,parents=True)
    (out/"daily_research.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    lines=["# LAB Daily research", "", "Run: "+run,"","Real transactions executed: 0","Verified bounded models: "+str(verified["verified_bounded_models"]),"Conditional candidates: "+str(fresh),"","| Domain | Status | Missing |","| --- | --- | --- |"]
    for k,v in sorted(result["domain_status"].items()):
        missing=str(result["missing"].get(k,"—")).replace("|","/").replace("\n"," ")
        lines.append("| "+k+" | "+v+" | "+missing+" |")
    lines.extend(["","Observed changes: "+canonical(result["changes"].get("counts",{})),"","Invalidated queries: "+str(invalidated),"","No incomplete model is a confirmed commercial opportunity."])
    (out/"daily_research.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    return {"status":"WRITTEN","conditional_candidates":fresh,"invalidated_query_count":invalidated}
