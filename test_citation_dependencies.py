import sqlite3
import unittest
from core.db import SCHEMA,source,document,section,evidence,now
from core.action_store import init
from core.references import evidence_dependencies

class DependencyEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(":memory:")
        self.c.executescript(SCHEMA)
        init(self.c)
        source(self.c,"law","https://example.org/laws","law")
        self.a,self.aev=self.add("a","甲法")
        self.b,self.bev=self.add("b","乙法")
        self.c.execute("INSERT INTO statute_references VALUES(?,?,?,?,?,?)",(self.a,"乙法","1",self.b,"乙法第一條","RESOLVED"))
    def tearDown(self):
        self.c.close()
    def add(self,id,name):
        doc,_=document(self.c,"law",id,{"name":name},"0"*64)
        self.c.execute("INSERT INTO laws VALUES(?,?,?,?,?,?,?)",(id,"law",name,"https://example.org/"+id,doc,now(),"LISTED"))
        sec=section(self.c,doc,"1","第一條")
        return sec,evidence(self.c,doc,"1","第一條",sec)
    def test_missing_citation_evidence(self):
        self.assertEqual(evidence_dependencies(self.c,[self.aev])["required_sections"],[self.b])
        self.assertEqual(evidence_dependencies(self.c,[self.aev,self.bev])["required_sections"],[])
    def test_unresolved_changes_hash(self):
        old=evidence_dependencies(self.c,[self.aev])
        self.c.execute("UPDATE statute_references SET target_section=NULL,status='UNKNOWN'")
        new=evidence_dependencies(self.c,[self.aev])
        self.assertNotEqual(old["hash"],new["hash"])
        self.assertEqual(new["unresolved"],1)
    def test_law_invalidated(self):
        old=evidence_dependencies(self.c,[self.aev])
        self.c.execute("UPDATE laws SET status='NOT_SEEN' WHERE id='b'")
        new=evidence_dependencies(self.c,[self.aev])
        self.assertEqual(new["stale_sections"],[self.b])
        self.assertNotEqual(old["hash"],new["hash"])
    def test_unrelated_law_no_invalidation(self):
        old=evidence_dependencies(self.c,[self.aev])
        self.add("c","丙法")
        self.assertEqual(old["hash"],evidence_dependencies(self.c,[self.aev])["hash"])
