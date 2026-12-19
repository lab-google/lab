"""Exercise the HF persistence contract against an in-memory, credential-free bucket."""
import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import zstandard as zstd
from core.db import connect, digest, source
from tools import hf_storage as hf


class FakeBucket:
    def __init__(self):
        self.files = {}
        self.puts = []
        self.fail_on = None

    def existing(self, paths):
        return set(paths) & self.files.keys()

    def list(self, prefix):
        return [p for p in self.files if p.startswith(prefix + "/")]

    def get(self, remote, dest):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(self.files[remote])

    def put(self, remote, source):
        if remote == self.fail_on:
            raise OSError("simulated upload failure")
        self.puts.append(remote)
        self.files[remote] = Path(source).read_bytes()

    def delete(self, paths):
        for p in paths:
            del self.files[p]


class RestoreStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.target = self.root / "lab.sqlite"
        self.write_db(self.target, "previous")
        self.prior = self.target.read_bytes()
        self.bucket = FakeBucket()

    @staticmethod
    def write_db(path, name):
        c = connect(path)
        source(c, name, "https://example.invalid", "test")
        c.commit()
        c.close()

    def install(self, raw, compressed=None):
        h = digest(raw)
        blob = zstd.ZstdCompressor().compress(raw) if compressed is None else compressed
        remote = "database/snapshots/" + h + ".sqlite.zst"
        self.bucket.files[remote] = blob
        self.bucket.files[hf.MANIFEST] = hf.json_bytes({"format": 1, "path": remote,
            "sha256": h, "compressed_sha256": digest(blob)})

    def assert_retained(self):
        with self.assertRaises(Exception):
            hf.restore_database(self.bucket, self.target)
        self.assertEqual(self.target.read_bytes(), self.prior)
        self.assertFalse(list(self.root.glob(".lab-restore.*")))

    def test_missing_manifest_does_not_initialize(self):
        self.assert_retained()

    def test_truncated_compressed_payload_with_matching_checksum(self):
        data = b"partial payload"
        self.install(data, zstd.ZstdCompressor().compress(data)[:-4])
        self.assert_retained()

    def test_invalid_sqlite_with_matching_hash(self):
        self.install(b"not a SQLite DB")
        self.assert_retained()

    def test_wrong_schema_or_broken_references_retains_previous(self):
        p = self.root / "wrong.sqlite"
        c = sqlite3.connect(p)
        c.execute("CREATE TABLE unrelated(x)")
        c.close()
        self.install(p.read_bytes())
        self.assert_retained()
        p = self.root / "broken.sqlite"
        self.write_db(p, "other")
        c = sqlite3.connect(p)
        c.execute("INSERT INTO documents VALUES('1','missing','1','1','1','1',NULL,NULL,NULL,'{}')")
        c.commit()
        c.close()
        self.install(p.read_bytes())
        self.assert_retained()

    def test_named_core_tables_without_required_columns(self):
        p = self.root / "wrong.sqlite"
        c = sqlite3.connect(p)
        c.executescript("CREATE TABLE sources(id); CREATE TABLE documents(id); "
                        "CREATE TABLE document_sections(id); CREATE TABLE solver_results(id);")
        c.close()
        self.install(p.read_bytes())
        self.assert_retained()

    def test_valid_snapshot_active_journal_guard(self):
        p = self.root / "new.sqlite"
        self.write_db(p, "recovered")
        self.install(p.read_bytes())
        journal = Path(str(self.target) + "-wal")
        journal.touch()
        self.assert_retained()
        journal.unlink()
        hf.restore_database(self.bucket, self.target)
        self.assertEqual(self.target.read_bytes(), p.read_bytes())

    def test_publish_dedupe_and_retire_previous_only_after_verified_manifest(self):
        hf.publish_database(self.bucket, self.target, allow_initial=True)
        old = hf.manifest(self.bucket)
        puts = len(self.bucket.puts)
        self.assertFalse(hf.publish_database(self.bucket, self.target))
        self.assertEqual(len(self.bucket.puts), puts)
        self.write_db(self.target, "new")
        self.bucket.fail_on = hf.MANIFEST
        with self.assertRaises(OSError):
            hf.publish_database(self.bucket, self.target)
        self.assertEqual(hf.manifest(self.bucket), old)
        self.assertIn(old["path"], self.bucket.files)
        self.bucket.fail_on = None
        hf.publish_database(self.bucket, self.target)
        new = hf.manifest(self.bucket)
        self.assertNotEqual(old, new)
        self.assertEqual(self.bucket.list("database/snapshots"), [new["path"]])

    def test_content_addressed_evidence_skip_duplicates_and_unreferenced(self):
        raw = b"original source data"
        sha = digest(raw)
        f = self.root / (sha + ".gz")
        f.write_bytes(gzip.compress(raw, mtime=0))
        unrelated = self.root / (digest(b"other") + ".gz")
        unrelated.write_bytes(gzip.compress(b"other", mtime=0))
        self.assertEqual(hf.evidence_upload(self.bucket, [f, unrelated], {sha}), 1)
        self.assertEqual(hf.evidence_upload(self.bucket, [f], {sha}), 0)
        self.assertEqual(len(self.bucket.files), 1)
        folder = self.root / "raw"
        self.assertEqual(hf.restore_evidence(self.bucket, {sha}, folder), set())
        self.assertEqual(gzip.decompress((folder / f.name).read_bytes()), raw)
        self.assertEqual(hf.restore_evidence(self.bucket, {digest(b"absent")}, folder), {digest(b"absent")})

    def test_invalid_evidence_is_not_uploaded(self):
        fake = self.root / (digest(b"expected") + ".gz")
        fake.write_bytes(gzip.compress(b"bad"))
        with self.assertRaises(ValueError):
            hf.evidence_upload(self.bucket, [fake], {digest(b"expected")})
        self.assertFalse(self.bucket.files)
