import tempfile,unittest
from pathlib import Path
from core.db import connect,source,digest
from core.invoice_draw import KEY,URL,parse,store,evaluate
from core.usability import latest,record
from core.rehydrate import reload_solver_models

def fixture(conflict=False):
    items=[("特別獎","12345678","8","1,000萬"),("特獎","23456789","8","200萬"),
           ("頭獎","00000 001 12345 678 98765 432","8","20萬"),("二獎","","7","4萬"),
           ("三獎","","6","1萬"),("四獎","","5","4千"),("五獎","","4","1千"),("六獎","","3","2百")]
    table="<table>"+''.join(f"<tr><td>{k}</td><td>{n} 同期統一發票收執聯末{d}位數號碼相同者獎金{a}元</td></tr>" for k,n,d,a in items)+"<tr><td colspan='2'>領獎期間自115年12月06日起至116年03月05日止</td></tr></table>"
    return ("<html><a>115年09-10月中獎號碼單</a><a>115年07-08月中獎號碼單</a>"+table+(table.replace("2百元","3百元") if conflict else table)+"</html>").encode()

class InvoiceDrawTests(unittest.TestCase):
    def test_published_table_deduplication_and_reopen(self):
        raw=fixture()
        parsed=parse(raw)
        self.assertEqual(parsed["period"],"2026-09/10")
        self.assertEqual(parsed["tiers"][2]["numbers"][0],"00000001")
        self.assertEqual(parsed["tiers"][-1]["amount_twd"],200)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"db.sqlite"
            with connect(path) as c:
                source(c,KEY,URL,KEY)
                r=store(c,raw,digest(raw))
                out=evaluate(c,"run",{KEY:r},latest,record,"2026-12-06")
                self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
                self.assertTrue(out["within_published_dates"])
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in out["checks"]))
            with connect(path) as c:
                self.assertEqual(reload_solver_models(c,"run")["reloaded"],6)
    def test_conflict_and_unknown_layout_fail(self):
        with self.assertRaisesRegex(ValueError,"conflicting"):
            parse(fixture(True))
        with self.assertRaises(ValueError):
            parse(fixture().replace(b"00000 001",b"00000"))
