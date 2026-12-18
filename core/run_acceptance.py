"""Separate completed snapshot persistence from strict real-data acceptance."""
import json
import os
import sys

REQUIRED_SOURCES = {"law": "IMPORTED", "order": "IMPORTED", "government": "INDEXED"}
# Explicit contract: a missing domain must never silently count as passing.
REQUIRED_DOMAINS = frozenset({
    "bank","bank_deposit","commerce","commodity","credit_card","futures","fx",
    "gazette_publication_calendar","government_benefits","invoice","invoice_schedule",
    "legal_numeric","local_ordinance","lottery_draws","lottery_eligibility",
    "market_bitopro","market_max","payment","points","procurement","sports",
    "stock","stock_tax_join","vat_threshold",
})

def _count(value, minimum=0):
    # bool is a subclass of int; a proof counter must be a JSON integer.
    return type(value) is int and value >= minimum


def failures(report, *, expected_run=None, expected_commit=None):
    sources = report.get("sources", {})
    errors = []
    if expected_run is not None and report.get("run") != expected_run:
        errors.append("report_run_mismatch")
    if expected_commit is not None and report.get("commit") != expected_commit:
        errors.append("report_commit_mismatch")
    if report.get("integrity") != "ok":
        errors.append("database_integrity")
    for name, expected in REQUIRED_SOURCES.items():
        if sources.get(name, {}).get("status") != expected:
            errors.append("source:" + name)
    if sources.get("corpus_reconciliation", {}).get("status") != "MATCH":
        errors.append("corpus_reconciliation")
    reload = sources.get("stored_models_reload", {})
    if reload.get("status") != "PASS" or not _count(reload.get("reloaded"), 1) or any(not _count(reload.get(k)) or reload[k] != 0 for k in ("failed", "unknown")):
        errors.append("stored_models_reload")
    replay=sources.get("decision_replay", {})
    if replay.get("status")!="PASS" or not _count(replay.get("checked"), 1) or not _count(replay.get("passed"), 1) or replay["passed"]!=replay["checked"] or not _count(replay.get("failed")) or replay["failed"]!=0:
        errors.append("decision_replay")
    if sources.get("temporal_planner", {}).get("status") != "FULL_Z3":
        errors.append("temporal_planner")
    domains = sources.get("z3_input_audit", {}).get("acceptance", {}).get("domain_status", {})
    if not domains or not any(k != "coverage" for k in domains):
        errors.append("missing_domain_audit")
    errors.extend("missing_domain:" + k for k in sorted(REQUIRED_DOMAINS-set(domains)))
    errors.extend("domain:" + k for k, v in sorted(domains.items()) if k != "coverage" and v != "FULL_Z3")
    return errors

def summarize(report):
    sources = report.get("sources", {})
    return {
        "run": report.get("run"), "commit": report.get("commit"),
        "before": report.get("before"), "after": report.get("after"),
        "integrity": report.get("integrity"),
        "confirmed_profit_count": report.get("confirmed_profit_count"),
        "source_status": {k: v.get("status") for k, v in sources.items() if isinstance(v, dict) and "status" in v},
        "failed_source_diagnostics": {k:{field:v[field] for field in ("error","http_status","parser_reason","transport_reason","catalog_coverage") if field in v}
            for k,v in sources.items() if isinstance(v,dict) and v.get("status")=="FAILED"},
        "reload": {k: v for k, v in sources.get("stored_models_reload", {}).items() if k != "details"},
        "decision_replay": {k:v for k,v in sources.get("decision_replay",{}).items() if k!="details"},
        "temporal_input_filter": sources.get("temporal_planner", {}).get("input_filter", {}),
        "temporal_search_scope": sources.get("temporal_planner", {}).get("search_scope", {}),
        "acceptance": sources.get("z3_input_audit", {}).get("acceptance", {}),
        "acceptance_failures": failures(report),
        "statutory_references": sources.get("statute_references", {}),
        "statutory_rule_links": sources.get("statutory_rule_links", {}),
        "catalog_versions": sources.get("government", {}).get("dataset_versions", {}),
        "semantic_predicates": sources.get("semantic_extraction", {}).get("predicate_inventory", {}),
        "full_report": "out/database_report.json",
    }

def main():
    with open(sys.argv[1], encoding="utf-8") as f:
        report = json.load(f)
    github_run = os.environ.get("GITHUB_RUN_ID")
    expected_run = f'{github_run}-{os.environ.get("GITHUB_RUN_ATTEMPT", "1")}' if github_run else None
    errors = failures(report, expected_run=expected_run, expected_commit=os.environ.get("GITHUB_SHA"))
    summary = summarize(report)
    summary["acceptance_failures"] = errors
    print("Z3_INPUT_GATE " + json.dumps({"status": "FAIL" if errors else "PASS", "failures": errors, "summary": summary}, ensure_ascii=False))
    return 1 if errors else 0

if __name__ == "__main__":
    raise SystemExit(main())
