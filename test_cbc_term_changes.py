import unittest

from core.db import digest
from test_cbc_term_deposits import make, row
from tools.replay_cbc_term_changes import replay


class CBCTermChanges(unittest.TestCase):
    def test_only_exact_same_term_and_mode_pairs_and_reloads(self):
        a=make([row(rate="01100",floating="01200"),row(lower="00060",upper="00089",label="2月")])
        b=make([row(quoted="1151216",rate="01300",floating="01200"),
                row(quoted="1151216",lower="00061",upper="00089",label="2月")])
        out=replay(a,b,digest(a),digest(b))
        self.assertEqual(out["directions"],{"increased":1,"decreased":0,"unchanged":1})
        self.assertEqual(len(out["changed_rows"]),1)
        self.assertEqual(out["changed_rows"][0]["older_locator"],"csv:lines:2-2:fixed")
        self.assertEqual(out["changed_rows"][0]["signed_percentage_point_change"],"1/5")
        self.assertEqual((out["paired_rows"],out["older_only"],out["newer_only"],out["models_reloaded"]), (2,1,1,2))
        self.assertEqual((out["older_date"],out["newer_date"]),("2026-12-15","2026-12-16"))
        with self.assertRaisesRegex(ValueError,"strictly ordered"):
            replay(b,a,digest(b),digest(a))
        with self.assertRaisesRegex(ValueError,"checksum"):
            replay(a,b,digest(a),digest(a))

    def test_daily_path_uses_receipt_and_strictly_earlier_archive(self):
        from datetime import date
        from core.cbc_term_changes import compare_with_archive
        from core.db import connect,source
        from core.official_finance import URL
        from core.pipeline import index
        from core.usability import record
        from core.rehydrate import reload_solver_models
        key="bank_deposit_cbc"
        with connect(":memory:") as c:
            source(c,key,URL,"fixture")
            initial=make([row(rate="01100")])
            index(c,key,initial,digest(initial))
            same_day=make([row(quoted="1151216",rate="01900")])
            index(c,key,same_day,digest(same_day))
            current=make([row(quoted="1151216",rate="01200")])
            receipt=index(c,key,current,digest(current))
            latest=make([row(quoted="1151217",rate="09900")])
            index(c,key,latest,digest(latest))
            out=compare_with_archive(c,"daily",{key:receipt},record,as_of=date(2026,12,16))
            self.assertEqual(out["older_date"],"2026-12-15")
            self.assertEqual(out["older_sha256"],digest(initial))
            self.assertEqual(out["newer_sha256"],digest(current))
            self.assertEqual(out["directions"],{"increased":1,"decreased":0,"unchanged":0})
            self.assertEqual(reload_solver_models(c,"daily")["reloaded"],2)
            self.assertEqual(compare_with_archive(c,"before",{key:receipt},record,as_of=date(2026,12,15))["status"],"NO_MODEL")
            c.execute("UPDATE document_sections SET locator='not-verified' WHERE document_id=?",(receipt["document_id"],))
            self.assertEqual(compare_with_archive(c,"tampered",{key:receipt},record,as_of=date(2026,12,16))["status"],"SOURCE_UNAVAILABLE")
