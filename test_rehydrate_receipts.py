import sqlite3
import unittest
from core.rehydrate import reload_solver_models


class SavedSolverReceipts(unittest.TestCase):
    def make(self,*records):
        c=sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE TABLE solver_results(id TEXT,run_id TEXT,status TEXT,model TEXT)")
        c.executemany("INSERT INTO solver_results VALUES(?,'run',?,?)",records)
        return c

    def test_actual_model_with_blank_or_assertion_free_claim_is_not_a_pass(self):
        c=self.make(("good","SAT","(assert true)"),("blank","UNSAT","  "),("empty","SAT","(declare-const x Int)"))
        result=reload_solver_models(c,"run")
        self.assertEqual((result["status"],result["reloaded"],result["failed"],result["missing_models"]),("FAILED",1,2,2))
        self.assertEqual({d["reason"] for d in result["details"]},{"missing_model","unconstrained_model"})

    def test_unknown_row_never_becomes_no_model_and_explicit_diagnostics_stay_exempt(self):
        c=self.make(("good","UNSAT","(assert false)"),("unknown","UNKNOWN",""),("absent","NO_MODEL",""),
                    ("policy","PARTIAL_POLICY_TEST",'{"policy":"not SMT"}'))
        result=reload_solver_models(c,"run")
        self.assertEqual((result["status"],result["reloaded"],result["unknown"],result["not_models"]),("FAILED",1,1,2))
        c.execute("DELETE FROM solver_results WHERE id='unknown'")
        result=reload_solver_models(c,"run")
        self.assertEqual((result["status"],result["failed"],result["not_models"]),("PASS",0,2))
