import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core.db import connect, digest, document, section, source
from core.provenance_audit import audit


class ProvenanceAudit(unittest.TestCase):
    def test_exact_catalogue_gap_and_historical_versions_are_distinct(self):
        with TemporaryDirectory() as tmp:
            c = connect(Path(tmp) / "lab.sqlite")
            url = "https://data.example/catalog"
            source(c, "sample", url, "data.example")
            before, _ = document(c, "sample", "A", {"version": 1}, "invalid")
            c.execute("UPDATE documents SET fetched_at='2026-12-15' WHERE id=?", (before,))
            current, _ = document(c, "sample", "A", {"version": 2}, digest(b"raw"),
                                  {"source_url": "https://source.example/A"})
            section(c, current, "Article 1", "Test")
            report = audit(c)
            self.assertEqual(report["status"], "INCOMPLETE_METADATA")
            self.assertEqual(report["all_versions"]["documents"], 2)
            for key in ("catalog_url_only", "missing_or_invalid_hash",
                        "missing_or_invalid_time", "missing_locator"):
                self.assertEqual(report["all_versions"][key], 1)
                self.assertNotIn(key, report["current_versions"])
            self.assertEqual(report["current_by_source"]["sample"]["complete_metadata"], 1)
            self.assertNotIn("example", repr(report))
            c.close()

    def test_foreign_section_cannot_make_an_unlocated_document_complete(self):
        with TemporaryDirectory() as tmp:
            c = connect(Path(tmp) / "lab.sqlite")
            self.addCleanup(c.close)
            source(c, "sample", "https://data.example/catalog", "sample")
            meta = {"source_url": "https://data.example/a"}
            doc, _ = document(c, "sample", "A", "one", digest(b"a"), meta)
            other, _ = document(c, "sample", "B", "two", digest(b"b"), meta)
            loc = section(c, other, "Article 3", "different document")
            c.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?)",
                      ("foreign", doc, loc, "Article 3", "different document", 1))
            counts = audit(c)["current_versions"]
            self.assertEqual(counts["missing_locator"], 1)
            self.assertEqual(counts["complete_metadata"], 1)
            c.execute("UPDATE evidence SET section_id=NULL,locator='page 3' WHERE id='foreign'")
            self.assertEqual(audit(c)["current_versions"]["complete_metadata"], 2)

    def test_empty_database_is_not_complete(self):
        with TemporaryDirectory() as tmp:
            c = connect(Path(tmp) / "lab.sqlite")
            self.assertEqual(audit(c)["status"], "INCOMPLETE_METADATA")
            c.close()
