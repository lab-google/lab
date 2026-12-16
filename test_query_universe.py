import tempfile
from pathlib import Path
import unittest
from core.action_store import init
from core.db import connect,document,evidence,source,task
from core.domain_actions import campaign_action
from core.query import universe

class QueryUniverse(unittest.TestCase):
    def test_latest_empty_plan_never_revives_a_prior_still_current_action(self):
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"lab.sqlite")
            self.addCleanup(c.close)
            init(c)
            source(c,"test","https://example.invalid","bank")
            doc,_=document(c,"test","campaign","rule","fixture")
            aid=campaign_action(c,evidence(c,doc,"rule","fixture"),{"rate":"1/100","period_cap":"50"})
            c.execute("INSERT INTO run_action_set VALUES (?,?)",("older",aid))
            task(c,"older","temporal_planner","PARTIAL_Z3",{})
            task(c,"latest","temporal_planner","FAILED",{})
            self.assertEqual([a.id for a in universe(c,"older")[1]],[aid])
            self.assertEqual(universe(c),("latest",[]))
