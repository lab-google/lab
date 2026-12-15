import unittest
from lab import best_choice, compare_rates, quotes, evaluate_rules
from bs4 import BeautifulSoup

class Tests(unittest.TestCase):
    def test_solver(self):
        self.assertEqual(best_choice([-2,3,1])["value"],3)
    def test_comparison(self):
        rows=[dict(source="a",currency="USD",kind="spot",bid="30",ask="31",source_time="2026/12/15 10:01"),
              dict(source="b",currency="USD",kind="spot",bid="32",ask="33",source_time="2026/12/15 10:05")]
        r=compare_rates(rows)
        self.assertEqual(r["comparisons"],2)
        self.assertEqual(r["results"][0]["difference_per_unit"],"1")
        self.assertEqual(r["results"][0]["status"],"CONDITIONAL")
    def test_no_missing_assumptions(self):
        self.assertEqual(evaluate_rules({})["status"],"UNKNOWN")
    def test_parser(self):
        html="<table><tr><td>USD (USD)</td><td>30.1</td><td>30.2</td><td>---</td><td>---</td></tr></table>"
        meta=dict(id="test",layout="spot_first",source_time=None)
        q=quotes(meta,BeautifulSoup(html,"html.parser"))
        self.assertEqual(len(q),1)
        self.assertEqual(q[0]["ask"],"30.2")

    def test_terms_missing(self):
        from terms import evaluate
        from datetime import date
        self.assertEqual(evaluate({}, date(2026,12,15), best_choice)["status"],"UNKNOWN")

if __name__=="__main__":
    unittest.main()
