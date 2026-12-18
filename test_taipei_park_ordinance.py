import unittest
from core.db import canonical,connect,digest,document,section,source

class TaipeiParkOrdinance(unittest.TestCase):
    def test_promulgation_effect_and_later_public_evidence_do_not_merge(self):
        from core import taipei_park_ordinance as o
        with connect(":memory:") as c:
            def put(key,rows):
                source(c,key,o.URLS[key],key)
                sha=digest([key,rows])
                doc,_=document(c,key,"snapshot",o.version(key,sha,rows),sha,{"source_url":o.URLS[key],"rows":len(rows)})
                for r in rows:section(c,doc,r["locator"],canonical(r))
                return sha,doc
            head={"article":0,"title":o.TITLE,"published":"2024-01-12","order":o.ORDER,"locator":"header"}
            rows=[head,*({"article":i,"text":f"條文{i}","locator":f"article:{i}"} for i in range(1,20))]
            texts,doc=put(o.TEXT,rows)
            cover={"role":"cover","published_issue":"2024-03-04","locator":"cover"}
            note={"role":"notice","title":o.TITLE,"notice_date":"2024-02-22","order":o.ORDER,"promulgated":"2024-01-12",
                  "stated_effective_date":"2024-01-14","locator":"notice"}
            note_sha,_=put(o.GAZETTE,[cover,note])
            def get(asof,proof="2024-03-04"):
                return o.lookup(c,texts,note_sha,3,asof,evidence_by=proof)
            changes=c.total_changes
            self.assertEqual(get("2024-01-11"),{"status":"BEFORE_PROMULGATION"})
            self.assertEqual(get("2024-01-14","2024-03-03"),{"status":"CORROBORATION_NOT_YET_PUBLISHED"})
            self.assertEqual(get("2024-01-13")["status"],"PROMULGATED_BEFORE_STATED_EFFECT")
            picked=get("2024-01-14")
            self.assertEqual(picked["status"],"REPORTED_EFFECT_DATE_REACHED")
            self.assertEqual(picked["text"],"條文3")
            self.assertEqual(c.total_changes,changes)
            wrong,_=put(o.GAZETTE,[cover,{**note,"order":"另一修正令"}])
            self.assertEqual(o.lookup(c,texts,wrong,3,"2024-01-14",evidence_by="2024-03-04"),
                             {"status":"SOURCE_IDENTITY_MISMATCH"})
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator='article:12'",(doc,))
            self.assertEqual(get("2024-01-14"),{"status":"SNAPSHOT_UNAVAILABLE"})
