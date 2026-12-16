import tempfile,unittest,json
from pathlib import Path
from contextlib import closing
from core.db import connect,source,document,section,evidence,digest,canonical
from core.decision import V,N,O,C,profit_ir,analyze
from core.decision_replay import audit
from core.rehydrate import reload_solver_models

class DecisionReplayTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"db.sqlite"
        self.c=connect(self.path)
        self.addCleanup(self.c.close)
        source(self.c,"fixture","https://example.org","fixture")
        d,_=document(self.c,"fixture","sample",{},digest(b"sample"))
        s=section(self.c,d,"1","100")
        e=evidence(self.c,d,"1","100",s)
        ir=profit_ir(variables={"x":"int","allowed":"bool"},constraints=[C(O("eq",V("x"),N(100)),[e]),
            C(V("allowed"),[e])],objective=V("x"),evidence=[e],scope="HISTORICAL",missing=["actual income"])
        self.did=analyze(self.c,"run","fixture","key",ir)["decision_id"]
        self.rid=digest([self.did,"positive"])
    def test_recompile_and_exact_witness(self):
        self.c.commit()
        with closing(connect(self.path)) as c:
            result=audit(c,"run")
            self.assertEqual((result["status"],result["checked"],result["passed"]),("PASS",1,1))
            self.assertEqual(audit(c,"other")["status"],"NO_MODEL")
    def test_changed_smt_same_sat_status_fails(self):
        self.c.execute("UPDATE solver_results SET model=? WHERE id=?",("(declare-fun x () Int) (assert (= x 1))",self.rid))
        self.assertEqual(reload_solver_models(self.c,"run")["status"],"PASS")
        result=audit(self.c,"run")
        self.assertEqual(result["status"],"FAILED")
        self.assertEqual(result["details"][0]["reason"],"stored SMT equivalence not proved")
    def test_modified_witness_fails(self):
        raw=json.loads(self.c.execute("SELECT details FROM solver_results WHERE id=?",(self.rid,)).fetchone()[0])
        raw["witness"]["x"]="999"
        self.c.execute("UPDATE solver_results SET details=? WHERE id=?",(canonical(raw),self.rid))
        self.assertEqual(audit(self.c,"run")["details"][0]["reason"],"witness violates constraint")
    def test_missing_result_and_evidence_fail(self):
        self.c.execute("DELETE FROM decision_results WHERE decision_id=? AND query='positive'",(self.did,))
        self.assertEqual(audit(self.c,"run")["details"][0]["reason"],"incomplete query pair")
