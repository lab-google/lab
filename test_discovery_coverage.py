from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import gzip
from core.db import connect, digest
from core.discovery import fetch_discovered


class Response:
    def __init__(self, data, status=200, mime="text/csv"):
        self.data, self.status_code, self.headers = data, status, {"Content-Type":mime}
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        pass
    def iter_content(self, n):
        yield self.data


class DiscoveryCoverage(TestCase):
    def case(self, raw, status=200):
        with TemporaryDirectory() as t, connect(Path(t)/"db.sqlite") as c:
            c.execute("INSERT INTO sources VALUES(?,?,?,?,?,?)",
                      ("discovered:test", "https://data.gov.tw/test.csv","discovered:benefit",
                       None,"2000-01-01T00:00:00+00:00","DISCOVERED"))
            with patch("requests.get",return_value=Response(raw,status)):
                out=fetch_discovered(c,"test",t)["results"][0]
            count=c.execute("SELECT count(*) FROM document_sections").fetchone()[0]
            if status==200:
                self.assertEqual(out["raw_sha256"],digest(raw))
                self.assertEqual(gzip.decompress((Path(t)/"raw"/(digest(raw)+".gz")).read_bytes()),raw)
            else:
                self.assertIsNone(out["raw_sha256"])
            return out,count
    def test_bad_rows_remain_archived_but_are_not_indexed(self):
        for raw,reason,status in [(b"a,b\n1\n","RAGGED_CSV_ROW",200),
                                  (b"a,b\n1,2,3\n","RAGGED_CSV_ROW",200),
                                  (b"a, a\n1,2\n","UNKNOWN_CSV_SCHEMA",200),
                                  (b"a,b\n1,\"2\n","INVALID_CSV",200),
                                  (b"", "HTTP_NOT_200",403)]:
            with self.subTest(reason=reason,status=status):
                r,count=self.case(raw,status)
                self.assertEqual((r["status"],r["error"],r["http_status"],count),("FAILED",reason,status,0))
    def test_explicitly_lists_valid_rows_beyond_index_limit(self):
        r,count=self.case(b"a,b\n"+b"1,\n"*1001)
        self.assertEqual((r["status"],r["http_status"],r["rows"],r["indexed_rows"],r["not_indexed_rows"],count),
                         ("INVENTORY_ONLY",200,1001,1000,1,1000))
