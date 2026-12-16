import unittest
from core.run_acceptance import failures, summarize, REQUIRED_DOMAINS

def good():
    return {"integrity":"ok","sources":{
        "law":{"status":"IMPORTED"},"order":{"status":"IMPORTED"},
        "government":{"status":"INDEXED"},
        "corpus_reconciliation":{"status":"MATCH"},
        "stored_models_reload":{"status":"PASS","reloaded":1,"failed":0,"unknown":0},
        "decision_replay":{"status":"PASS","checked":1,"passed":1,"failed":0},
        "temporal_planner":{"status":"FULL_Z3"},
        "z3_input_audit":{"acceptance":{"domain_status":{"coverage":"INVENTORY_ONLY",**{k:"FULL_Z3" for k in REQUIRED_DOMAINS}}}},
    }}

class RunAcceptance(unittest.TestCase):
    def test_complete(self):
        self.assertEqual(failures(good()), [])
    def test_source_outage_not_acceptance(self):
        report = good()
        report["sources"]["law"]["status"] = "FAILED"
        report["sources"]["order"]["status"] = "FAILED"
        report["sources"]["corpus_reconciliation"]["status"] = "INCOMPLETE"
        self.assertEqual(failures(report), ["source:law","source:order","corpus_reconciliation"])
        self.assertEqual(summarize(report)["integrity"], "ok")
    def test_partial_model_and_missing_report_fail(self):
        report = good()
        report["sources"]["z3_input_audit"]["acceptance"]["domain_status"]["invoice"]="PARTIAL_Z3"
        self.assertIn("domain:invoice", failures(report))
        self.assertIn("missing_domain_audit", failures({}))
    def test_reload_zero_and_unknown_fail(self):
        report = good()
        report["sources"]["stored_models_reload"]["reloaded"]=0
        self.assertIn("stored_models_reload", failures(report))
        report["sources"]["stored_models_reload"]["reloaded"]=1
        report["sources"]["stored_models_reload"]["unknown"]=1
        self.assertIn("stored_models_reload", failures(report))
    def test_summary_omits_large_model_details(self):
        report=good()
        report["sources"]["stored_models_reload"]["details"]=["large"]
        self.assertNotIn("details", summarize(report)["reload"])

    def test_missing_domain_is_not_a_pass(self):
        report=good()
        del report["sources"]["z3_input_audit"]["acceptance"]["domain_status"]["credit_card"]
        self.assertIn("missing_domain:credit_card",failures(report))

    def test_failed_source_diagnostic_no_raw_response(self):
        report=good()
        report["sources"]["order"]={"status":"FAILED","error":"HTTPError","http_status":503,"body":"private response"}
        self.assertEqual(summarize(report)["failed_source_diagnostics"]["order"],{"error":"HTTPError","http_status":503})

    def test_decision_replay_is_required(self):
        report=good()
        del report["sources"]["decision_replay"]
        self.assertIn("decision_replay",failures(report))
        report["sources"]["decision_replay"]={"status":"PASS","checked":2,"passed":1,"failed":0}
        self.assertIn("decision_replay",failures(report))

    def test_gate_binds_report_to_current_workflow_attempt_and_commit(self):
        report = good()
        report.update(run="823-1", commit="old")
        self.assertEqual(failures(report, expected_run="823-2", expected_commit="new"),
                         ["report_run_mismatch", "report_commit_mismatch"])
        report.update(run="823-2", commit="new")
        self.assertEqual(failures(report, expected_run="823-2", expected_commit="new"), [])

    def test_invalid_counter_types_and_negative_counts_fail(self):
        for invalid in (-1, True, "1", 1.5):
            with self.subTest(invalid=invalid):
                report = good()
                report["sources"]["stored_models_reload"]["reloaded"] = invalid
                report["sources"]["decision_replay"].update(checked=invalid, passed=invalid)
                self.assertEqual(failures(report), ["stored_models_reload", "decision_replay"])
        report = good()
        report["sources"]["stored_models_reload"].update(failed=False)
        report["sources"]["decision_replay"].update(passed=True)
        self.assertEqual(failures(report), ["stored_models_reload", "decision_replay"])
