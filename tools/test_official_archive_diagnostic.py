from datetime import date
from io import BytesIO
import unittest
from zipfile import ZipFile
from tools.official_archive_diagnostic import inspect


def archive(date_value, code="A0000001", duplicate=False, member="FalV.xml"):
    row = f"""<法規><法規網址>https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode={code}</法規網址>
      <法規內容><編章節/><條文><條文內容>測試</條文內容></條文></法規內容></法規>"""
    data = BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr(member, f"""<?xml version="1.0" encoding="UTF-8"?>
<LAWS UpdateDate="{date_value}">{row}{row if duplicate else ''}</LAWS>""".encode())
    return data.getvalue()


class OfficialArchiveDiagnostic(unittest.TestCase):
    def test_old_snapshot_never_becomes_current(self):
        observed = inspect(archive("2026/12/4 上午 12:00:00"), "law", date(2026, 12, 15))
        self.assertEqual((observed["provider_update_date"], observed["age_days"]), ("2026-12-04", 11))
        self.assertEqual((observed["laws"], observed["nonempty_articles"]), (1, 1))
        self.assertEqual(observed["status"], "ARCHIVE_PROBE_ONLY")

    def test_rejects_duplicate_missing_wrong_kind_and_future(self):
        for raw in (archive("2026/12/4", duplicate=True), archive("", code=""),
                    archive("2026/12/4", member="MingLing.xml"), archive("2026/12/16")):
            with self.subTest(raw=raw[:20]), self.assertRaises(ValueError):
                inspect(raw, "law", date(2026, 12, 15))
