import unittest
from datetime import date

from core.db import connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import deposit


def archive(day,rate):
    return ('<p>掛牌日期：'+day+'</p><table><tr><td>活期存款</td><td>'+rate+'</td></tr>'
            '<tr><td>活期儲蓄存款</td><td>0.30</td></tr></table>').encode()


class DemandDepositIntegrityTest(unittest.TestCase):
    def test_older_receipt_is_exact_and_changes_in_another_row_fail_closed(self):
        k="bank_deposit"
        with connect(":memory:") as c:
            source(c,k,URLS[k],"bank")
            a,b=archive("2026/12/14","0.20"),archive("2026/12/15","0.25")
            first=index(c,k,a,digest(a))
            newer=index(c,k,b,digest(b))
            old=deposit(c,"old",{k:first},as_of=date(2026,12,16))
            self.assertEqual((old["status"],old["quoted_date"],old["freshness"]),("PARTIAL_Z3","2026-12-14","HISTORICAL"))
            self.assertEqual(deposit(c,"other",{k:newer},as_of=date(2026,12,16))["quoted_date"],"2026-12-15")
            self.assertEqual(deposit(c,"wrong",{k:{**first,"document_id":newer["document_id"]}},as_of=date(2026,12,16))["status"],"FAILED")
            self.assertGreater(reload_solver_models(c,"old")["reloaded"],0)
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator='1'",(first["document_id"],))
            blocked=deposit(c,"tamper",{k:first},as_of=date(2026,12,16))
            self.assertEqual((blocked["status"],blocked["checks"],blocked["unverified_sources"]),("FAILED",[],[k]))
            with self.assertRaisesRegex(ValueError,"raw identity"):
                index(c,k,b,"0"*64)


    def test_html_and_cbc_reject_post_capture_rows_and_unzoned_archive(self):
        from test_cbc_term_deposits import DEMAND,make
        with connect(":memory:") as c:
            for k,data in (("bank_deposit",archive("2026/12/15","0.25")),
                           ("bank_deposit_cbc",make([DEMAND]))):
                with self.subTest(key=k):
                    source(c,k,URLS[k],"bank")
                    receipt=index(c,k,data,digest(data))
                    key=receipt["document_id"]
                    def check(stamp,run):
                        c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(stamp,key))
                        return deposit(c,run,{k:receipt},as_of=date(2026,12,18))
                    passed=check("2026-12-14T16:00:00+00:00",k+"-correct")
                    self.assertEqual((passed["status"],passed["quoted_date"]),("PARTIAL_Z3","2026-12-15"))
                    earlier=check("2026-12-14T15:59:59+00:00",k+"-earlier")
                    self.assertEqual((earlier["status"],earlier["checks"],earlier["post_capture_rows_excluded"]),
                                     ("FAILED",[],2 if k=="bank_deposit" else 1))
                    unknown=check("2026-12-14T16:00:00",k+"-unknown")
                    self.assertEqual((unknown["status"],unknown["unverified_sources"]),("FAILED",[k]))
