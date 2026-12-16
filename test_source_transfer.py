import gzip
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from urllib3.exceptions import ReadTimeoutError
from core import pipeline
from core.db import digest
from core.run_acceptance import summarize

class Response:
    def __init__(self, body, interrupted=False):
        self.body=body
        self.interrupted=interrupted
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def raise_for_status(self):pass
    def iter_content(self,size):
        yield self.body[:8]
        if self.interrupted:
            raise requests.exceptions.ChunkedEncodingError("partial raw response")
        yield self.body[8:]

class SourceTransfer(unittest.TestCase):
    def test_retry_starts_over_after_interrupted_body(self):
        raw=b'{"public_data":"complete"}'
        with tempfile.TemporaryDirectory() as t,patch.object(pipeline,"RAW",Path(t)), \
             patch.object(pipeline.requests,"get",side_effect=[Response(b"WRONG_PARTIAL",True),Response(raw)]) as get, \
             patch.object(pipeline.time,"sleep",return_value=None):
            got,h=pipeline.fetch("https://example.test/open")
            self.assertEqual((got,h),(raw,digest(raw)))
            archive,=Path(t).glob("*.gz")
            self.assertEqual(gzip.decompress(archive.read_bytes()),raw)
            self.assertEqual(get.call_count,2)

    def test_diagnostics_distinguish_stream_timeout_without_raw_message(self):
        error=requests.ConnectionError(ReadTimeoutError(None,"secret-url","private details"))
        import_failure=pipeline.failure_info(error)
        self.assertEqual(import_failure,{"error":"ConnectionError","transport_reason":"READ_TIMEOUT"})
        self.assertEqual(summarize({"sources":{"order":{"status":"FAILED",**import_failure}}})["failed_source_diagnostics"]["order"],import_failure)

    def test_tls_error_is_not_retried_or_bypassed(self):
        err=requests.exceptions.SSLError("private diagnostic")
        with patch.object(pipeline,"fetch_once",side_effect=err) as get,patch.object(pipeline.time,"sleep") as sleep:
            with self.assertRaises(requests.exceptions.SSLError):
                pipeline.fetch("https://example.test/open")
            self.assertEqual(get.call_count,1)
            sleep.assert_not_called()
        self.assertEqual(pipeline.failure_info(err)["transport_reason"],"TLS_ERROR")
