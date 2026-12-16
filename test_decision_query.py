import tempfile,unittest
from pathlib import Path
from contextlib import closing
from core.db import connect,source,document,section,evidence,digest,task
from core.decision import V,N,O,C,profit_ir,analyze
from core.query import readonly
from core.decision_query import detail,list_decisions

class DecisionQueryTest(unittest.TestCase):
    def test_readonly_results_evidence_and_empty_latest_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"db.sqlite"
            with closing(connect(path)) as c, c:
                source(c,"fixture","https://example.org/catalog","test")
                d,_=document(c,"fixture","A",{"version":1},digest(b"first"),{"source_url":"https://example.org/A"})
                sec=section(c,d,"row:1","歷史報價：100元")
                ev=evidence(c,d,"row:1","歷史報價：100元",sec)
                ir=profit_ir(variables={"amount":"real"},constraints=[C(O("eq",V("amount"),N(100)),[ev])],
                    objective=V("amount"),evidence=[ev],scope="HISTORICAL",missing=["actual income"])
                did=analyze(c,"first","fixture","one",ir)["decision_id"]
                task(c,"first","temporal_planner","PARTIAL_Z3",{})
            r=readonly(path)
            try:
                self.assertEqual(list_decisions(r)["total"],1)
                found=detail(r,did)
                self.assertEqual(found["classification"],"POSITIVE_WITHIN_SCOPE")
                self.assertFalse(found["executable_profit"])
                self.assertEqual(found["evidence"][0]["url"],"https://example.org/A")
                self.assertEqual(found["evidence_states"]["current"],1)
                self.assertEqual(found["results"]["positive"]["objective"],"100")
            finally:r.close()
            with closing(connect(path)) as c, c:
                document(c,"fixture","A",{"version":2},digest(b"second"))
                task(c,"next","temporal_planner","FAILED",{})
            r=readonly(path)
            try:
                self.assertEqual(list_decisions(r)["total"],0)
                self.assertEqual(list_decisions(r,"first")["total"],1)
                self.assertEqual(detail(r,did)["evidence_states"]["historical_or_missing"],1)
                self.assertEqual(detail(r,did,evidence_offset=1)["evidence"],[])
                self.assertEqual(detail(r,digest("unknown"))["status"],"NOT_FOUND")
            finally:r.close()
    def test_hash_tamper_never_reported_positive(self):
        with tempfile.TemporaryDirectory() as tmp:
            with closing(connect(Path(tmp)/"db.sqlite")) as c, c:
                c.execute("CREATE TABLE decision_ir(id TEXT,run_id TEXT,domain TEXT,payload TEXT,sha256 TEXT,created_at TEXT)")
                did=digest("decision")
                c.execute("INSERT INTO decision_ir VALUES(?,?,?,?,?,?)",(did,"run","test","{}","wrong","now"))
                self.assertEqual(list_decisions(c,"run")["decisions"][0]["classification"],"INVALID_RECORD")
                with self.assertRaises(ValueError):detail(c,did)

    def test_corrupt_or_incomplete_saved_solver_receipts_are_not_displayed(self):
        import json
        from core.db import canonical
        with tempfile.TemporaryDirectory() as tmp:
            with closing(connect(Path(tmp)/"db.sqlite")) as c, c:
                source(c,"fixture","https://example.org/catalog","test")
                doc,_=document(c,"fixture","A",{"version":1},digest(b"raw"))
                ev=evidence(c,doc,"row:1","歷史觀測")
                ir=profit_ir(variables={"amount":"int"},constraints=[C(O("eq",V("amount"),N(100)),[ev])],
                    objective=V("amount"),evidence=[ev],scope="HISTORICAL",missing=["actual income"])
                did=analyze(c,"run","fixture","one",ir)["decision_id"]
                rid=digest([did,"positive"])
                raw,=c.execute("SELECT details FROM solver_results WHERE id=?",(rid,)).fetchone()
                for broken in ({**json.loads(raw),"objective":"900"}, {**json.loads(raw),"evidence":[]},
                               {**json.loads(raw),"matched":False}):
                    c.execute("UPDATE solver_results SET details=? WHERE id=?",(canonical(broken),rid))
                    self.assertEqual(list_decisions(c,"run")["decisions"][0]["classification"],"INVALID_RECORD")
                    with self.assertRaises(ValueError):detail(c,did)
                c.execute("UPDATE solver_results SET details=? WHERE id=?",(raw,rid))
                c.execute("DELETE FROM decision_results WHERE decision_id=? AND query='nonpositive'",(did,))
                self.assertEqual(list_decisions(c,"run")["decisions"][0]["classification"],"INVALID_RECORD")
