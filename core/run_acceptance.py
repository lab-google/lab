"""Separate completed snapshot persistence from strict real-data acceptance."""
import json
import sys

REQUIRED_SOURCES = {"law": "IMPORTED", "order": "IMPORTED", "government": "INDEXED"}

def failures(report):
    sources = report.get("sources", {})
    errors = []
    if report.get("integrity") != "ok":
        errors.append("database_integrity")
    for name, expected in REQUIRED_SOURCES.items():
        if sources.get(name, {}).get("status") != expected:
            errors.append("source:" + name)
    if sources.get("corpus_reconciliation", {}).get("status") != "MATCH":
        errors.append("corpus_reconciliation")
    reload = sources.get("stored_models_reload", {})
    if reload.get("status") != "PASS" or not reload.get("reloaded") or reload.get("failed") != 0 or reload.get("unknown") != 0:
        errors.append("stored_models_reload")
    if sources.get("temporal_planner", {}).get("status") != "FULL_Z3":
        errors.append("temporal_planner")
    domains = sources.get("z3_input_audit", {}).get("acceptance", {}).get("domain_status", {})
    if not domains or not any(k != "coverage" for k in domains):
        errors.append("missing_domain_audit")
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
        "reload": {k: v for k, v in sources.get("stored_models_reload", {}).items() if k != "details"},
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
    errors = failures(report)
    print("Z3_INPUT_GATE " + json.dumps({"status": "FAIL" if errors else "PASS", "failures": errors, "summary": summarize(report)}, ensure_ascii=False))
    return 1 if errors else 0

if __name__ == "__main__":
    raise SystemExit(main())
