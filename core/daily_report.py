"""Daily decision coverage and stale-result reporting, no speculative profit claims."""
import hashlib,json,os,re
from collections import Counter
from core.db import canonical,now
from pathlib import Path

def trace(c,run,report):
    # Fingerprint the ordered active source documents, not a path, a timestamp,
    # or the mutable SQLite file. Include raw evidence identity for rechecks.
    fingerprint=hashlib.sha256()
    evidence_basis=hashlib.sha256()
    document_count=eligible_count=0
    rows=c.execute("""WITH listed AS (
            SELECT DISTINCT latest_document_id FROM laws WHERE status='LISTED'
        )
        SELECT d.source_id,d.external_id,d.sha256,d.raw_sha256,
            s.status='FETCHED' AND (d.source_id NOT IN ('law','order') OR l.latest_document_id IS NOT NULL)
        FROM documents d JOIN sources s ON s.id=d.source_id
        LEFT JOIN listed l ON l.latest_document_id=d.id
        WHERE d.system_to IS NULL
        ORDER BY d.source_id,d.external_id,d.sha256,d.raw_sha256""")
    for row in rows:
        identity=canonical(tuple(row[:4])).encode("utf-8")+b"\n"
        fingerprint.update(identity)
        document_count+=1
        if row[4]:
            evidence_basis.update(identity)
            eligible_count+=1
    statuses=dict(c.execute("SELECT status,count(*) FROM solver_results WHERE run_id=? GROUP BY status ORDER BY status",(run,)))
    failures={}
    for name,info in sorted(report.items()):
        if not isinstance(info,dict) or info.get("status")!="FAILED":continue
        error=info.get("error")
        failures[name]=error if isinstance(error,str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,60}",error) else "FAILED"
    planner=report.get("temporal_planner",{})
    scope={name:planner[name] for name in ("action_count","cash_assets_searched","horizon") if type(planner.get(name)) is int}
    return {"data_version":"sha256:"+fingerprint.hexdigest(),"data_version_scope":"active_source_documents_v1",
            "active_source_documents":document_count,
            "evidence_basis_version":"sha256:"+evidence_basis.hexdigest(),
            "evidence_basis_scope":"available_source_records_and_listed_statutes_v1",
            "eligible_source_documents":eligible_count,"current_run_solver_outcomes":statuses,
            "planner_scope":scope,"failed_sources":failures}

def cbc_digest(c,run,report):
    """Show a bounded historical comparison only when its run proofs exist."""
    value=report.get("z3_input_audit",{}).get("bank_deposit",{}).get("cbc_term_changes")
    if not isinstance(value,dict):
        return None
    if value.get("status")!="DIAGNOSTIC_Z3":
        return {"status":value.get("status","UNAVAILABLE"),"reason":value.get("reason","no_verified_comparison")}
    checks=value.get("checks")
    if not isinstance(checks,list) or not checks or any(x.get("matched") is not True for x in checks):
        return {"status":"UNAVAILABLE","reason":"comparison_proofs_missing"}
    rows=c.execute("""
        SELECT status,details FROM solver_results WHERE run_id=?
        AND json_extract(details,'$.domain')='cbc_term_changes'
        """,(run,)).fetchall()
    models={}
    for status,details in rows:
        item=json.loads(details)
        if item.get("matched") is True and item.get("executable_profit") is False:
            models[item.get("name")]=status
    if len(models)!=len(checks) or any(models.get(x.get("name")) not in ("SAT","UNSAT")
            or models.get(x.get("name"))!=x.get("status") for x in checks):
        return {"status":"UNAVAILABLE","reason":"comparison_proofs_not_bound_to_run"}
    result={k:value[k] for k in ("older_date","newer_date","older_sha256","newer_sha256","paired_rows","older_only","newer_only","directions",
            "changed_rows","additional_changed_rows") if k in value}
    return {"status":"DIAGNOSTIC_Z3","proof_count":len(models),**result}


