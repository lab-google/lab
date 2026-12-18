import gzip,json,sqlite3,tempfile,unittest
from pathlib import Path
import z3
from core.db import canonical,connect,digest,document,evidence,section,source
from core.rehydrate import reload_solver_models
from core.usability import record


class DiagnosticReceipts(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)
        self.db=self.root/"model.sqlite"; self.c=c=connect(self.db);self.addCleanup(c.close)
        raw=b"source row with exact value 7";self.sha=digest(raw)
        (self.root/(self.sha+".gz")).write_bytes(gzip.compress(raw))
        source(c,"official","https://example.org","sample")
        doc,_=document(c,"official","one","7",self.sha,{"observation":"sample"})
        self.sid=section(c,doc,"row:3","value 7")
        self.eid=evidence(c,doc,"row:3","value 7",self.sid)
        self.q=z3.Solver();v=z3.Int("observation");self.q.add(v==7)
        record(c,"exam","row","single-observation",self.q,"SAT",[self.eid],"fixture, no rights or payment")
        self.rid,self.smt,self.details=c.execute("SELECT id,model,details FROM solver_results").fetchone()
        c.commit()

    def run_audit(self,raw=True):
        return reload_solver_models(self.c,"exam",diagnostics_only=True,raw_dir=self.root if raw else None)

    def test_exact_query_source_and_raw_all_reloaded_without_editing_the_database(self):
        before=self.db.read_bytes()
        with sqlite3.connect(self.db.as_uri()+"?mode=ro",uri=True) as c:
            result=reload_solver_models(c,"exam",diagnostics_only=True,raw_dir=self.root)
        self.assertEqual((result["reloaded"],result["source_bound_diagnostics"],result["raw_archive_verification"]["counts"]),(1,1,{"matched":1}))
        self.assertEqual(result["status"],"PASS")
        self.assertEqual(before,self.db.read_bytes())

    def test_wrong_query_can_have_the_same_sat_status_but_not_the_same_receipt(self):
        for bad in ("(assert true)","(declare-const unrelated Int)(assert (= unrelated 234))"):
            self.c.execute("UPDATE solver_results SET model=?",(bad,))
            result=self.run_audit(False)
            self.assertEqual((result["status"],result["reloaded"],result["details"][0]["reason"]),("FAILED",0,"diagnostic_receipt_mismatch"))
        self.c.execute("UPDATE solver_results SET model=?",(self.smt,))
        self.c.execute("UPDATE document_sections SET text='value 8' WHERE id=?",(self.sid,))
        self.assertEqual(self.run_audit()["status"],"FAILED")

    def test_wrong_scope_deleted_receipt_or_changed_status_are_not_skipped(self):
        for mutate in [lambda p:p.update(scope="personal entitlement"),lambda p:p.pop("diagnostic_receipt"),
                       lambda p:p.update(evidence=[]),lambda p:p.update(name="not the query")]:
            payload=json.loads(self.details);mutate(payload);self.c.execute("UPDATE solver_results SET details=?",(canonical(payload),))
            self.assertEqual(self.run_audit(False)["failed"],1)
        self.c.execute("UPDATE solver_results SET details=?,status='NO_MODEL'",(self.details,))
        r=reload_solver_models(self.c,"exam")
        self.assertEqual((r["failed"],r["not_models"]),(1,0))

    def test_raw_bytes_cannot_be_inferred_from_hash_or_empty_evidence(self):
        f=self.root/(self.sha+".gz");f.write_bytes(gzip.compress(b"different original"))
        v=self.run_audit()
        self.assertEqual((v["status"],v["reloaded"],v["raw_archive_verification"]["counts"]),("FAILED",1,{"digest_mismatch":1}))
        f.unlink()
        self.assertEqual(self.run_audit()["raw_archive_verification"]["counts"],{"unavailable":1})
        record(self.c,"synthetic","demo","no-source",self.q,"SAT",[],"isolated")
        v=reload_solver_models(self.c,"synthetic",diagnostics_only=True,raw_dir=self.root)
        self.assertEqual((v["status"],v["source_bound_diagnostics"],v["raw_archive_verification"]["status"]),("FAILED",0,"NO_BOUND_SOURCE"))

    def test_missing_source_at_recording_never_claims_verified_but_other_rows_survive(self):
        result=record(self.c,"exam","row","dangling",self.q,"SAT",["missing-id"],"unknown")
        self.assertEqual((result["status"],result["matched"],result["reason"]),("UNKNOWN",False,"unverified_diagnostic_evidence"))
        self.assertNotIn("witness",result)
        r=self.run_audit(False)
        self.assertEqual((r["status"],r["reloaded"],r["failed"]),("FAILED",1,1))

    def test_matching_the_stored_answer_does_not_erase_an_unmet_expectation(self):
        record(self.c,"bad-query","row","wrong-expectation",self.q,"UNSAT",[self.eid],"isolated mismatch")
        result=reload_solver_models(self.c,"bad-query",diagnostics_only=True)
        self.assertEqual((result["status"],result["reloaded"],result["details"][0]["reason"]),("FAILED",0,"diagnostic_expectation_unmet"))

    def test_legacy_models_are_not_rebranded_as_source_bound(self):
        self.c.execute("UPDATE solver_results SET id='legacy',details='{}'")
        self.assertEqual(reload_solver_models(self.c,"exam")["reloaded"],1)
        r=self.run_audit(False)
        self.assertEqual((r["status"],r["bound_diagnostics"],r["other_rows"]),("FAILED",0,1))
