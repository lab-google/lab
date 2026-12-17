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
