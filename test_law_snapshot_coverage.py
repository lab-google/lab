import unittest
import tempfile
from pathlib import Path
from core.db import canonical,connect,digest,source
from core.pipeline import laws

def encode(rows):
    return canonical({"Laws":rows}).encode()

def row(i,kind="law"):
    return {"LawName":f"測試{i}","LawPCode":str(i),"LawURL":f"https://example.invalid/{kind}/{i}",
            "LawArticles":[{"ArticleNo":"第1條","ArticleContent":"測試文字"}]}

class LawSnapshotCoverage(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c=connect(Path(tmp.name)/"lab.sqlite")
        self.addCleanup(self.c.close)
        for kind in ("law","order"):
            source(self.c,kind,f"https://example.invalid/{kind}",kind)

    def load(self,kind,values):
        raw=encode(values)
        return laws(self.c,kind,raw,digest(raw))

    def test_partial_200_and_same_count_substitutions_leave_earlier_rows_intact(self):
        base=[row(n) for n in range(30)]
        self.load("law",base)
        for changed in (base[:26],base[:26]+[row(n) for n in range(30,34)]):
            before=self.c.execute("SELECT * FROM laws").fetchall()
            with self.assertRaisesRegex(ValueError,"coverage dropped"):
                self.load("law",changed)
            self.assertEqual(self.c.execute("SELECT * FROM laws").fetchall(),before)
            self.assertEqual(self.c.execute("SELECT count(*) FROM documents").fetchone(),(30,))

    def test_normal_small_change_and_independent_order_are_not_blocked(self):
        base=[row(n) for n in range(30)]
        self.load("law",base)
        self.assertEqual(self.load("law",base[:27]+[row(99)])["laws"],28)
        self.assertEqual(self.c.execute("SELECT count(*) FROM laws WHERE status='NOT_SEEN'").fetchone(),(3,))
        self.assertEqual(self.load("order",[row(1,"order")])["laws"],1)


    def test_same_date_truncated_articles_and_missing_body_rejected_before_writes(self):
        original=row(1)
        original["LawModifiedDate"]="20261201"
        original["LawArticles"]=[{"ArticleNo":str(i),"ArticleContent":"測試"+str(i)} for i in range(12)]
        other=row(2)
        self.load("law",[original,other])
        before=self.c.execute("SELECT * FROM documents ORDER BY id").fetchall()
        for arr in ([],original["LawArticles"][:8],None,"invalid"):
            altered={**original,"LawArticles":arr}
            with self.assertRaises(ValueError):
                self.load("law",[{**other,"LawName":"新名稱"},altered])
            self.assertEqual(self.c.execute("SELECT * FROM documents ORDER BY id").fetchall(),before)
        revised={**original,"LawModifiedDate":"20261215","LawArticles":original["LawArticles"][:8]}
        self.assertEqual(self.load("law",[revised,other])["articles"],9)

    def test_only_explicit_text_note_bypasses_missing_body_guard(self):
        from core.corpus_reconciliation import reconcile
        original=row(1)
        whitespace={**original,"LawAbandonNote":" \t\n\u3000"}
        absent={**row(2),"LawAbandonNote":None}
        explicit={**row(3),"LawAbandonNote":" 廢止 "}
        self.load("law",[whitespace,absent,explicit])
        self.assertEqual(self.c.execute("SELECT status,count(*) FROM laws GROUP BY status").fetchall(),
                         [("LISTED",2),("REPEALED_OR_UNKNOWN",1)])
        raw=encode([whitespace,absent,explicit])
        self.assertEqual(reconcile(self.c,"whitespace","law",raw,digest(raw))["status"],"MATCH")
        before=self.c.execute("SELECT * FROM documents").fetchall()
        with self.assertRaisesRegex(ValueError,"article coverage dropped"):
            self.load("law",[absent,explicit,{**whitespace,"LawArticles":[]}])
        with self.assertRaisesRegex(ValueError,"invalid law abandonment note"):
            self.load("law",[absent,explicit,{**whitespace,"LawAbandonNote":{"notice":"unknown"}}])
        self.assertEqual(self.c.execute("SELECT * FROM documents").fetchall(),before)
