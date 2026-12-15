"""Run the same repo regression suite before any hosted publication."""
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

def discover(root=ROOT):
    return unittest.TestLoader().discover(str(root),pattern="test_*.py",top_level_dir=str(root))

def run(root=ROOT):
    suite=discover(root)
    count=suite.countTestCases()
    print(f"LAB_REGRESSION_SUITE discovered={count}",flush=True)
    if count==0:raise SystemExit("Refusing to pass an empty regression suite")
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()

if __name__=="__main__":
    raise SystemExit(0 if run() else 1)
