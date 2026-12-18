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
        self.assertEqual((out["paired_rows"],out["older_only"],out["newer_only"],out["models_reloaded"]), (2,1,1,3))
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
            self.assertEqual(reload_solver_models(c,"daily")["reloaded"],3)
            self.assertEqual(compare_with_archive(c,"before",{key:receipt},record,as_of=date(2026,12,15))["status"],"NO_MODEL")
            c.execute("UPDATE document_sections SET locator='not-verified' WHERE document_id=?",(receipt["document_id"],))
            self.assertEqual(compare_with_archive(c,"tampered",{key:receipt},record,as_of=date(2026,12,16))["status"],"SOURCE_UNAVAILABLE")

    def test_readonly_exact_band_lookup_never_substitutes_date_product_or_range(self):
        from core.cbc_term_changes import lookup_change
        from core.db import connect,source
        from core.official_finance import URL
        from core.pipeline import index
        key="bank_deposit_cbc"
        old=make([row(rate="01100",floating="01200")])
        new=make([row(quoted="1151216",rate="01300",floating="01200")])
        a,b=digest(old),digest(new)
        with connect(":memory:") as c:
            source(c,key,URL,key)
            index(c,key,old,a)
            new_receipt=index(c,key,new,b)
            before=c.total_changes
            def got(lo=30,hi=59,label="1月",mode="fixed",older=a,newer=b):
                return lookup_change(c,older,newer,"0040000","term",mode,lo,hi,label)
            r=got()
            self.assertEqual((r["status"],r["direction"],r["signed_percentage_point_change"]),
                             ("VERIFIED_HISTORICAL_CHANGE","increased","1/5"))
            self.assertEqual(r["older"]["locator"],"csv:lines:2-2:fixed")
            self.assertEqual(r["newer"]["date"],"2026-12-16")
            self.assertEqual(got(mode="floating")["direction"],"unchanged")
            self.assertEqual(got(31)["status"],"NO_MATCHING_BAND")
            self.assertEqual(got(label="１月")["status"],"NO_MATCHING_BAND")
            self.assertEqual(got(older=b,newer=a)["status"],"NOT_STRICTLY_ORDERED")
            self.assertEqual(got(newer="0"*64)["status"],"SNAPSHOT_UNAVAILABLE")
            self.assertEqual(c.total_changes,before)
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator='csv:lines:2-2:fixed'",(new_receipt["document_id"],))
            self.assertEqual(got()["status"],"SNAPSHOT_UNAVAILABLE")


    def test_rejected_batch_direction_proof_does_not_publish_directions_or_changes(self):
        from datetime import date
        from core.cbc_term_changes import compare_with_archive
        from core.db import connect,source
        from core.official_finance import URL
        from core.pipeline import index
        from core.usability import record
        key="bank_deposit_cbc"
        with connect(":memory:") as c:
            source(c,key,URL,"fixture")
            older=make([row(rate="01100")])
            newer=make([row(quoted="1151216",rate="01300")])
            index(c,key,older,digest(older))
            receipt=index(c,key,newer,digest(newer))
            def reject(*args):
                result=record(*args)
                if args[3].endswith("direction_totals"):
                    return {**result,"matched":False}
                return result
            res=compare_with_archive(c,"reject",{key:receipt},reject,as_of=date(2026,12,16))
            self.assertEqual((res["status"],res["directions"],res["changed_rows"]),("FAILED",{},[]))
