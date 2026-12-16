from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from core.corpus_reconciliation import history, reconcile
from core.db import connect, digest, document, section, source
from core.pipeline import laws


class CorpusEvidenceScope(unittest.TestCase):
    def test_identical_text_in_foreign_document_is_not_evidence(self):
        data={"LawName":"測試條文","LawPCode":"DEMO1","LawURL":"https://example.org/law",
              "LawArticles":[{"ArticleNo":"第 1 條","ArticleContent":"相同內容"}]}
        raw=json.dumps([data],ensure_ascii=False).encode()
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"law.sqlite") as c:
            source(c,"law","https://example.org","law")
            source(c,"order","https://example.org/order","order")
            laws(c,"law",raw,digest(raw))
            foreign,_=document(c,"order","other",data,digest(raw))
            article=c.execute("SELECT section_id FROM law_articles").fetchone()[0]
            locator,text=c.execute("SELECT locator,text FROM document_sections WHERE id=?",(article,)).fetchone()
            duplicate=section(c,foreign,locator,text)
            c.execute("UPDATE law_articles SET section_id=?",(duplicate,))
            out=reconcile(c,"bad-section","law",raw,digest(raw))
            self.assertEqual(out["status"],"MISMATCH")
            self.assertEqual(out["issues"]["article_section_document_mismatch"],1)
            self.assertEqual(out["matched_articles"],0)
            self.assertEqual(history(c,digest(["law","DEMO1"])),[])

    def test_foreign_law_document_cannot_be_reconciled_even_with_identical_digest(self):
        data={"LawName":"測試條文","LawPCode":"DEMO1","LawURL":"https://example.org/law","LawArticles":[]}
        raw=json.dumps([data],ensure_ascii=False).encode()
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"law.sqlite") as c:
            source(c,"law","https://example.org","law")
            source(c,"order","https://example.org/order","order")
            laws(c,"law",raw,digest(raw))
            foreign,_=document(c,"order","other",data,digest(raw))
            c.execute("UPDATE laws SET latest_document_id=?",(foreign,))
            out=reconcile(c,"bad-doc","law",raw,digest(raw))
            self.assertEqual(out["status"],"MISMATCH")
            self.assertEqual(out["issues"]["document_source_identity_mismatch"],1)
            self.assertEqual(history(c,digest(["law","DEMO1"])),[])
