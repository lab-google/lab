import sqlite3
import unittest
from core.db import SCHEMA,source,document,section,evidence,now
from core.action_store import init
from core.references import scan,link_rules,dependency_context,REL,article_key

class References(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(":memory:")
        self.c.executescript(SCHEMA)
        init(self.c)
        source(self.c,"law","https://example.org/law","law")
    def tearDown(self):
        self.c.close()
    def law(self,id,name,articles):
        doc,_=document(self.c,"law",id,articles,"0"*64)
        self.c.execute("INSERT INTO laws VALUES(?,?,?,?,?,?,?)",(id,"law",name,"https://example.org/"+id,doc,now(),"LISTED"))
        out=[]
        for i,(no,txt) in enumerate(articles):
            sec=section(self.c,doc,str(i),txt)
            self.c.execute("INSERT INTO law_articles VALUES(?,?,?,?,?)",(id+str(i),id,doc,no,sec))
            ev=evidence(self.c,doc,no,txt,sec)
            rid=id+"_rule"+str(i)
            self.c.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,?,?)",(rid,"law",ev,"test","{}","UNKNOWN",now(),None,None,None))
            out.append(sec)
        return out
    def test_cross_statute_and_cycles(self):
        a,b=self.law("a","甲法",[("第一條","依乙法第二條及本法第二條辦理。"),("第二條","依本法第一條。")])
        x,=self.law("b","乙法",[("第二條","依《甲法》第一條辦理。")])
        result=scan(self.c)
        self.assertEqual(result["resolved"],4)
        self.assertEqual(link_rules(self.c,"r")["rule_edges"],4)
        self.assertEqual(link_rules(self.c,"r2")["rule_edges"],4)
        ctx=dependency_context(self.c,a)
        self.assertEqual(set(ctx["sections"]),{a,b,x})
        self.assertEqual(ctx["applicability"],"UNKNOWN")
        self.assertTrue(dependency_context(self.c,a,max_depth=0)["truncated"])
    def test_unknown_ambiguous_and_stale(self):
        a,=self.law("a","甲法",[("第一條","依《未知法》第一條及乙法第一條。")])
        self.law("b","乙法",[("第一條","文字")])
        self.law("c","乙法",[("第一條","文字")])
        self.assertEqual(scan(self.c)["unknown"],2)
        self.c.execute("UPDATE laws SET status='NOT_SEEN' WHERE id='c'")
        self.assertEqual(scan(self.c)["resolved"],1)
        self.assertEqual(link_rules(self.c,"r")["rule_edges"],1)
        self.assertEqual(len(dependency_context(self.c,a)["unresolved"]),1)
    def test_longest_and_subarticle(self):
        a,=self.law("a","甲法",[("第一條","依特別乙法第十之一條。")])
        self.law("b","乙法",[("第十條之一","文字")])
        x,=self.law("c","特別乙法",[("第十條之一","文字")])
        self.assertEqual(article_key("第十之一條"),"10-1")
        self.assertEqual(scan(self.c)["resolved"],1)
        self.assertEqual(dependency_context(self.c,a)["edges"][0]["target"],x)
    def test_complete_range_resolves_every_exact_primary_article(self):
        a,=self.law("a","甲法",[("第一條","依乙法第三條至第五條及乙法第六條辦理。")])
        b,c,d,e=self.law("b","乙法",[(f"第{i}條","文字") for i in "三四五六"])
        result=scan(self.c)
        ctx=dependency_context(self.c,a)
        self.assertEqual([x["target"] for x in ctx["edges"]],[b,c,d,e])
        self.assertEqual([x["span"] for x in ctx["edges"][:3]],["乙法第三條至第五條"]*3)
        self.assertEqual(ctx["unresolved"],[])
        self.assertEqual(result["complete_ranges_expanded"],1)
        self.assertEqual(link_rules(self.c,"range")["rule_edges"],4)

    def test_abbreviated_article_range_does_not_resolve_first_article(self):
        a, = self.law("a", "甲法", [("第一條", "依乙法第三條至五條及乙法第六條辦理。")])
        _, _, e = self.law("b", "乙法", [("第三條", "文字"), ("第五條", "文字"), ("第六條", "文字")])
        scan(self.c)
        ctx = dependency_context(self.c, a)
        self.assertEqual([x["target"] for x in ctx["edges"]], [e])
        self.assertEqual([(x["article"], x["span"]) for x in ctx["unresolved"]],
                         [("3..5", "乙法第三條至五條")])

    def test_coordinated_article_without_law_is_not_silently_dropped(self):
        a, = self.law("a", "甲法", [("第一條", "依乙法第三條、第四條及第五條之二，準用丙法第一條。")])
        b, = self.law("b", "乙法", [("第三條", "文字")])
        c, = self.law("c", "丙法", [("第一條", "文字")])
        scan(self.c)
        ctx = dependency_context(self.c, a)
        self.assertEqual({x["target"] for x in ctx["edges"]}, {b, c})
        self.assertEqual({x["article"] for x in ctx["unresolved"]}, {"4?", "5-2?"})

    def test_duplicate_title_not_guessed_by_article_presence(self):
        a,=self.law("a","甲法",[("第一條","依乙法第一條。")])
        self.law("b","乙法",[("第一條","文字")])
        self.law("c","乙法",[("第二條","其他版本")])
        self.assertEqual(scan(self.c)["unknown"],1)
        self.assertFalse(dependency_context(self.c,a)["edges"])

    def test_inactive_source_cannot_resolve_a_cross_statute_citation(self):
        a,=self.law("a","甲法",[("第一條","依乙法第一條辦理。")])
        b,=self.law("b","乙法",[("第一條","文字")])
        source(self.c,"order","https://example.org/orders","order")
        self.c.execute("UPDATE laws SET kind='order' WHERE id='b'")
        self.c.execute("UPDATE documents SET source_id='order' WHERE id=(SELECT latest_document_id FROM laws WHERE id='b')")
        self.assertEqual(scan(self.c)["resolved"],1)
        self.c.execute("UPDATE sources SET status='FAILED' WHERE id='order'")
        self.assertEqual(scan(self.c)["resolved"],0)
        self.assertEqual(dependency_context(self.c,a)["unresolved"][0]["name"],"乙法")
        self.assertEqual(link_rules(self.c,"r")["rule_edges"],0)

    def test_latest_pointer_cannot_reuse_closed_or_foreign_article(self):
        a,=self.law("a","甲法",[("第一條","依乙法第一條辦理。")])
        b,=self.law("b","乙法",[("第一條","文字")])
        self.assertEqual(scan(self.c)["resolved"],1)
        self.c.execute("UPDATE law_articles SET section_id=? WHERE law_id='b'",(a,))
        self.assertEqual(scan(self.c)["resolved"],0)
        self.c.execute("UPDATE law_articles SET section_id=? WHERE law_id='b'",(b,))
        self.c.execute("UPDATE documents SET system_to=? WHERE id=(SELECT latest_document_id FROM laws WHERE id='b')",(now(),))
        self.assertEqual(scan(self.c)["resolved"],0)

    def test_inserted_article_keeps_the_whole_range_unresolved(self):
        a,=self.law("a","甲法",[("第一條","依乙法第三條至第五條。")])
        self.law("b","乙法",[(f"第{i}條","文字") for i in "三四五"]+[("第四條之一","新條文")])
        self.assertEqual(scan(self.c)["complete_ranges_expanded"],0)
        ctx=dependency_context(self.c,a)
        self.assertEqual(ctx["edges"],[])
        self.assertEqual([x["article"] for x in ctx["unresolved"]],["3..5"])
