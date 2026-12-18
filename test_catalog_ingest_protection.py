import csv,io
from unittest import TestCase
from core.catalog_versions import update
from core.db import connect,digest,source
from core.pipeline import URLS,failure_info,index


class CatalogImportProtection(TestCase):
    def test_syntactically_full_large_listing_cannot_hide_missing_ids_or_replay_history(self):
        def row(i):return {"資料集識別碼":str(i),"資料集名稱":f"官方資料集 {i}"}
        base=[row(i) for i in range(1,1001)]
        reshuffled=base[200:]+[row(i) for i in range(1001,1301)]
        boundary=base[100:]+[row(i) for i in range(1001,1101)]
        with connect(":memory:") as c:
            update(c,base,"a")
            def current():
                return c.execute("SELECT dataset_id,version_hash FROM catalog_dataset_versions WHERE system_to IS NULL ORDER BY dataset_id").fetchall()
            before=current();changes=c.total_changes
            with self.assertRaisesRegex(ValueError,"identifier coverage dropped") as reject:update(c,reshuffled,"partial")
            self.assertEqual(current(),before)
            self.assertEqual(c.total_changes,changes)
            self.assertEqual(failure_info(reject.exception)["catalog_coverage"],
                           {"previous_unique_ids":1000,"incoming_unique_ids":1100,"retained_unique_ids":800,"required_retained_unique_ids":900})
            accepted=update(c,boundary,"b")
            self.assertEqual(accepted["coverage"]["retained_unique_ids"],900)
            after=current();changes=c.total_changes
            with self.assertRaisesRegex(ValueError,"older snapshot replay"):update(c,base,"a")
            self.assertEqual(current(),after)
            self.assertEqual(c.total_changes,changes)
            same=update(c,boundary,"b")
            self.assertEqual(same["changes"],{"unchanged":1000})

    def test_transport_digest_and_csv_shape_precede_any_catalog_writes(self):
        headers=["資料集識別碼","資料集名稱","資料下載網址","提供機關"]
        f=io.StringIO();w=csv.writer(f);w.writerow(headers);w.writerow(["1","名稱","https://example.invalid/file","機關"])
        raw=f.getvalue().encode("utf-8-sig")
        with connect(":memory:") as c:
            source(c,"government",URLS["government"],"government")
            before=c.total_changes
            malformed=raw+b'2,"title",https://example.invalid/file\n'
            with self.assertRaisesRegex(ValueError,"row width"):index(c,"government",malformed,digest(malformed))
            with self.assertRaisesRegex(ValueError,"raw digest"):index(c,"government",raw,"a"*64)
            self.assertEqual(c.total_changes,before)
            self.assertEqual(index(c,"government",raw,digest(raw))["status"],"INDEXED")
