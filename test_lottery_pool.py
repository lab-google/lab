from contextlib import closing
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core import lottery_pool as pool
from core.db import connect,check,digest,source
from core.lottery import EXPECTED
from core.rehydrate import reload_solver_models
from core.usability import record


def tr(*values):
    return "<tr>"+"".join(f"<td>{v}</td>" for v in values)+"</tr>"


def fixture():
    games=[]
    for i,game in enumerate(pool.GAMES,1):
        ident=tr("遊戲",game)+tr("期別","第11500000"+str(i)+"期")+tr("開獎日期","民國115年12月17日")
        rows=[]
        for n,t in enumerate(EXPECTED[game][0].split()):
            rows.append(tr(t,"同一遊戲的模式","100","12" if n==0 else "","0" if n==0 else "5","0" if n==0 else "19"))
        summary=tr(pool.HEADLINE,"新臺幣",str(100*len(rows)+13),"元整")
        prizes=tr("本期獎金分配")+tr(*pool.HEADER)+"".join(rows)
        games.append("<table>"+tr("<table>"+ident+"</table>")+tr("<table>"+summary+"</table>")+tr("<table>"+prizes+"</table>")+"</table>")
    return ("<title>獎號與獎金分配</title>"+"".join(games))


class LotteryPoolTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)))
        source(self.c,pool.SOURCE,pool.URL,pool.SOURCE)
        self.sha=self.ingest(fixture())

    def ingest(self,s):
        raw=s.encode();sha=digest(raw)
        (self.root/(sha+".gz")).write_bytes(gzip.compress(raw))
        self.assertEqual(pool.store(self.c,raw,sha),"OBSERVED")
        return sha

    def call(self,game="威力彩",issue="115000001",at="2100-01-01T01:00:00Z"):
        return pool.lookup(self.c,self.root,self.sha,game,issue,at)

    def test_same_archive_keeps_published_total_and_zero_winner_pool_distinct(self):
        result=self.call()
        self.assertEqual(result["status"],pool.STATUS)
        self.assertEqual(result["amounts"],{"total_of_published_tier_cells_twd":1012,"announced_minus_tier_cells_twd":1,
                         "announced_awards_at_winning_entry_counts_twd":855,"pool_in_zero_winner_rows_twd":112,
                         "unassigned_pool_minus_awards_in_positive_winner_rows_twd":45})
        self.assertIsNone(result["entry"]["tiers"][1]["prior_pool_twd"])
        report={"pool_rows":"OBSERVED","raw_sha256":self.sha,
                "observations":[{"game":g,"issue":f"11500000{i}"} for i,g in enumerate(pool.GAMES,1)]}
        self.assertEqual(pool.audit(self.c,"case",report,self.root,record)["status"],"DIAGNOSTIC_Z3")
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            found=reload_solver_models(c,"case")
            self.assertEqual((found["status"],found["reloaded"]),("PASS",6))
            c.execute("UPDATE document_sections SET text='altered' WHERE locator='威力彩:115000001'")
            self.assertNotEqual(reload_solver_models(c,"case")["status"],"PASS")

    def test_scope_selection_and_time(self):
        self.assertEqual(self.call(issue="115000002")["status"],"EXACT_DRAW_NOT_IN_ARCHIVE")
        self.c.execute("UPDATE documents SET fetched_at='2026-12-19T00:10:00+08:00' WHERE external_id=?",(pool.KIND,))
        self.assertEqual(self.call(at="2026-12-18T16:09:59Z")["status"],"NOT_KNOWN_AT_CUTOFF")
        self.assertEqual(self.call(at="2026-12-18T16:10:00Z")["status"],pool.STATUS)
        self.c.execute("UPDATE documents SET fetched_at='2026-12-16T00:10:00+08:00' WHERE external_id=?",(pool.KIND,))
        self.assertEqual(self.call()["status"],"UNVERIFIED_ARCHIVE")
        with self.assertRaises(ValueError):self.call(at="2026-12-18")

    def test_explicit_column_order_and_content_integrity(self):
        s=fixture()
        self.assertEqual(len(pool.index(s.encode())),2)
        swapped=s.replace("上期累積獎金總額</td><td>中獎注數","中獎注數</td><td>上期累積獎金總額",1)
        self.assertEqual([x["game"] for x in pool.index(swapped.encode())],["大樂透"])
        self.c.execute("UPDATE document_sections SET text='changed' WHERE locator='威力彩:115000001'")
        self.assertEqual(self.call()["status"],"UNVERIFIED_ARCHIVE")
