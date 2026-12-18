import unittest
from datetime import datetime,timedelta,timezone
from core.action_store import action_rejection,init,load
from core.db import connect,digest,document,evidence,section,source
from core.domain_actions import save
from core.review import REQUIRED,validate_review


class TemporalKnowledge(unittest.TestCase):
    def setUp(self):
        self.c=connect(":memory:");self.addCleanup(self.c.close);init(self.c)
        source(self.c,"test-source","https://example.invalid/research","research")
        self.doc,_=document(self.c,"test-source","public",{"archive":1},digest("observed"))
        loc=section(self.c,self.doc,"one","Official data fixture placeholder")
        self.ev=evidence(self.c,self.doc,"one","Official data fixture",loc)
        self.id=save(self.c,self.ev,"archive_note",{"domain":"research","inputs":{"archive:input":"1"},
            "outputs":{"archive:verified":"1"},"minimum":"1","maximum":"1","opens":0,"closes":0,
            "limit":{"id":"source-receipt","max_uses":1,"max_volume":"1"}})
        self.a=load(self.c,[self.id])[0]
        self.base=datetime(2026,12,18,tzinfo=timezone.utc)
        self.c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(self.base.isoformat(),self.doc))
        self.c.execute("UPDATE rules SET system_from=? WHERE id=?",((self.base+timedelta(seconds=1)).isoformat(),self.id))
        self.c.execute("UPDATE action_ir SET created_at=? WHERE id=?",((self.base+timedelta(seconds=2)).isoformat(),self.id))

    def test_cutoff_distinguishes_captured_source_registered_rule_and_created_action(self):
        c=self.c;start=self.base
        self.assertEqual(action_rejection(c,self.a,start-timedelta(microseconds=1)),"EVIDENCE_NOT_KNOWN_AT_QUERY")
        self.assertEqual(action_rejection(c,self.a,start),"RULE_NOT_KNOWN_AT_QUERY")
        self.assertEqual(action_rejection(c,self.a,start+timedelta(seconds=1)),"ACTION_NOT_KNOWN_AT_QUERY")
        self.assertIsNone(action_rejection(c,self.a,start+timedelta(seconds=2)))
        c.execute("UPDATE documents SET fetched_at='2026-12-18T00:00:00' WHERE id=?",(self.doc,))
        self.assertEqual(action_rejection(c,self.a,start+timedelta(seconds=2)),"EVIDENCE_CAPTURE_UNVERIFIED")

    def test_review_cannot_predate_its_action_and_quoted_source(self):
        c=self.c;start=self.base;at=start+timedelta(seconds=4)
        h,=c.execute("SELECT version_hash FROM action_ir WHERE id=?",(self.id,)).fetchone()
        proof={"id":self.ev,"document_sha256":digest({"archive":1}),"quote":"Official data fixture"}
        obj={"action_id":self.id,"action_hash":h,"reviewer":"test only","reviewed_at":start.isoformat(),
             "valid_until":(start+timedelta(days=1)).isoformat(),
             "obligations":{k:{"status":"VERIFIED","evidence":[proof],"basis":"isolated"} for k in REQUIRED},
             "policy_ids":[]}
        with self.assertRaisesRegex(ValueError,"action version not yet recorded"):validate_review(c,obj,at)
        obj["reviewed_at"]=(start+timedelta(seconds=2)).isoformat()
        c.execute("UPDATE documents SET fetched_at=? WHERE id=?",((start+timedelta(seconds=3)).isoformat(),self.doc))
        with self.assertRaisesRegex(ValueError,"source version/span invalid"):validate_review(c,obj,at)
        obj["reviewed_at"]=(start+timedelta(seconds=3)).isoformat()
        self.assertTrue(validate_review(c,obj,at))

    def test_planner_freezes_time_after_registering_fresh_actions(self):
        from unittest.mock import patch
        from core.action_store import run_planner
        from core.db import now
        def simulated_collection(c,allowed,opened_at):
            assembled=now()
            c.execute("UPDATE rules SET system_from=? WHERE id=?",(assembled,self.id))
            c.execute("UPDATE action_ir SET created_at=? WHERE id=?",(assembled,self.id))
            return [self.id]
        with patch("core.action_store.market_actions",side_effect=simulated_collection):
            report=run_planner(self.c,"new-actions",{"test-source":{"stored_rules_loaded":1}})
        self.assertEqual(report["input_filter"]["eligible"],1)
