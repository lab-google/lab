import unittest
from unittest.mock import patch
from types import SimpleNamespace
from core.invoice_cloud import listing,extract,store,KEY,URL
from core.db import connect,digest,source

PAGE='''<a href="pdf/20260910_20261125134530_sorted_AI_C.pdf">百萬元獎中獎清單PDF檔(已排序)</a>
<a href="pdf/20260910_20261125134530_AI_C.pdf">百萬元獎中獎清單PDF檔(依開獎順序)</a>
<div>115年09-10期雲端發票專屬獎，領獎期間自115年12月06日起至116年03月05日止。</div>'''.encode()
TITLE="20260910期雲端發票百萬元獎中獎號碼\n"

def reader(text):
    return SimpleNamespace(is_encrypted=False,pages=[SimpleNamespace(extract_text=lambda:text)])

class InvoiceCloud(unittest.TestCase):
    def test_listing_requires_matching_period_and_restricts_discovered_pdf_links(self):
        self.assertEqual(listing(PAGE)["period"],"2026-09/10")
        for bad in [PAGE.replace(b"20260910",b"20260708"),PAGE.replace(b'href="pdf/',b'href="https://example.net/pdf/')]:
            with self.assertRaises(ValueError):listing(bad)

    def test_extract_count_duplicate_and_prefix(self):
        for text in ["第1~2筆\nAB12345678","第1~2筆\nAB12345678 AB12345678","第1~1筆\n12345678"]:
            with patch("core.invoice_cloud.PdfReader",return_value=reader(TITLE+text)),self.assertRaises(ValueError):
                extract(b"%PDF-example","20260910")

    def test_disagreeing_pdfs_appear_in_no_document(self):
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            sorted_pdf=b"%PDF-first";draw_pdf=b"%PDF-second"
            def fetch(url):
                raw=sorted_pdf if "sorted" in url else draw_pdf
                return raw,digest(raw)
            values=[reader(TITLE+"第1~1筆\nAB12345678"),reader(TITLE+"第1~1筆\nAC12345678")]
            with patch("core.invoice_cloud.PdfReader",side_effect=values),self.assertRaisesRegex(ValueError,"disagree"):
                store(c,PAGE,digest(PAGE),fetch)
            self.assertEqual(c.execute("SELECT count(*) FROM documents").fetchone()[0],0)
