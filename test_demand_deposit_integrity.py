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
