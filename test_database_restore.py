"""Exercise the actual storage shell script with a local, credential-free remote."""
import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from core.db import connect,digest,source
SCRIPT=Path(__file__).resolve().with_name("database_store.sh")
FAKE="""#!/usr/bin/env python3
import pathlib,shutil,sys
a=sys.argv[1:]
i=8
cmd=a[i]
if cmd == 'lsf': print('manifest.json')
elif cmd == 'copyto': shutil.copyfile(pathlib.Path('local-remote')/a[i+1].split('/')[-1],a[i+2])
"""

class RestoreStorage(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for p in ("bin","state","runner","local-remote"):(self.root/p).mkdir()
        fake=self.root/"bin"/"rclone"
        fake.write_text(FAKE);fake.chmod(0o755)
        self.env={**os.environ,"PATH":str(fake.parent)+os.pathsep+os.environ["PATH"],
                  "RUNNER_TEMP":str(self.root/"runner"),"LAB_DRIVE_FOLDER_ID":"local-fixture",
                  "GITHUB_RUN_ID":"1","GITHUB_RUN_ATTEMPT":"1"}
        self.target=self.root/"state"/"lab.sqlite"
        self.write_db(self.target,"previous")
        self.prior=self.target.read_bytes()

    @staticmethod
    def write_db(path,name):
        c=connect(path)
        source(c,name,"https://example.invalid","test")
        c.commit();c.close()

    def restore(self,payload):
        remote=self.root/"local-remote"
        (remote/"1-1.sqlite.gz").write_bytes(payload)
        (remote/"manifest.json").write_text(json.dumps({"version":"1-1","sha256":digest(payload)}))
        return subprocess.run(["bash",str(SCRIPT),"restore"],cwd=self.root,env=self.env,
                              capture_output=True,text=True,timeout=10)

    def assert_retained(self,result,message):
        self.assertNotEqual(result.returncode,0)
        self.assertIn(message,result.stderr)
        self.assertEqual(self.target.read_bytes(),self.prior)
        self.assertFalse(list(self.target.parent.glob(".lab-restore.*")))
        self.assertNotIn("restored and verified",result.stdout)

    def test_truncated_gzip_with_matching_manifest_retains_previous(self):
        self.assert_retained(self.restore(gzip.compress(b"partial payload")[:-4]),"decompression failed")

    def test_valid_gzip_with_invalid_sqlite_retains_previous(self):
        self.assert_retained(self.restore(gzip.compress(b"not a SQLite DB")),"valid LAB database")

    def test_wrong_schema_or_broken_references_retain_previous(self):
        p=self.root/"wrong.sqlite"
        c=sqlite3.connect(p);c.execute("CREATE TABLE unrelated(x)");c.close()
        self.assert_retained(self.restore(gzip.compress(p.read_bytes())),"valid LAB database")
        p=self.root/"broken.sqlite";self.write_db(p,"old")
        c=sqlite3.connect(p)
        c.execute("INSERT INTO documents VALUES('1','missing','1','1','1','1',NULL,NULL,NULL,'{}')")
        c.commit();c.close()
        self.assert_retained(self.restore(gzip.compress(p.read_bytes())),"valid LAB database")

    def test_named_core_tables_without_required_columns_retain_previous(self):
        p=self.root/"incompatible.sqlite"
        c=sqlite3.connect(p)
        c.executescript("CREATE TABLE sources(id); CREATE TABLE documents(id); "
                        "CREATE TABLE document_sections(id); CREATE TABLE solver_results(id);")
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchall(),[("ok",)])
        c.close()
        self.assert_retained(self.restore(gzip.compress(p.read_bytes())),"valid LAB database")

    def test_valid_standalone_snapshot_activates_but_existing_journal_is_retained(self):
        p=self.root/"new.sqlite";self.write_db(p,"recovered")
        payload=gzip.compress(p.read_bytes())
        pending=self.target.with_name("lab.sqlite-wal")
        pending.touch()
        self.assert_retained(self.restore(payload),"prior file retained")
        pending.unlink()
        result=self.restore(payload)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("restored and verified",result.stdout)
        self.assertEqual(self.target.read_bytes(),p.read_bytes())
        self.assertFalse(list(self.target.parent.glob(".lab-restore.*")))
