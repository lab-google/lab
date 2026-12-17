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

class RelativeArticleTests(unittest.TestCase):
    def test_closed_on_gaps_duplicates_repeal_and_external_or_range(self):
        import json
        from core.db import connect,digest
        from core.pipeline import laws
        from core.references import scan
        def entry(code,name,sections):
            return {"LawPCode":code,"LawName":name,"LawURL":"https://example.org/"+code,
                    "LawArticles":[{"ArticleNo":no,"ArticleContent":text} for no,text in sections]}
        main=entry("A","甲法",[
            ("第一條","依前條規定。"),
            ("第二條","依前條之規定，準用次條第一項。"),
            ("第二條之一","次條所定。前條所稱。"),
            ("第三條","（刪除）"),
            ("第四條","準用前條規定。"),
            ("第六條","依前條規定。乙法前條所定。甲法第二條至前條規定。"),
            ("第七條","依次條規定。"),
            ("第八條","依前條規定。"),
            ("第八條","重複條號。"),
        ])
        other=entry("B","乙法",[("第一條","其他法律。")])
        raw=json.dumps([main,other]).encode()
        with connect(":memory:") as c:
            init(c)
            source(c,"law","https://example.org/","law")
            laws(c,"law",raw,digest(raw))
            first=scan(c);self.assertEqual(scan(c),first)
            self.assertEqual(first["relative_articles_resolved"],3)
            self.assertGreaterEqual(first["relative_articles_unknown"],6)
            edges=c.execute("""SELECT a.article_no,x.target_article,x.span,x.status,
                (SELECT z.article_no FROM law_articles z WHERE z.section_id=x.target_section)
                FROM statute_references x JOIN law_articles a ON a.section_id=x.source_section""").fetchall()
            self.assertIn(("第二條","1","前條之規定","RESOLVED","第一條"),edges)
            self.assertIn(("第二條","2-1","次條第一項","RESOLVED","第二條之一"),edges)
            self.assertIn(("第二條之一","2","前條所稱","RESOLVED","第二條"),edges)
            self.assertIn(("第四條","前條?","前條規定","UNKNOWN",None),edges)
            self.assertIn(("第六條","2..前條?","甲法第二條至前條","UNKNOWN",None),edges)
            self.assertFalse(any(edge[0]=="第六條" and edge[3]=="RESOLVED" for edge in edges))
            self.assertIn(("第七條","次條?","次條規定","UNKNOWN",None),edges)
