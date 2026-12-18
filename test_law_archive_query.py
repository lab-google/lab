import gzip
import json
from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from core.corpus_reconciliation import reconcile
from core.db import connect,digest,source
from core.pipeline import URLS,laws

PCODE="A0030055"
LAW={"LawName":"測試文本","LawURL":"https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode="+PCODE,
     "LawArticles":[{"ArticleNo":"第 1 條","ArticleContent":"測試第一條"},
                    {"ArticleNo":"第 2 條","ArticleContent":"指定版本第二條"}]}


class LawArchiveQuery(TestCase):
    def test_exact_raw_sha_public_code_and_article_require_unchanged_archive_and_sqlite(self):
        from core.law_archive_query import lookup
        with TemporaryDirectory() as temp,connect(":memory:") as c:
            directory=Path(temp)
            def ingest(payload,run):
                raw=json.dumps({"Laws":[payload]},ensure_ascii=False).encode();sha=digest(raw)
                path=directory/(sha+".gz");path.write_bytes(gzip.compress(raw))
                laws(c,"law",raw,sha)
                self.assertEqual(reconcile(c,run,"law",raw,sha)["status"],"MATCH")
                return sha,path,raw
            source(c,"law",URLS["law"],"law")
            first,path,raw=ingest(LAW,"first")
            edited={**LAW,"LawArticles":[LAW["LawArticles"][0],
                      {"ArticleNo":"第 2 條","ArticleContent":"較晚版本，不得借用"}]}
            second,_,_=ingest(edited,"second")
            def query(sha=first,article="第 2 條",**opts):
                return lookup(c,directory,"law",sha,PCODE,article,**opts)
            before=c.total_changes
            r=query()
            self.assertEqual(r["status"],"VERIFIED_ARCHIVED_ARTICLE")
            self.assertEqual((r["text"],r["locator"],r["raw_sha256"]),("指定版本第二條","1:第 2 條",first))
            self.assertEqual(query(second)["text"],"較晚版本，不得借用")
            cut=(datetime.fromisoformat(r["reconciled_at"])-timedelta(microseconds=1)).isoformat()
            self.assertEqual(query(known_at=cut)["status"],"NOT_KNOWN_AT_CUTOFF")
            self.assertEqual(query(article="第 9 條")["status"],"ARTICLE_NOT_IN_ARCHIVE")
            self.assertEqual(c.total_changes,before)
            path.write_bytes(gzip.compress(b"untrusted replacement"))
            self.assertEqual(query(),{"status":"ARCHIVE_UNAVAILABLE"})
            path.write_bytes(gzip.compress(raw))
            # Full document integrity applies even when a different article is altered.
            c.execute("UPDATE document_sections SET text='不符' WHERE document_id=? AND locator='0:第 1 條'",(r["document_id"],))
            self.assertEqual(query(),{"status":"UNVERIFIED_ARTICLE"})
