import hashlib
from io import BytesIO
import unittest
from zipfile import ZipFile

from tools.replay_official_law_archive import replay


def xml_zip(mark="   "):
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("MingLing.xml", f'''<LAWS UpdateDate="2026/11/27 上午 12:00:00">
        <法規><法規名稱>測試命令</法規名稱>
        <法規網址>https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=A1</法規網址>
        <廢止註記>{mark}</廢止註記>
        <法規內容><條文><條號>第 1 條</條號>
        <條文內容>每年以新臺幣五萬元為限。</條文內容></條文></法規內容>
        </法規></LAWS>'''.encode())
    return buf.getvalue()


class OfficialLawArchiveReplay(unittest.TestCase):
    def test_replay_binds_archive_and_model_but_never_claims_current(self):
        raw = xml_zip()
        sha = hashlib.sha256(raw).hexdigest()
        r = replay(raw, "order", sha)
        self.assertEqual(r["archive_sha256"], sha)
        self.assertNotEqual(r["normalized_sha256"], sha)
        self.assertEqual(r["status"], "HISTORICAL_REPLAY_ONLY")
        self.assertEqual((r["matched_laws"], r["matched_articles"], r["guarded_facts"], r["models_reloaded"]),
                         (1, 1, 1, 1))
        replaced = xml_zip("廢")
        r = replay(replaced, "order", hashlib.sha256(replaced).hexdigest())
        self.assertEqual((r["matched_laws"], r["guarded_facts"], r["models_reloaded"]), (1, 0, 0))

    def test_wrong_digest_fails_before_parsing(self):
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            replay(b"not zip", "law", "0" * 64)
