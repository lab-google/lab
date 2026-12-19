"""Migration and handoff behavior; all remote objects are local fixtures."""
import gzip
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.db import connect, digest, source, document
from tools import hf_storage as hf, migrate_drive_to_hf as migration
from test_database_restore import FakeBucket


class LegacyMigration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.oldcwd = Path.cwd()
        self.addCleanup(os.chdir, self.oldcwd)
        os.chdir(self.tmp.name)
        self.remote = FakeBucket()
        self.raw = b"one official source"
        self.h = digest(self.raw)
        c = connect("legacy.db")
        source(c, "s", "https://example.invalid", "test")
        document(c, "s", "d", "data", self.h)
        c.commit()
        c.close()
        archive = gzip.compress(Path("legacy.db").read_bytes())
        self.files = {
            "database/manifest.json": hf.json_bytes({"version": "1-1", "sha256": digest(archive)}),
            "database/versions/1-1.sqlite.gz": archive,
            "state/latest/catalog.json": b"{}",
            "semantic-batches/1-1/input-0.json": b"{}",
            "runs/2026-12-19/1-1/run.tar.gz": b"fixture",
        }
        self.downloaded = []
        parent = self

        class Drive:
            def __init__(self, directory):
                pass

            def list(self):
                return set(parent.files)

            def download(self, remote, local):
                parent.downloaded.append(remote)
                Path(local).write_bytes(parent.files[remote])

            def extract(self, remote, wanted, directory):
                parent.downloaded.append(remote)
                f = Path(directory) / (parent.h + ".gz")
                f.write_bytes(gzip.compress(parent.raw))
                return [f] if parent.h in wanted else []

        self.drive = Drive

    def test_import_only_latest_and_unique_referenced_evidence_and_resume(self):
        with patch.object(migration, "Drive", self.drive), patch.object(migration, "Bucket", return_value=self.remote):
            migration.migrate(1)
            self.assertTrue(hf.manifest(self.remote))
            self.assertEqual(hf.db_hashes(), {self.h})
            self.assertIn(hf.evidence_path(self.h), self.remote.files)
            self.assertIn("state/catalog.json", self.remote.files)
            self.assertIn("semantic-batches/1-1/input-0.json", self.remote.files)
            self.assertTrue(hf.read_json(self.remote, migration.PROGRESS)["complete"])
            self.assertEqual(len(self.remote.list("database/snapshots")), 1)
            self.assertFalse(self.remote.list("runs"))
            previous = list(self.downloaded)
            migration.migrate(1)
            self.assertEqual(self.downloaded, previous)

    def test_semantic_batches_removed_only_after_durable_import(self):
        c = connect(hf.DB)
        c.execute("CREATE TABLE semantic_batch_imports(batch_id TEXT PRIMARY KEY)")
        c.execute("INSERT INTO semantic_batch_imports VALUES ('1-1')")
        c.commit()
        c.close()
        self.remote.files.update({"semantic-batches/1-1/input-0.json": b"old",
                                  "semantic-batches/2-1/input-0.json": b"pending"})
        hf.prune_imported(self.remote)
        self.assertNotIn("semantic-batches/1-1/input-0.json", self.remote.files)
        self.assertIn("semantic-batches/2-1/input-0.json", self.remote.files)
