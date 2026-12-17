import unittest

from core.local_ordinance import ORD, RULE, inventory, pdf_articles


class LocalOrdinanceTest(unittest.TestCase):
    def test_local_catalog_is_not_assumed_to_be_utf8_or_same_category(self):
        text = "序,日期,標題,法規類別\r\n1,113.04.18,桃園市建築管理自治條例,自治條例\r\n"
        raw = text.encode("cp950")
        self.assertEqual(inventory(raw, ORD)[0][1]["listed_date"], "2024-04-18")
        with self.assertRaisesRegex(ValueError, "unknown local ordinance inventory"):
            inventory(raw, RULE)
        with self.assertRaises(ValueError):
            inventory(text.replace("04.18","02.30").encode(), ORD)
        with self.assertRaisesRegex(ValueError, "unknown Taoyuan gazette PDF"):
            pdf_articles(b"<html>not a PDF</html>")

    def test_modified_stored_inventory_does_not_supply_model_evidence(self):
        from core.db import connect, digest, source
        from core.local_ordinance import URLS, store, evaluate
        text = "序,日期,標題,法規類別\r\n1,113.04.18,桃園市建築管理自治條例,自治條例\r\n"
        raw = text.encode()
        db = connect(":memory:")
        self.addCleanup(db.close)
        source(db, ORD, URLS[ORD], "local")
        receipt = store(db, ORD, raw, digest(raw))
        self.assertEqual(evaluate(db, "r", {ORD:receipt}, None)["ordinance_inventory"], 1)
        db.execute("UPDATE document_sections SET locator='csv-row:3'")
        self.assertEqual(evaluate(db, "r", {ORD:receipt}, None)["ordinance_inventory"], 0)

    def test_article47_requires_two_separately_numbered_lists(self):
        from core.local_ordinance import printed_article47_lists
        text=("下列事項本府得委任、委託行政機關、建築師公會或專業技術團體辦理："
              "一、甲。二、乙。三、丙。"
              "本府並得就下列事項委託建築師公會或專業技術團體協助辦理："
              "一、丁。二、戊。三、己。"
              "第一項委任或委託審查、查驗、核發、移交見證及收費標準之規定，由本府定之。")
        self.assertEqual(printed_article47_lists(text),[["甲","乙","丙"],["丁","戊","己"]])
        for damaged in [text.replace("協助",""),text.replace("三、己。",""),text.replace("一、丁","一、甲")]:
            self.assertIsNone(printed_article47_lists(damaged))

    def test_archive_and_run_receipt_must_describe_same_original(self):
        from core.db import connect, digest, source
        from core.local_ordinance import URLS, store, evaluate
        raw = "序,日期,標題,法規類別\r\n1,113.04.18,桃園市建築管理自治條例,自治條例\r\n".encode()
        with connect(":memory:") as db:
            source(db, ORD, URLS[ORD], "local")
            with self.assertRaisesRegex(ValueError, "raw checksum mismatch"):
                store(db, ORD, raw, "0"*64)
            receipt = store(db, ORD, raw, digest(raw))
            for mismatched in ({"rows": True}, {"rows": 2}, {"raw_sha256": "0"*64}):
                self.assertEqual(evaluate(db, "r", {ORD:{**receipt, **mismatched}}, None)["ordinance_inventory"], 0)
            db.execute("UPDATE documents SET metadata='[]'")
            self.assertEqual(evaluate(db, "r", {ORD:receipt}, None)["ordinance_inventory"], 0)

    def test_official_catalog_rows_require_unique_source_ordinals_and_titles(self):
        header = "序,日期,標題,法規類別\n"
        row = "1,113.04.18,條文甲,自治條例\n"
        for tail in ("1,113.04.19,條文乙,自治條例\n",
                     "2,113.04.19,　,自治條例\n",
                     "0,113.04.19,條文乙,自治條例\n",
                     "2,00.04.19,條文乙,自治條例\n",
                     '2,113.04.19,"未封閉,自治條例\n'):
            with self.subTest(tail=tail):
                with self.assertRaisesRegex(ValueError, "unknown local ordinance inventory"):
                    inventory((header + row + tail).encode(), ORD)
        good = inventory((header + row + "5,113.04.19,條文乙,自治條例\n").encode(), ORD)
        self.assertEqual([loc for loc, _ in good], ["csv-lines:2-2", "csv-lines:3-3"])

    def test_rewritten_header_cannot_rebind_rewritten_rows_to_raw_snapshot(self):
        import json
        from core.db import canonical,connect,digest,source
        from core.local_ordinance import URLS,store,verified_sections
        raw="序,日期,標題,法規類別\n1,113.04.18,桃園市建築管理自治條例,自治條例\n".encode()
        with connect(":memory:") as c:
            source(c,ORD,URLS[ORD],ORD)
            rec=store(c,ORD,raw,digest(raw))
            did=rec["document_id"]
            loc,text=c.execute("SELECT locator,text FROM document_sections").fetchone()
            edited=canonical(dict(json.loads(text),標題="非原始列"))
            header=json.loads(c.execute("SELECT metadata FROM documents WHERE id=?",(did,)).fetchone()[0])
            header["section_digest"]=digest([(loc,edited)])
            c.execute("UPDATE document_sections SET text=?",(edited,))
            c.execute("UPDATE documents SET metadata=? WHERE id=?",(canonical(header),did))
            self.assertEqual(verified_sections(c,ORD,did,digest(raw)),[])

    def test_signed_date_not_confused_with_archive_publication(self):
        from core.db import connect
        from core.local_ordinance import ISSUE_SHA,article_lookup
        with connect(":memory:") as c:
            self.assertEqual(article_lookup(c,"0"*64,ISSUE_SHA,15,"2024-05-13")["status"],"BEFORE_PUBLICATION")
            self.assertEqual(article_lookup(c,"0"*64,ISSUE_SHA,15,"2024-05-14")["status"],"SOURCE_UNAVAILABLE")
            self.assertEqual(article_lookup(c,"0"*64,"1"*64,15,"2024-05-13")["status"],"SOURCE_UNAVAILABLE")

    def test_inventory_locator_uses_physical_lines(self):
        raw=('序,日期,標題,法規類別\r\n'
             '\r\n'
             '1,113.04.18,"第一\r\n條",自治條例\r\n'
             '2,113.04.19,第二條,自治條例\r\n').encode()
        rows=inventory(raw,ORD)
        self.assertEqual([loc for loc,_ in rows],["csv-lines:3-4","csv-lines:5-5"])
        self.assertEqual(rows[0][1]["標題"],"第一\r\n條")
