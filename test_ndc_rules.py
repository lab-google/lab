from unittest import TestCase
from xml.sax.saxutils import escape

from core.db import connect,digest,source
from core.pipeline import index
from core.rehydrate import reload_solver_models
from core.usability import record


def fixture(level,data,stamp="20260202_090000000"):
    def row(code,text,n):
        attach="<附件><檔案名稱>測試.pdf</檔案名稱></附件>"*n
        return f"""<法規><法規位階>{level}</法規位階><法規名稱>{code}</法規名稱>
        <法規網址>https://theme.ndc.gov.tw/lawout/LawContent.aspx?id={code}</法規網址>
        <法規類別>法規類</法規類別><法規異動日期>20260101</法規異動日期><生效日期/>
        <廢止註記/><法規內容>{escape(text)}</法規內容>{attach}</法規>"""
    return (f'<LAWS 匯出時間="{stamp}">'+''.join(row(*item) for item in data)+"</LAWS>").encode()


class NDCRules(TestCase):
    def test_rule_file_keeps_attachments_distinct_and_uses_export_and_capture_boundaries(self):
        from core import ndc_rules as ndc
        with connect(":memory:") as c:
            keys=list(ndc.URLS)
            def store(key,entries):
                raw=fixture(ndc.LEVELS[key],entries)
                source(c,key,ndc.URLS[key],key)
                return index(c,key,raw,digest(raw))
            receipts={keys[0]:store(keys[0],[("FL000001","規則正文",0),("FL000002","",2)]),
                      keys[1]:store(keys[1],[("FL000003","",0)])}
            for r in receipts.values():
                c.execute("UPDATE documents SET fetched_at='2026-12-14T16:00:00+00:00' WHERE id=?",(r["document_id"],))
            hashes=[r["raw_sha256"] for r in receipts.values()]
            changes=c.total_changes
            picked=ndc.lookup(c,*hashes,"2026-12-15","FL000002")
            self.assertEqual(picked["status"],"VERIFIED_ARCHIVED_NDC_RULE_COVERAGE")
            self.assertEqual(picked["rule"]["body_status"],"ATTACHMENT_LISTED_NO_INLINE_TEXT")
            self.assertEqual(picked["rule"]["inline_text"],"")
            self.assertEqual(picked["sources"][keys[0]]["inline_text_coverage"],{"numerator":1,"denominator":2})
            self.assertEqual(picked["sources"][keys[1]]["body_counts"],{"NO_INLINE_TEXT_OR_ATTACHMENTS":1})
            self.assertEqual(ndc.lookup(c,*hashes,"2026-02-01")["status"],"NOT_EXPORTED_BY_CUTOFF")
            self.assertEqual(ndc.lookup(c,*hashes,"2026-12-16")["status"],"CUTOFF_AFTER_CAPTURE")
            self.assertEqual(ndc.lookup(c,*reversed(hashes),"2026-12-15")["status"],"SNAPSHOT_UNAVAILABLE")
            self.assertEqual(c.total_changes,changes)
            report=ndc.report_archives(c,receipts,"2026-12-15",record=record,run="fixture")
            self.assertEqual(len(report["checks"]),4)
            self.assertEqual(reload_solver_models(c,"fixture")["reloaded"],4)
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator LIKE '%FL000001'",(receipts[keys[0]]["document_id"],))
            self.assertEqual(ndc.lookup(c,*hashes,"2026-12-15","FL000002")["status"],"SNAPSHOT_UNAVAILABLE")
            bad=fixture(ndc.LEVELS[keys[0]],[("FL000001","規則正文",0),("FL000001","衝突正文",0)])
            with self.assertRaises(ValueError):index(c,keys[0],bad,digest(bad))
