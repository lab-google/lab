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

    def test_history_can_reconstruct_knowledge_before_a_later_observation(self):
        data={"LawName":"測試條文","LawPCode":"A","LawURL":"https://example.org/law",
              "LawArticles":[{"ArticleNo":"第 1 條","ArticleContent":"版本一"}]}
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"law.sqlite") as c:
            source(c,"law","https://example.org","law")
            key=digest(["law","A"])
            for i in (1,2):
                data["LawArticles"][0]["ArticleContent"]=f"版本{i}"
                raw=json.dumps([data],ensure_ascii=False).encode()
                laws(c,"law",raw,digest(raw))
                self.assertEqual(reconcile(c,str(i),"law",raw,digest(raw))["status"],"MATCH")
                docid=c.execute("SELECT latest_document_id FROM laws WHERE id=?",(key,)).fetchone()[0]
                c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(f"2026-12-0{i}T00:00:00+00:00",docid))
                c.execute("UPDATE corpus_observations SET observed_at=? WHERE run_id=?",
                          (f"2026-12-0{i}T00:00:01+00:00",str(i)))
            c.execute("UPDATE documents SET system_to='2026-12-02T00:00:00+00:00' WHERE system_to IS NOT NULL")
            self.assertEqual(history(c,key,known_at="2026-12-01T08:00:00+08:00"),[])
            old=history(c,key,known_at="2026-12-01T08:00:01+08:00")
            self.assertEqual([r["run"] for r in old],["1"])
            self.assertIsNone(old[0]["system_to"])
            transition=history(c,key,known_at="2026-12-02T08:00:00+08:00")
            self.assertEqual([r["run"] for r in transition],["1"])
            self.assertEqual(transition[0]["system_to"],"2026-12-02T00:00:00+00:00")
            self.assertEqual([r["run"] for r in history(c,key,known_at="2026-12-02T08:00:01+08:00")],["1","2"])
            at="2026-12-01T08:00:01+08:00"
            earlier=history(c,key,known_at=at,article="第 1 條")
            self.assertEqual([a["text"] for a in earlier[0]["article"]["sections"]],["版本1"])
            now=history(c,key,article="第 1 條")
            self.assertEqual([a["text"] for a in now[1]["article"]["sections"]],["版本2"])
            self.assertEqual(history(c,key,known_at=at,article="第 2 條")[0]["article"]["sections"],[])
            c.execute("UPDATE law_articles SET section_id=? WHERE document_id=?",
                      (now[1]["article"]["sections"][0]["section_id"],earlier[0]["document_id"]))
            self.assertEqual(history(c,key,known_at=at,article="第 1 條")[0]["article"]["sections"],[])
            with self.assertRaisesRegex(ValueError,"explicit UTC offset"):
                history(c,key,known_at="2026-12-02")

    def test_history_withholds_text_when_reconciled_edition_drifts(self):
        data={"LawName":"來源測試","LawPCode":"B","LawURL":"https://example.org/law",
              "LawArticles":[{"ArticleNo":"第 1 條","ArticleContent":"原證據"},
                             {"ArticleNo":"第 2 條","ArticleContent":"原年度上限"}]}
        raw=json.dumps([data],ensure_ascii=False).encode()
        key=digest(["law","B"])
        with connect(":memory:") as c:
            source(c,"law","https://example.org","law")
            laws(c,"law",raw,digest(raw))
            self.assertEqual(reconcile(c,"proof","law",raw,digest(raw))["status"],"MATCH")
            def find(label="第 1 條"):return history(c,key,article=label)[0]["article"]
            a=find()
            self.assertEqual([x["text"] for x in a["sections"]],["原證據"])
            self.assertEqual(find("第 3 條")["sections"],[])
            c.execute("UPDATE document_sections SET text='錯用金額' WHERE locator='1:第 2 條'")
            self.assertEqual(find()["sections"],[])
            self.assertEqual(find()["integrity"],"UNVERIFIED")
            c.execute("UPDATE document_sections SET text='原年度上限' WHERE locator='1:第 2 條'")
            self.assertEqual(find()["integrity"],"VERIFIED")
            c.execute("DROP TABLE corpus_article_receipts")
            self.assertEqual(find(),{"label":"第 1 條","sections":[],"integrity":"MISSING_RECEIPT"})
