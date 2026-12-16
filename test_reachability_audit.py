import unittest
from fractions import Fraction as F
from core.planner import Action,Limit
from core.reachability_audit import diagnose

def action(id,domain,inp,out):
    return Action(id,domain,("fixture",),{inp:F(1)},{out:F(1)},F(1),F(1),Limit(id,1,F(1)),closes=0)

class ReachabilityAuditTests(unittest.TestCase):
    def test_distinct_accounts_not_joined_by_currency(self):
        a=action("a","bank","bank_a:TWD","reward:A")
        b=action("b","merchant","bank_b:TWD","item:B")
        c=action("c","merchant","reward:A","item:C")
        groups={"source_groups":{"a":["a.example"],"b":["b.example"],"c":["c.example"]}}
        result=diagnose([a,b,c],"bank_a:TWD",groups)["conditional"]
        self.assertEqual(result["reachable_actions"],2)
        self.assertEqual(result["reachable_domains"],["bank","merchant"])
        self.assertFalse(result["cross_domain_minimum_met"])
        self.assertEqual(result["missing_input_resources"],[{"resource":"bank_b:TWD","blocked_action_count":1}])
        self.assertEqual(result["blocked_domains"],{"merchant":1})
    def test_explicit_bridge_changes_only_structural_reachability(self):
        a=action("a","bank","bank_a:TWD","bank_b:TWD")
        b=action("b","merchant","bank_b:TWD","item:B")
        r=diagnose([a,b],"bank_a:TWD",{"source_groups":{"a":["a.example"],"b":["b.example","c.example"]}})
        self.assertTrue(r["conditional"]["cross_domain_minimum_met"])
        self.assertEqual(r["conditional"]["unreachable_actions"],0)
        self.assertEqual(r["strict"]["reachable_actions"],0)
