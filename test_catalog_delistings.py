import csv
import io
from unittest import TestCase
from core.db import connect,digest,source
from core.pipeline import index

class CatalogueDelistings(TestCase):
    def test_lifecycle_never_treats_absence_as_delisting_or_leaks_future_date(self):
        from core import catalog_delistings as dl
        def fixture(rows):
            f=io.StringIO();w=csv.writer(f);w.writerow(dl.FIELDS);w.writerows(rows)
            return ("\ufeff"+f.getvalue()).encode("utf-8-sig")
        rows=[("3","跨日測試","機關","20261210","20261214"),
              ("4","時序錯誤","機關","20261216","20261214"),
              ("5","歧義","機關","20261210","20261214"),
              ("5","歧義","機關","20261210","20261215"),
              ("7","未列提供機關","","20261210","20261214")]
        with connect(":memory:") as c:
            raw=fixture(rows); sha=digest(raw)
            source(c,dl.KEY,dl.URL,dl.KEY)
            r=index(c,dl.KEY,raw,sha)
            self.assertEqual(r["rows"],5)
            c.execute("UPDATE documents SET fetched_at='2026-12-16T16:00:00+00:00' WHERE id=?",(r["document_id"],))
            def get(cut,code="3"):return dl.lookup(c,sha,code,cut)
            before=c.total_changes
            self.assertEqual(get("2026-12-09"),{"status":"BEFORE_RECORDED_PUBLICATION"})
            mid=get("2026-12-13")
            self.assertEqual(mid["status"],"BETWEEN_RECORDED_DATES")
            self.assertNotIn("delisted_date",mid)
            end=get("2026-12-14")
            self.assertEqual(end["status"],"OFFICIAL_DELIST_DATE_REACHED")
            self.assertEqual(end["delisted_date"],"2026-12-14")
            self.assertEqual(get("2026-12-14","4")["status"],"UNVERIFIED_DELISTING_DATES")
            self.assertEqual(get("2026-12-14","5")["status"],"AMBIGUOUS_DELISTING_RECORD")
            self.assertEqual(get("2026-12-14","6")["status"],"NO_OFFICIAL_DELISTING_RECORD")
            self.assertIsNone(get("2026-12-14","7")["agency"])
            self.assertEqual(get("2026-12-18")["status"],"CUTOFF_AFTER_CAPTURE")
            self.assertEqual(c.total_changes,before)
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator='csv:lines:5-5'",(r["document_id"],))
            self.assertEqual(get("2026-12-14")["status"],"SNAPSHOT_UNAVAILABLE")
