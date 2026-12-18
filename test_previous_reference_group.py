import gzip
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.action_store import init
from core.corpus_reconciliation import reconcile
from core.db import connect,digest,source
from core.law_archive_query import lookup
from core.pipeline import URLS,laws
from core.previous_reference_proof import archived
from core.references import dependency_context,scan
from core.rehydrate import reload_solver_models


def law(code,name,articles):
    return {"LawName":name,"LawURL":"https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode="+code,
            "LawArticles":[{"ArticleNo":f"第 {no} 條","ArticleContent":body} for no,body in articles]}


class PreviousArticleGroupTests(unittest.TestCase):
    TEST_CODE="A0030055"

    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.c=self.enterContext(closing(connect(self.root/"lab.sqlite")))
        source(self.c,"law",URLS["law"],"law")

    def ingest(self,articles,others=(),run="r"):
        raw=json.dumps({"Laws":[law(self.TEST_CODE,"甲法",articles),*others]},ensure_ascii=False).encode()
        h=digest(raw)
        (self.root/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
        laws(self.c,"law",raw,h)
        self.assertEqual(reconcile(self.c,run,"law",raw,h)["status"],"MATCH")
        return h

    def article(self,h,num):
        r=lookup(self.c,self.root,"law",h,self.TEST_CODE,f"第 {num} 條")
        self.assertEqual(r["status"],"VERIFIED_ARCHIVED_ARTICLE")
        return r

    def test_group_is_complete_and_persisted_z3_reloads(self):
        h=self.ingest([(str(i),"原文") for i in range(1,4)]+[("4","依前三條第一項規定。")])
        init(self.c)
        report=scan(self.c,"case")
        self.assertEqual((report["previous_groups_resolved"],report["previous_groups_unknown"]),(1,0))
        r=self.article(h,4)
        ctx=dependency_context(self.c,r["section_id"])
        self.assertEqual({edge["article"] for edge in ctx["edges"]},{"1","2","3"})
        self.assertEqual({edge["span"] for edge in ctx["edges"]},{"前三條第一項"})
        self.assertEqual(ctx["applicability"],"UNKNOWN")
        check=archived(self.c,r)
        self.assertEqual(check["status"],"VERIFIED_GRAPH")
        self.assertEqual([m["article"] for m in check["groups"][0]["members"]],["1","2","3"])
        self.assertEqual([r["status"] for r in report["previous_group_checks"]["checks"]],["SAT","UNSAT"])
        self.c.commit()
        with closing(connect(self.root/"lab.sqlite")) as d:
            self.assertEqual(reload_solver_models(d,"case")["reloaded"],2)

    def test_insertion_deleted_gap_foreign_or_range_is_not_partially_resolved(self):
        cases=[
            ([("1","文"),("2","文"),("2-1","插入"),("3","依前二條。")],[], "3"),
            ([("1","文"),("2","（刪除）"),("3","依前兩條。")],[], "3"),
            ([("1","文"),("2",""),("3","依前二條。")],[], "3"),
            ([("1","文"),("2","文"),("3","依乙法前二條。")],[law("A0030056","乙法",[("1","文"),("2","文")])],"3"),
            ([("1","文"),("2","文"),("3","依本法第一條至前二條。")],[], "3"),
            ([("1","文"),("2","文"),("3","依修正前二條。")],[], "3"),
        ]
        init(self.c)
        for i,(articles,others,num) in enumerate(cases):
            with self.subTest(articles=articles):
                sha=self.ingest(articles,others,run=f"negative{i}")
                scan(self.c)
                current=self.article(sha,num)
                ctx=dependency_context(self.c,current["section_id"])
                self.assertEqual(ctx["edges"],[])
                self.assertTrue(ctx["unresolved"])
                item=archived(self.c,current)["groups"][0]
                self.assertEqual(item["status"],"UNKNOWN")
                self.assertEqual(item["members"],[])

    def test_no_graph_or_wrong_version_or_changed_graph_withholds_verified_group(self):
        original=self.ingest([("1","文"),("2","文"),("3","依前兩條之規定。")])
        r=self.article(original,3)
        self.assertEqual(archived(self.c,r)["status"],"GRAPH_VERSION_UNAVAILABLE")
        init(self.c)
        self.assertEqual(archived(self.c,r)["status"],"GRAPH_UNVERIFIED")
        scan(self.c)
        self.assertEqual(archived(self.c,r)["groups"][0]["requested_articles"],2)
        self.c.execute("DELETE FROM statute_references WHERE source_section=? AND target_article='1'",(r["section_id"],))
        self.assertEqual(archived(self.c,r)["status"],"GRAPH_UNVERIFIED")
        updated=self.ingest([("1","新"),("2","文"),("3","依前兩條之規定。")],run="updated")
        self.assertNotEqual(original,updated)
        scan(self.c)
        self.assertEqual(archived(self.c,self.article(original,3))["status"],"GRAPH_VERSION_UNAVAILABLE")
        self.assertEqual(archived(self.c,self.article(updated,3))["groups"][0]["status"],"RESOLVED")
