import json,tempfile,unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from core.db import connect,digest
from core.commerce import BASE,TRENDING,collect

UID="20000000-0000-4000-8000-000000000001"
URL=BASE+"/p/"+UID

class CommerceVersions(unittest.TestCase):
    def test_same_raw_snapshot_aging_and_exact_evidence(self):
        listing={"currency":"TWD","items":[{"id":UID,"productUrl":URL}]}
        obj={"id":UID,"currency":"TWD","productUrl":URL,"title":"sample","stores":[
            {"store":"old","storeUrl":"https://old.example/item","price":1,"inStock":False,"dataDate":"2026-12-10"},
            {"store":"A","storeUrl":"https://a.example/item","price":100,"inStock":True,"dataDate":"2026-12-10"},
            {"store":"B","storeUrl":"https://b.example/item","price":150,"inStock":True,"dataDate":"2026-12-10"},
            {"store":"C","storeUrl":"https://c.example/item","price":200,"inStock":True,"dataDate":"2026-12-11"}]}
        def fetch(url):
            raw=json.dumps(listing if url==TRENDING else obj).encode()
            return raw,digest(raw)
        with tempfile.TemporaryDirectory() as tmp,patch("core.commerce.time.sleep"):
            c=connect(Path(tmp)/"test.sqlite")
            self.addCleanup(c.close)
            first=collect(c,"first",fetch,date(2026,12,17))
            self.assertEqual(first["merchant_observations"],3)
            self.assertEqual(first["top_observed_savings"][0]["gross_observed_savings_twd"],50)
            witness=first["top_observed_savings"][0]["witnesses"][0]
            self.assertEqual(witness["lower_store"],"A")
            self.assertEqual(witness["higher_store"],"B")
            self.assertEqual(c.execute("SELECT locator FROM evidence WHERE id=?",(witness["lower_evidence"],)).fetchone()[0],"stores:1")
            next_run=collect(c,"next",fetch,date(2026,12,18))
            self.assertEqual(next_run["merchant_observations"],1)
            self.assertEqual(next_run["top_observed_savings"],[])
            active=c.execute("SELECT id FROM documents WHERE source_id=? AND system_to IS NULL",("commerce:"+UID,)).fetchone()[0]
            self.assertEqual(c.execute("SELECT locator FROM document_sections WHERE document_id=?",(active,)).fetchall(),[("stores:3",)])
            empty=collect(c,"empty",fetch,date(2026,12,19))
            self.assertEqual(empty["empty_products"],1)
            self.assertEqual(c.execute("SELECT status FROM sources WHERE id=?",("commerce:"+UID,)).fetchone()[0],"NO_ELIGIBLE_OBSERVATIONS")
            self.assertEqual(c.execute("SELECT count(*) FROM documents WHERE source_id=?",("commerce:"+UID,)).fetchone()[0],3)
