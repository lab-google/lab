"""Stored Decision IR must still refer to the source records originally used."""
from contextlib import closing
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.db import canonical, connect, digest, document, evidence, section, source
from core.decision import C, N, O, V, analyze, profit_ir
from core.decision_query import detail, list_decisions
from core.decision_replay import audit
from core.rehydrate import reload_solver_models


class DecisionEvidenceBindingTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        c = self.c = self.enterContext(closing(connect(self.folder/"decision.sqlite")))
        self.rows = []
        for i in (1, 2):
            sid = f"fixture-{i}"
            uri = f"https://example.org/source/{i}"
            raw = f"source fixture {i}".encode()
            h = digest(raw)
            source(c, sid, uri, "test")
            doc, _ = document(c, sid, "publication", {"edition": 1}, h, {"source_url": uri})
            sec = section(c, doc, f"line:{i}", f"原始行內容 {i}")
            eid = evidence(c, doc, f"line:{i}#col:1", f"行內容 {i}", sec)
            path = self.folder/(h+".gz")
            path.write_bytes(gzip.compress(raw, mtime=0))
            self.rows.append((sid, doc, sec, eid, path))
        ids = [r[3] for r in self.rows]
        self.ir = profit_ir(variables={"v":"int"}, constraints=[C(O("eq",V("v"),N(42)), ids)],
                            objective=V("v"), evidence=ids, scope="HISTORICAL", missing=["cash not observed"])
        self.did = analyze(c,"run","fixture","case",self.ir)["decision_id"]

    def test_source_identity_and_text_cannot_drift_under_unchanged_model(self):
        sid, doc, sec, eid, _ = self.rows[0]
        mutations = [
            ("UPDATE document_sections SET text=? WHERE id=?", ("replacement", sec)),
            ("UPDATE document_sections SET locator=? WHERE id=?", ("other:source:row", sec)),
            ("UPDATE evidence SET section_id=? WHERE id=?", (self.rows[1][2], eid)),
            ("UPDATE evidence SET excerpt=? WHERE id=?", ("new quote", eid)),
            ("UPDATE documents SET metadata=? WHERE id=?", ('{"source_url":"https://example.org/elsewhere"}', doc)),
            ("UPDATE documents SET raw_sha256=? WHERE id=?", (digest("other raw source"), doc)),
        ]
        for sql,args in mutations:
            with self.subTest(sql=sql):
                self.c.execute("SAVEPOINT trial")
                self.c.execute(sql,args)
                self.assertEqual(reload_solver_models(self.c,"run")["status"], "PASS")
                self.assertEqual(audit(self.c,"run")["status"], "FAILED")
                self.assertEqual(list_decisions(self.c,"run")["decisions"][0]["classification"], "INVALID_RECORD")
                with self.assertRaisesRegex(ValueError, "invalid evidence|decision evidence binding mismatch"):
                    detail(self.c,self.did)
                self.c.execute("ROLLBACK TO trial")
                self.c.execute("RELEASE trial")

    def test_archive_matches_even_when_evidence_is_paginated_then_refuses_loss_or_replacement(self):
        bound = detail(self.c,self.did,evidence_limit=1, raw_dir=self.folder)
        self.assertEqual(bound["sqlite_evidence_binding"], "MATCH")
        self.assertEqual(bound["raw_archive_verification"]["counts"], {"matched":2})
        self.assertEqual(len(bound["evidence"]), 1)
        path = self.rows[1][-1]
        path.unlink()
        missing = detail(self.c,self.did,raw_dir=self.folder)
        self.assertEqual(missing["status"], "RAW_EVIDENCE_UNVERIFIED")
        self.assertNotIn("results", missing)
        path.write_bytes(gzip.compress(b"another valid file"))
        changed = detail(self.c,self.did,raw_dir=self.folder)
        self.assertEqual(changed["raw_archive_verification"]["counts"], {"matched":1,"digest_mismatch":1})
        path.write_bytes(b"not gzip")
        self.assertEqual(detail(self.c,self.did,raw_dir=self.folder)["raw_archive_verification"]["counts"]["unreadable"],1)

    def test_lifecycle_change_is_not_historical_content_rebinding(self):
        sid, _, _, _, _ = self.rows[0]
        source(self.c,sid,"https://example.org/retired","test","FAILED")
        document(self.c,sid,"publication",{"edition":2},digest("new source bytes"))
        found = detail(self.c,self.did,raw_dir=self.folder)
        self.assertEqual(found["evidence_states"]["historical_or_missing"],1)
        self.assertEqual(found["sqlite_evidence_binding"],"MATCH")
        old_url = next(v["url"] for v in found["evidence"] if v["source_id"]==sid)
        self.assertEqual(old_url,"https://example.org/source/1")

    def test_stripping_just_binding_from_ir_does_not_downgrade_new_receipt(self):
        self.c.execute("UPDATE decision_ir SET payload=?,sha256=? WHERE id=?",(canonical(self.ir),digest(self.ir),self.did))
        self.assertEqual(audit(self.c,"run")["details"][0]["reason"],"result IR binding mismatch")
        with self.assertRaisesRegex(ValueError, "result IR binding mismatch"):
            detail(self.c,self.did)
