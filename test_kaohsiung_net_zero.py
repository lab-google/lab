from unittest import TestCase
from core.db import canonical,connect,digest,document,section,source

class KaohsiungOrdinance(TestCase):
    def test_council_and_cabinet_stages_do_not_expose_later_published_articles(self):
        from core import kaohsiung_net_zero as k
        with connect(":memory:") as c:
            def put(key,rows):
                sha=digest([key,rows]);source(c,key,k.URLS[key],key)
                doc,_=document(c,key,"snapshot",k.version(key,sha,rows),sha,{"source_url":k.URLS[key],"rows":len(rows)})
                for r in rows:section(c,doc,r["loc"],canonical(r))
                return sha,doc
            h={"loc":"header","title":k.TITLE,"promulgation":"2024-06-03","order":k.ORDER}
            law,doc=put(k.LAW,[h,*({"loc":f"article:{i}","article":i,"text":f"條文{i}"} for i in range(1,27))])
            events={"loc":"process","title":k.TITLE,"passed":"2023-06-28","confirmed":"2024-05-10"}
            progress,_=put(k.PROCESS,[events])
            def query(d):return k.lookup(c,law,progress,5,d)
            changes=c.total_changes
            self.assertEqual(query("2023-06-27"),{"status":"BEFORE_REPORTED_COUNCIL_PASSAGE"})
            during=query("2023-06-28")
            self.assertEqual(during["status"],"COUNCIL_PASSED_ONLY")
            self.assertNotIn("text",during)
            self.assertNotIn("reported_cabinet_confirmation",during)
            during=query("2024-05-10")
            self.assertEqual(during["status"],"CABINET_CONFIRMED_NOT_PROMULGATED")
            self.assertNotIn("text",during)
            self.assertNotIn("promulgated",during)
            actual=query("2024-06-03")
            self.assertEqual((actual["status"],actual["text"],actual["promulgated"]),("PROMULGATED_VERSION_PRESENT","條文5","2024-06-03"))
            self.assertEqual(c.total_changes,changes)
            reversed_process,_=put(k.PROCESS,[{**events,"confirmed":"2023-04-10"}])
            self.assertEqual(k.lookup(c,law,reversed_process,5,"2024-06-03"),{"status":"UNVERIFIED_PROCEDURE"})
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator='article:6'",(doc,))
            self.assertEqual(query("2024-06-03"),{"status":"SNAPSHOT_UNAVAILABLE"})
