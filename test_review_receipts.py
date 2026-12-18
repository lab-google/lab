from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from core.action_store import init,invalidate,load
from core.db import canonical,check,connect,digest,document,evidence,now,section,source
from core.domain_actions import save
from core.opportunity_verifier import classify,persist
from core.planner import plan
from core.review import REQUIRED,context_hash,resolve,validate_stored_review

class ReviewReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.c=connect(Path(self.tmp.name)/"lab.sqlite");self.addCleanup(self.c.close);init(self.c)
        source(self.c,"test-rule","https://example.invalid/receipt","test")
        doc,_=document(self.c,"test-rule","current",{"fixture":1},"synthetic")
        quote="Isolated input only"
        sec=section(self.c,doc,"section",quote)
        self.ev=evidence(self.c,doc,"section",quote,sec)
        self.a=self.make_action('2')
        self.b=self.make_action('3')
        self.review_timestamp=now()
        self.proof={"id":self.ev,"document_sha256":digest({"fixture":1}),"quote":quote}
    def make_action(self,multiplier):
        return save(self.c,self.ev,"receipt-"+multiplier,
                    {"domain":"isolated","inputs":{"bank:TWD":"1"},"outputs":{"bank:TWD":multiplier},
                     "minimum":"1","maximum":"1","lot":"1","opens":0,"closes":0,
                     "limit":{"id":"isolated-"+multiplier,"max_uses":1,"max_volume":"1"}})
    def receipt(self,aid):
        h,=self.c.execute("SELECT version_hash FROM action_ir WHERE id=?",(aid,)).fetchone()
        return {"action_id":aid,"action_hash":h,"reviewer":"isolated fixture",
                "reviewed_at":self.review_timestamp,"valid_until":"2090-01-01T00:00:00Z",
                "obligations":{k:{"status":"VERIFIED","basis":"synthetic", "evidence":[self.proof]} for k in REQUIRED},
                "policy_ids":[]}
    def store(self,obj):
        rid=digest(obj)
        self.c.execute("INSERT INTO action_reviews VALUES(?,?,?,?,?,?)",
                       (rid,obj["action_id"],obj["action_hash"],canonical(obj),obj["reviewed_at"],obj["valid_until"]))
        return rid
    def test_receipt_row_and_digest_must_match_the_stored_action(self):
        obj=self.receipt(self.a); rid=self.store(obj)
        self.assertTrue(validate_stored_review(self.c,rid,self.a))
        actions=load(self.c,[self.a,self.b]);self.assertEqual(resolve(self.c,actions)[2],{self.a:rid})
        with self.assertRaisesRegex(ValueError,"bound"):validate_stored_review(self.c,rid,self.b)
        initial_context=context_hash(self.c,[self.a,self.b])
        change=deepcopy(obj);change["obligations"]["full_costs"]["basis"]="changed fixture"
        self.c.execute("UPDATE action_reviews SET payload=? WHERE id=?",(canonical(change),rid))
        self.assertEqual(resolve(self.c,actions)[2],{})
        self.assertNotEqual(context_hash(self.c,[self.a,self.b]),initial_context)
    def test_certificate_classifier_requires_the_same_action_receipt(self):
        ra,rb=[self.store(self.receipt(a)) for a in (self.a,self.b)]
        actions,policies,proofs=resolve(self.c,load(self.c,[self.a,self.b]))
        result=plan(actions,{"bank:TWD":10},"bank:TWD",1,0,strict=True)
        self.assertEqual(result["status"],"SAT")
        chosen=result["trace"][0]["id"]
        good=classify(self.c,actions,{"bank:TWD":10},"bank:TWD",result,0,{},policies,{},proofs)
        self.assertEqual(good["status"],"VERIFIED_BOUNDED_MODEL")
        unrelated=rb if chosen==self.a else ra
        rejected=classify(self.c,actions,{"bank:TWD":10},"bank:TWD",result,0,{},policies,{}, {chosen:unrelated})
        self.assertEqual(rejected["status"],"CONDITIONAL")
        self.assertFalse(rejected["executed"])
    def test_demotion_and_missing_model_lineage(self):
        a_hash,=self.c.execute("SELECT version_hash FROM action_ir WHERE id=?",(self.a,)).fetchone()
        self.c.execute("INSERT INTO opportunities VALUES('candidate','test','CONDITIONAL',NULL,NULL,'{}')")
        self.c.execute("INSERT INTO solver_results VALUES('model','test','SAT','(assert true)','{}')")
        self.c.execute("INSERT INTO opportunity_result VALUES('candidate','model')")
        self.c.execute("INSERT INTO plan_dependencies VALUES('model',?,?)",(self.a,a_hash))
        get=lambda:self.c.execute("SELECT status FROM opportunities WHERE id='candidate'").fetchone()[0]
        persist(self.c,"candidate",{"status":"VERIFIED_BOUNDED_MODEL"});self.assertEqual(get(),"VERIFIED_BOUNDED_MODEL")
        persist(self.c,"candidate",{"status":"CONDITIONAL"});self.assertEqual(get(),"CONDITIONAL")
        self.assertEqual(invalidate(self.c,"next",[self.a]),1)
        self.assertEqual(get(),"STALE")
        self.assertEqual(persist(self.c,"candidate",{"status":"VERIFIED_BOUNDED_MODEL"})["status"],"STALE")
        self.assertEqual(get(),"STALE")
        check(self.c)

    def test_review_cannot_use_same_words_from_a_different_document(self):
        from core.review import current_evidence
        from core.decision import evidence_set
        from core.decision_query import evidence_detail
        obj=self.receipt(self.a);rid=self.store(obj)
        self.assertTrue(validate_stored_review(self.c,rid,self.a))
        foreign,_=document(self.c,"test-rule","other",{"fixture":2},"other-hash")
        foreign_section=section(self.c,foreign,"section","Isolated input only")
        self.c.execute("UPDATE evidence SET section_id=? WHERE id=?",(foreign_section,self.ev))
        self.assertFalse(current_evidence(self.c,self.ev)[0])
        self.assertIsNone(evidence_detail(self.c,self.ev)["section_text"])
        with self.assertRaisesRegex(ValueError,"invalid evidence"):evidence_set(self.c,[self.ev])
        with self.assertRaisesRegex(ValueError,"source version/span"):validate_stored_review(self.c,rid,self.a)
