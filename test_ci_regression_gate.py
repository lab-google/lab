from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parent

class RegressionGateTests(unittest.TestCase):
    def test_persistent_and_validation_share_prepublication_suite(self):
        for name,following in (("database.yml","Verify Drive and restore database"),
                               ("lab.yml","Verify storage and restore state")):
            workflow=(ROOT/".github"/"workflows"/name).read_text()
            gate="python -m tools.run_regressions"
            self.assertIn(gate,workflow)
            self.assertLess(workflow.index(gate),workflow.index(following))
            self.assertIn("tools/run_regressions.py",workflow)
        db=(ROOT/".github"/"workflows"/"database.yml").read_text()
        self.assertIn("'test_*.py'",db)
        self.assertIn("'requirements.txt'",db)
        self.assertIn("python -m core.run_acceptance",db)
    def test_new_test_file_discovered_and_failures_propagate(self):
        import textwrap
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            (p/"test_future_adapter.py").write_text(textwrap.dedent("""
                import unittest
                class FutureTest(unittest.TestCase):
                    def test_timeout(self):
                        self.fail('fixture failure')
            """))
            x=subprocess.run([sys.executable,"-c",
                "import sys;from pathlib import Path;from tools.run_regressions import run;raise SystemExit(not run(Path(sys.argv[1])))",d],
                cwd=ROOT,capture_output=True,text=True)
            self.assertEqual(x.returncode,1)
            self.assertIn("discovered=1",x.stdout)
            self.assertIn("fixture failure",x.stderr)
            (p/"test_future_adapter.py").unlink()
            x=subprocess.run([sys.executable,"-c",
                "import sys;from pathlib import Path;from tools.run_regressions import run;run(Path(sys.argv[1]))",d],
                cwd=ROOT,capture_output=True,text=True)
            self.assertEqual(x.returncode,1)
            self.assertIn("empty regression suite",x.stderr)
