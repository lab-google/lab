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

    def test_strict_replay_requires_original_before_exact_instant_and_keeps_earlier_duplicate_capture(self):
        from core import catalog_delistings as dl
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import gzip

        def body(title):
            f=io.StringIO(); w=csv.writer(f); w.writerow(dl.FIELDS)
            w.writerow(("31",title,"機關","20261101","20261201"))
            w.writerow(("32","第二筆","機關","20261001","20261101"))
            return f.getvalue().encode()

        raw=body("含換行\n的標題"); other=body("第二版"); sha=digest(raw)
        with TemporaryDirectory() as tmp, connect(":memory:") as c:
            source(c,dl.KEY,dl.URL,dl.KEY)
            ids=[dl.store(c,b,digest(b))["document_id"] for b in (raw,other,raw)]
            stamps=("2026-12-18T09:30:00+08:00","2026-12-18T02:00:00+00:00","2026-12-18T04:00:00+00:00")
            for doc,stamp in zip(ids,stamps):c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(stamp,doc))
            def strict(when="2026-12-18T01:30:00+00:00",as_of="2026-12-01"):
                return dl.lookup(c,sha,"31",as_of,known_at=when,raw_dir=tmp)
            unavailable={"status":"SNAPSHOT_UNAVAILABLE"}
            path=Path(tmp)/(sha+".gz")
            self.assertEqual(strict(),unavailable)
            path.write_bytes(gzip.compress(raw))
            self.assertEqual(strict("2026-12-18T01:29:59.999999Z"),unavailable)
            checked=strict()
            self.assertEqual(checked["provenance"]["document_id"],ids[0])
            self.assertEqual(checked["provenance"]["rows"][0]["locator"],"csv:lines:2-3")
            self.assertTrue(checked["provenance"]["original_csv_replayed"])
            self.assertNotIn("delisted_date",strict(as_of="2026-11-30"))
            self.assertEqual(strict("2026-12-18T04:00:00Z")["provenance"]["document_id"],ids[2])
            for bad in (b"bad",gzip.compress(other),gzip.compress(raw)[:-4]):
                path.write_bytes(bad);self.assertEqual(strict(),unavailable)
            elsewhere=Path(tmp)/"other.gz";elsewhere.write_bytes(gzip.compress(raw))
            path.unlink();path.symlink_to(elsewhere)
            self.assertEqual(strict(),unavailable)
            path.unlink()
            with self.assertRaises(ValueError):strict("2026-12-18T01:30:00")
            for kwargs in ({"known_at":stamps[0]},{"raw_dir":tmp}):
                with self.assertRaises(ValueError):dl.lookup(c,sha,"31","2026-12-01",**kwargs)
            # Even a self-consistent altered index with its normalized digest
            # re-sealed does not match the physical bytes for an unrelated row.
            from core.db import canonical
            path.write_bytes(gzip.compress(raw))
            rows=dl.parse_rows(raw,sha);rows[1]["title"]="改過的無關列"
            c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator=?",
                      (canonical(rows[1]),ids[0],rows[1]["locator"]))
            c.execute("UPDATE documents SET sha256=? WHERE id=?",(digest(dl.payload(sha,rows)),ids[0]))
            self.assertEqual(strict(),unavailable)
