import tempfile
import unittest
from pathlib import Path

from core.db import connect, document, section, source
from core.evidence_search import search, update_index
from core.pipeline import laws
from core.db import canonical, digest


class EvidenceSearchReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c = connect(Path(tmp.name) / "test.sqlite")
        self.addCleanup(self.c.close)
        source(self.c, "law", "https://data.gov.tw/dataset/18289", "law")

    def import_law(self, url, current="證券交易稅測試", **extra):
        raw = canonical({"Laws": [{
            "LawPCode": "test-law",
            "LawName": "測試法", "LawURL": url,
            "LawArticles": [{"ArticleNo": "第 2 條", "ArticleContent": current}],
            **extra,
        }]}).encode()
        laws(self.c, "law", raw, digest(raw))
        update_index(self.c)
        return digest(raw)

    def test_exact_law_page_links_to_version_and_receipt(self):
        url = "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0340078"
        raw_hash = self.import_law(url)
        hit, = search(self.c, "證券交易稅")
        self.assertEqual(hit["url"], url)
        self.assertEqual(hit["url_scope"], "document")
        self.assertEqual(hit["raw_sha256"], raw_hash)
        stored = self.c.execute(
            "SELECT sha256,fetched_at FROM documents WHERE id=?", (hit["document_id"],)
        ).fetchone()
        self.assertEqual((hit["document_sha256"], hit["fetched_at"]), stored)
        self.assertEqual(hit["locator"], "0:第 2 條")
        self.assertEqual(hit["scope"], "retrieval_candidate")

    def test_retired_and_superseded_articles_not_returned(self):
        url = "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0340078"
        self.import_law(url)
        self.import_law(url, current="新版條文測試")
        self.assertEqual(search(self.c, "證券交易稅"), [])
        self.import_law(url, current="新版條文測試", LawAbandonNote="廢止")
        self.assertEqual(search(self.c, "新版條文"), [])

    def test_bad_document_url_and_catalogue_only_are_distinct_from_exact(self):
        self.import_law("https://someone:secret@example.test/law")
        hit, = search(self.c, "證券交易稅")
        self.assertEqual(hit["url"], "https://data.gov.tw/dataset/18289")
        self.assertEqual(hit["url_scope"], "catalogue")
        source(self.c, "broken", "file:///tmp/should-not-be-linked", "law")
        doc, _ = document(self.c, "broken", "s", "判例測試", "a" * 64)
        section(self.c, doc, "第 4 條", "判例測試")
        update_index(self.c)
        local, = search(self.c, "判例測試")
        self.assertIsNone(local["url"])
        self.assertEqual(local["url_scope"], "unavailable")

    def test_changed_section_never_reuses_old_search_or_gap_phrase(self):
        from core.evidence_search import gap_evidence, run
        self.import_law("https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=G0340078")
        run(self.c,"first",{"stock":{"status":"PARTIAL_Z3","missing":["proof"]}})
        gap,=self.c.execute("SELECT id FROM research_gaps").fetchone()
        before,=gap_evidence(self.c,gap)["candidates"]
        self.assertEqual(before["matched_phrases"],["證券交易稅"])
        self.c.execute("UPDATE document_sections SET text=? WHERE id=?",
                       ("另一筆不含搜尋詞的文字",before["section_id"]))
        self.assertEqual(search(self.c,"證券交易稅"),[])
        self.assertEqual(gap_evidence(self.c,gap)["candidates"],[])
        self.assertEqual(gap_evidence(self.c,gap,include_historical=True)["candidates"],[])
        self.c.execute("UPDATE document_sections SET text=? WHERE id=?",
                       ("證券交易稅還在，但版本內容不是原文",before["section_id"]))
        self.assertEqual(search(self.c,"證券交易稅"),[])
        self.assertEqual(gap_evidence(self.c,gap)["candidates"],[])