def write(c,run,report,out):
    audit=report.get("z3_input_audit",{});planner=report.get("temporal_planner",{})
    invalidated=c.execute("SELECT count(DISTINCT result_id) FROM plan_invalidation").fetchone()[0]
    fresh=c.execute("SELECT count(*) FROM opportunities WHERE run_id=? AND status='CONDITIONAL'",(run,)).fetchone()[0]
    current=c.execute("SELECT count(*) FROM rules WHERE system_to IS NULL").fetchone()[0]
    hist=c.execute("SELECT count(*) FROM rules").fetchone()[0]
    from core.opportunity_verifier import summary as opportunity_summary
    verified=opportunity_summary(c,run)
    provenance=trace(c,run,report)
    result={"run":run,"commit":os.environ.get("GITHUB_SHA","LOCAL_UNKNOWN"),"provenance":provenance,"changes":report.get("changes",{}),"operations":report.get("operations",{}),"evidence_gap_research":report.get("evidence_gap_research",{}),"semantic_coverage":report.get("semantic_coverage",{}),"corpus_reconciliation":report.get("corpus_reconciliation",{}),"generated_at":now(),"status":"INCOMPLETE","confirmed_real_profit":verified["confirmed_profit_count"],"verified_bounded_models":verified["verified_bounded_models"],
            "conditional_candidates_this_run":fresh,"invalidated_query_count":invalidated,
            "active_rule_records":current,"historical_rule_records":hist,
            "source_coverage":report.get("source_coverage",{}),"domain_status":audit.get("acceptance",{}).get("domain_status",{}),
            "planner":planner,"semantic_extraction":{k:v for k,v in report.get("semantic_extraction",{}).items() if k!="checks"},"missing":{k:v.get("missing") for k,v in audit.items() if isinstance(v,dict) and v.get("missing")},
            "model_reload":report.get("stored_models_reload",{}),
            "document_provenance":report.get("document_provenance",{}),
            "disclaimer":"Verified bounded models, conditional witnesses and actual transactions are separate. No real transaction is executed."}
    bonus = audit.get("bank_alternative", {}).get("aggregate_bonus", {})
    result["aggregate_bonus"] = bonus
    cbc=cbc_digest(c,run,report)
    if cbc is not None:result["cbc_term_changes"]=cbc
    out=Path(out);out.mkdir(exist_ok=True,parents=True)
    (out/"daily_research.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    lines=["# LAB Daily research", "", "Run: "+run,"Commit: "+result["commit"],
           "Data version (active source documents): "+provenance["data_version"],
           "Active source documents: "+str(provenance["active_source_documents"]),
           "Available evidence basis: "+provenance["evidence_basis_version"]+
           " ("+str(provenance["eligible_source_documents"])+" documents; eligibility is not legal or price verification)",
           "Document provenance coverage: "+canonical(result["document_provenance"].get("current_versions",{})),
           "Planner scope: "+canonical(provenance["planner_scope"]),
           "Current-run solver outcomes: "+canonical(provenance["current_run_solver_outcomes"]),
           "Failed source categories: "+canonical(provenance["failed_sources"]),"",
           "Real transactions executed: "+str(verified["real_transactions_executed"]),"Verified bounded models: "+str(verified["verified_bounded_models"]),"Conditional candidates: "+str(fresh),"","| Domain | Status | Missing |","| --- | --- | --- |"]
    for k,v in sorted(result["domain_status"].items()):
        missing=str(result["missing"].get(k,"—")).replace("|","/").replace("\n"," ")
        lines.append("| "+k+" | "+v+" | "+missing+" |")
    lines.extend(["","Observed changes: "+canonical(result["changes"].get("counts",{})),"","Invalidated queries: "+str(invalidated),"","No incomplete model is a confirmed commercial opportunity."])
    if cbc and cbc["status"]=="DIAGNOSTIC_Z3":
        lines.extend(["","## 央行歷史定期牌告變化","",
                      f'資料日期：{cbc["older_date"]} → {cbc["newer_date"]}；配對 {cbc["paired_rows"]} 筆。',
                      f'升／降／不變：{cbc["directions"]["increased"]}／{cbc["directions"]["decreased"]}／{cbc["directions"]["unchanged"]}；'
                      f'僅早期／僅近期：{cbc["older_only"]}／{cbc["newer_only"]}。',
                      f'本輪已保存 {cbc["proof_count"]} 筆 Z3 診斷證明；完整變動與 CSV 位置見 daily_research.json。',
                      "僅比較歷史牌告，不推估實領利息或個人資格。"])
    elif cbc:
        lines.extend(["","## 央行歷史定期牌告變化","",
                      "本輪無已驗證的跨日比較（"+str(cbc["reason"])+"）。"])
    if bonus.get("scope") == "COST_REDUCTION":
        lines.extend(["", "## Richart 當期加碼試算（只計消費回饋）", "",
                      f'活動消費日期 {bonus["start"]} 至 {bonus["end"]}。',
                      f'假設資格、支付、名額和入帳條件均成立，當期從零開始，先前各期未領回饋，'
                      f'合格消費合計達 {bonus["threshold_twd"]:,} 元時，加碼首次達每期上限 '
                      f'{bonus["period_cap_twd"]:,} 元。活動總上限 {bonus["total_cap_twd"]:,} 元。',
                      "未確認個人資格、退款及實際發放，未計基本回饋。不可列為現金淨利。",
                      f'查核編號 {bonus["decision_id"]}'])
        research = bonus.get("research", {})
        if research.get("status") == "SUFFICIENT_IN_MODEL":
            labels = {"eligible": "個人資格", "genuine_purchase": "真實消費",
                      "card_active": "卡片有效", "valid_payment": "指定支付方式",
                      "quota_available": "尚有名額", "posted_on_time": "按時入帳",
                      "approved": "銀行核准", "same_period": "屬同一期",
                      "excluded": "排除項目"}
            pending = [labels.get(k, k) + ("須成立" if v else "須不成立")
                       for k, v in sorted(research["assumptions"].items())]
            lines.append("此情境仍待核對的假設包括 " + "、".join(pending) + "。")
    audit = planner.get("qualification_audit")
    if audit:
        lines.extend(["", "## 嚴格模式資格檢查", "",
                      "依動作計數，原因可重疊。FALSE 代表條件不符，UNKNOWN 代表待查。",
                      canonical(audit["counts"]), ""])
        for reason in audit["reasons"][:12]:
            key = str(reason["key"]).replace("\n", " ").replace("`", "'")
            lines.append(f'- {reason["actions"]} 個動作 · {reason["status"]} · {reason["kind"]} · `{key}`')
        lines.append("完整逐筆原因見 daily_research.json 的 planner.qualification_audit.actions。")
    (out/"daily_research.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    return {"status":"WRITTEN","conditional_candidates":fresh,"invalidated_query_count":invalidated,"provenance":provenance}
