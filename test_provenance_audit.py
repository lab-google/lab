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

    def test_empty_database_is_not_complete(self):
        with TemporaryDirectory() as tmp:
            c = connect(Path(tmp) / "lab.sqlite")
            self.assertEqual(audit(c)["status"], "INCOMPLETE_METADATA")
            c.close()
