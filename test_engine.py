import unittest
from fractions import Fraction as F
from engine import Edge, solve, assess, enumerate_paths
from market import structural_markets, extract_catalog

def e(i,a,b,r,c=1000,**kw):
    return Edge(i,a,b,F(r),F(c),"synthetic",**kw)

class EngineTests(unittest.TestCase):
    def test_unknown_sequence_and_amount(self):
        es=[e("noise","T","D",1),e("b","A","B",3),e("c","B","T","1/5"),e("a","T","A",2)]
        r=solve(es,"T",3)
        self.assertEqual(r["status"],"SAT")
        self.assertEqual(r["route"],["a","b","c"])
        self.assertGreater(F(r["gain_per_round"]),0)
        self.assertEqual(r["replay"],"MATCH")
    def test_one_time_not_repeatable(self):
        es=[e("a","T","A",2,max_uses=1),e("b","A","T",1)]
        self.assertEqual(solve(es,"T",2,rounds=1)["status"],"SAT")
        self.assertEqual(solve(es,"T",2,rounds=2)["status"],"UNSAT")
    def test_shared_depth(self):
        es=[e("a","T","A",2,c=1),e("b","A","T",1)]
        self.assertEqual(solve(es,"T",2,rounds=2)["status"],"UNSAT")
    def test_fee_removes_difference(self):
        es=[e("a","T","A",1,fee=F("1/100")),e("b","A","T","101/100",fee=F("1/100"))]
        self.assertEqual(solve(es,"T",2,mode="gross")["status"],"SAT")
        self.assertEqual(solve(es,"T",2,mode="fee")["status"],"UNSAT")
        self.assertEqual(solve(es,"T",2,mode="strict")["status"],"NO_MODEL")
    def test_no_free_transfer(self):
        es=[e("a","v1:T","v1:A",2),e("b","v2:A","v1:T",1)]
        self.assertEqual(solve(es,"v1:T",2)["status"],"UNSAT")
    def test_unknown_not_strict(self):
        es=[e("a","T","A",2,fee=F(0)),e("b","A","T",1,fee=F(0))]
        self.assertEqual(solve(es,"T",2,mode="strict")["status"],"NO_MODEL")
    def test_false_excluded(self):
        es=[e("a","T","A",2,eligible=False),e("b","A","T",1)]
        self.assertEqual(solve(es,"T",2)["status"],"UNSAT")
    def test_dynamic_topology(self):
        rows=[dict(market="x",base="A",quote="TWD"),dict(market="y",base="B",quote="A"),
              dict(market="z",base="B",quote="TWD"),dict(market="other",base="C",quote="D")]
        found,multi,cut=structural_markets(rows)
        self.assertEqual(found,{"x","y","z"})
        self.assertEqual(multi,found)
        self.assertFalse(cut)
    def test_catalog(self):
        data={"data":[dict(pair="a_twd",base="a",quote="twd",maintain=False),
                      dict(pair="b_twd",base="b",quote="twd",maintain=True)]}
        self.assertEqual(len(extract_catalog("bitopro",data)),1)
    def test_lot_and_withdrawal(self):
        es=[e("a","T","A",2,fee=F(0),lot_out=F(1),minimum=F(5)),
            e("b","A","T",1,fee=F(0),lot_in=F(1))]
        r=solve(es,"T",2,mode="fee",budget=F(10),cash_cost=F(15))
        self.assertEqual(r["status"],"SAT")
        self.assertGreater(F(r["after_specified_cash_cost"]),0)
        self.assertGreaterEqual(F(r["principal"]),5)
        self.assertEqual(solve(es,"T",2,mode="fee",budget=F(10),cash_cost=F(20))["status"],"UNSAT")
    def test_no_positive(self):
        r=assess([e("a","T","A",1),e("b","A","T","9/10")],"T")
        self.assertEqual(r["gross_positive_cycles"],0)
        self.assertEqual(r["checked"][0]["status"],"UNSAT")

if __name__=="__main__":
    unittest.main()
