import sqlite3
import unittest
from core.db import SCHEMA, document, now, source
from core.daily_report import trace

class DailyEvidenceBasis(unittest.TestCase):
    def test_eligibility_changes_without_replacing_retained_bytes(self):
        with sqlite3.connect(":memory:") as c:
            c.executescript(SCHEMA)
            for kind in ("law", "order"):
                source(c,kind,"https://example.test/"+kind,kind)
                doc,_=document(c,kind,kind,"source sample","f"*64)
                c.execute("INSERT INTO laws VALUES(?,?,?,?,?,?,?)",
                          (kind,kind,kind,"https://example.test/"+kind,doc,now(),"LISTED"))
            first=trace(c,"r1",{})
            self.assertEqual(first["eligible_source_documents"],2)
            source(c,"order","https://example.test/order","order","FAILED")
            outage=trace(c,"r2",{"order":{"status":"FAILED"}})
            self.assertEqual(outage["data_version"],first["data_version"])
            self.assertEqual(outage["eligible_source_documents"],1)
            self.assertNotEqual(outage["evidence_basis_version"],first["evidence_basis_version"])
            source(c,"order","https://example.test/order","order")
            self.assertEqual(trace(c,"r3",{})["evidence_basis_version"],first["evidence_basis_version"])
            c.execute("UPDATE laws SET status='NOT_SEEN' WHERE id='order'")
            missing=trace(c,"r4",{})
            self.assertEqual(missing["eligible_source_documents"],1)
            self.assertEqual(missing["evidence_basis_version"],outage["evidence_basis_version"])
            self.assertEqual(missing["active_source_documents"],2)
