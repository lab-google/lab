import tempfile, unittest
from pathlib import Path
from fractions import Fraction as F
from core.db import connect,source,document,section,evidence,counts,check
from core.ir import Rule,solve,replay

class StoreTests(unittest.TestCase):
    def test_schema_version_restore(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"lab.sqlite"
            c=connect(p);source(c,"test","https://example.org","test")
            a,new=document(c,"test","law",{"x":1},"h")
            self.assertTrue(new)
            sid=section(c,a,"art1","text");evidence(c,a,"art1","text",sid)
            self.assertEqual(document(c,"test","law",{"x":1},"h"),(a,False))
            c.commit();c.close()
            c=connect(p);b,new=document(c,"test","law",{"x":2},"h2")
            self.assertTrue(new);self.assertNotEqual(a,b)
            self.assertEqual(counts(c)["documents"],2)
            self.assertEqual(c.execute("SELECT count(*) FROM documents WHERE system_to IS NULL").fetchone()[0],1)
            check(c);c.close()

def r(id,src,dst,rate,**kw):
    return Rule(id,{src:F(1)},{dst:F(rate)},F(1),F(100),kw.pop("uses",1),"synthetic",kw.pop("eligibility","TRUE"),kw.pop("costs_known",True),**kw)

class SolverTests(unittest.TestCase):
    def test_hidden_routes(self):
        for i in range(100):
            # Positive and nonpositive worlds, distractor and arbitrary ordering.
            rules=[r("a","cash","token",2),r("b","token","cash",F(3,4) if i%2==0 else F(1,2)),r("c","cash","junk",1)]
            rules=rules[i%3:]+rules[:i%3]
            result=solve(rules,{"cash":10},"cash",3)
            self.assertEqual(result["status"],"SAT" if i%2==0 else "UNSAT")
            if i%2==0:self.assertEqual(result["replay"],"MATCH")
    def test_unknown_and_shared_limit(self):
        rules=[r("a","cash","token",2,group="first"),r("b","token","cash",1,group="first")]
        self.assertEqual(solve(rules,{"cash":10},"cash",2)["status"],"UNSAT")
        rules=[r("a","cash","token",2,eligibility="UNKNOWN"),r("b","token","cash",1)]
        self.assertEqual(solve(rules,{"cash":10},"cash",2)["status"],"UNSAT")
        self.assertEqual(solve(rules,{"cash":10},"cash",2,strict=False)["status"],"SAT")
    def test_multi_input(self):
        rules=[r("a","cash","token",2),r("b","cash","other",1),Rule("c",{"token":F(2),"other":F(1)},{"cash":F(4)},F(1),F(10),1,"synthetic","TRUE",True)]
        self.assertEqual(solve(rules,{"cash":10},"cash",3)["status"],"SAT")
    def test_replay_rejects(self):
        a=r("a","cash","token",2)
        with self.assertRaises(ValueError):replay({"a":a},{"cash":10},[("a",11)])
if __name__=="__main__":unittest.main()
