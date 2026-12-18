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

    def test_read_only_number_query_requires_both_track_and_intact_snapshot(self):
        import tempfile
        from pathlib import Path
        from core.invoice_cloud import check_number
        from core.query import readonly
        pdf=b"%PDF-sample"
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"cloud.sqlite"
            with connect(db) as c,patch("core.invoice_cloud.PdfReader",return_value=reader(TITLE+"第1~1筆\nAB00000001")):
                source(c,KEY,URL,KEY)
                store(c,PAGE,digest(PAGE),lambda u:(pdf,digest(pdf)))
            with readonly(db) as c:
                result=check_number(c,"2026-09/10","AB00000001",as_of="2026-12-06")
                self.assertEqual(result["status"],"MATCH_MILLION")
                self.assertTrue(result["window"]["within"])
                self.assertNotIn("AB00000001",str(result))
                self.assertEqual(result["provenance"]["draw_ordinal"],1)
                self.assertEqual(check_number(c,"2026-09/10","AC00000001")["status"],"NO_MATCH_MILLION")
                self.assertEqual(check_number(c,"2026-07/08","AB00000001")["status"],"DRAW_UNAVAILABLE")
                self.assertEqual(c.total_changes,0)
                with self.assertRaises(ValueError):check_number(c,"2026-09/10","00000001")
            with connect(db) as c:c.execute("DELETE FROM document_sections WHERE locator LIKE 'sorted:%'")
            with readonly(db) as c:
                self.assertEqual(check_number(c,"2026-09/10","AB00000001")["status"],"DRAW_UNAVAILABLE")


    def test_draw_order_and_listing_integrity_shared_by_query_and_models(self):
        from core.invoice_cloud import read_entries, evaluate
        import json
        from core.db import canonical
        pdf=b"%PDF-sample"
        with connect(":memory:") as c, patch("core.invoice_cloud.PdfReader",return_value=reader(TITLE+"第1~2筆\nAB00000001 AB00000002")):
            source(c,KEY,URL,KEY)
            report=store(c,PAGE,digest(PAGE),lambda _: (pdf,digest(pdf)))
            doc=report["document_id"]
            self.assertEqual(len(read_entries(c,doc)[1]),2)
            record=lambda *_: {"matched":True}
            self.assertEqual(evaluate(c,"baseline",{KEY:report},record)["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(evaluate(c,"wrong",{KEY:{**report,"document_id":"different"}},record)["status"],"FAILED")
            for sid,text in c.execute("SELECT id,text FROM document_sections WHERE locator LIKE 'sorted:%'").fetchall():
                row=json.loads(text);row["draw_ordinal"]=3-row["draw_ordinal"]
                c.execute("UPDATE document_sections SET text=? WHERE id=?",(canonical(row),sid))
            with self.assertRaises(ValueError):read_entries(c,doc)
            self.assertEqual(evaluate(c,"forged",{KEY:report},record),{"status":"FAILED","checks":[]})

    def test_models_read_exact_receipt_after_newer_list_is_archived(self):
        from core.invoice_cloud import evaluate
        from core.usability import latest, record
        from core.rehydrate import reload_solver_models
        old_pdf=b"%PDF-earlier"
        new_pdf=b"%PDF-newer"
        new_page=PAGE.replace(b"20260910",b"20261112").replace(
            "09-10期".encode(),"11-12期".encode())
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            with patch("core.invoice_cloud.PdfReader",return_value=reader(TITLE+"第1~1筆\nAB00000001")):
                first=store(c,PAGE,digest(PAGE),lambda _: (old_pdf,digest(old_pdf)))
            with patch("core.invoice_cloud.PdfReader",return_value=reader(TITLE.replace("20260910","20261112")+"第1~2筆\nBC00000011 BC00000012")):
                second=store(c,new_page,digest(new_page),lambda _: (new_pdf,digest(new_pdf)))
            self.assertEqual(latest(c,KEY),second["document_id"])
            result=evaluate(c,"exact-old",{KEY:first},record)
            self.assertEqual((result["status"],result.get("entries")),("DIAGNOSTIC_Z3",1))
            self.assertEqual(reload_solver_models(c,"exact-old")["reloaded"],3)
            for field in ("period","listing_sha256","entries"):
                other={**first,field:second[field]}
                self.assertEqual(evaluate(c,"wrong",{KEY:other},record)["status"],"FAILED")

    def test_explicit_archive_query_uses_packet_hash_even_after_source_changes(self):
        from core.invoice_cloud import check_number
        raw=b"%PDF-first"
        newer=b"%PDF-second"
        newer_page=PAGE.replace(b"20260910",b"20261112").replace("09-10期".encode(),"11-12期".encode())
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            with patch("core.invoice_cloud.PdfReader",return_value=reader(TITLE+"第1~1筆\nAB00000001")):
                old=store(c,PAGE,digest(PAGE),lambda _: (raw,digest(raw)))
            sha=check_number(c,"2026-09/10","AB00000001")["provenance"]["archive_sha256"]
            with patch("core.invoice_cloud.PdfReader",return_value=reader(TITLE.replace("20260910","20261112")+"第1~1筆\nCD00000001")):
                store(c,newer_page,digest(newer_page),lambda _: (newer,digest(newer)))
            source(c,KEY,URL,KEY,status="FAILED")
            self.assertEqual(check_number(c,"2026-09/10","AB00000001")["status"],"DRAW_UNAVAILABLE")
            before=c.total_changes
            self.assertEqual(check_number(c,"2026-09/10","AB00000001",snapshot=sha)["status"],"MATCH_MILLION")
            self.assertEqual(check_number(c,"2026-09/10","CD00000001",snapshot=sha)["status"],"NO_MATCH_MILLION")
            for period,wrong in (("2026-11/12",sha),("2026-09/10",digest(PAGE)),("2026-09/10",digest(raw))):
                self.assertEqual(check_number(c,period,"AB00000001",snapshot=wrong)["status"],"DRAW_UNAVAILABLE")
            self.assertEqual(c.total_changes,before)
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator like 'sorted:%'",(old["document_id"],))
            self.assertEqual(check_number(c,"2026-09/10","AB00000001",snapshot=sha)["status"],"DRAW_UNAVAILABLE")
