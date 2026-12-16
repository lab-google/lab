import tempfile
import unittest
from pathlib import Path
from core.db import connect,source,document,section,digest,now
from core.evidence_search import init,gap_evidence,update_index

class GapEvidenceTests(unittest.TestCase):
    def test_current_exact_text_and_historical_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            c=connect(Path(tmp)/"lab.sqlite")
            self.addCleanup(c.close)
            init(c)
            source(c,"fixture","https://example.org/catalog","test")
            raw=digest(b"raw")
            doc,_=document(c,"fixture","A",{"v":1},raw,{"source_url":"https://example.org/A"})
            sid=section(c,doc,"row 1","回饋上限五百元。")
            gid=digest("gap")
            stamp=now()
            c.execute("INSERT INTO research_gaps VALUES(?,?,?,'OPEN',?,?)",(gid,"bank","missing terms",stamp,stamp))
            for phrase in ("回饋上限","五百元"):
                c.execute("INSERT INTO gap_candidates VALUES(?,?,?,?)",(gid,sid,phrase,stamp))
            update_index(c)
            hits=gap_evidence(c,gid)["candidates"]
            self.assertEqual(len(hits),1)
            self.assertEqual(hits[0]["section_text"],"回饋上限五百元。")
            self.assertEqual(hits[0]["url"],"https://example.org/A")
            self.assertEqual(hits[0]["raw_sha256"],raw)
            self.assertEqual(len(hits[0]["matched_phrases"]),2)
            self.assertTrue(hits[0]["current_source_observation"])
            document(c,"fixture","A",{"v":2},digest(b"new"))
            self.assertEqual(gap_evidence(c,gid)["candidates"],[])
            self.assertFalse(gap_evidence(c,gid,include_historical=True)["candidates"][0]["current_source_observation"])
            self.assertEqual(gap_evidence(c,digest("missing"))["status"],"NOT_FOUND")

    def test_bounds(self):
        with self.assertRaises(ValueError):
            gap_evidence(None,"bad")
