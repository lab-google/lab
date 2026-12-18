from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import gzip,json,unittest

from core import cpc_retail_prices as p
from core.db import check,connect,digest,source
from core.pipeline import URLS,index
from core.rehydrate import reload_solver_models
from core.usability import record

CODE="113F 1209500"
FUTURE="113F 1509500"
MARINE="113F 5100700"
NO_PAIR="113F 1990000"


def raw_rows():
    def record(code,name,price,day,outlet="中油自營站",unit="元/ 公升"):
        return dict(zip(("型別名稱",*p.FIELDS,"參考牌價_金額","營業稅_稅捐","貨物稅","牌價生效日期"),
                        (p.TYPE,code,name,"散裝","一般自用客戶 ",outlet,unit,price,"5","內含",day),strict=True))
    return [record(CODE,"95無鉛汽油",32.7,"1141214"),
            record(MARINE,"海運輕柴油",29_900,"1141214","中油自營漁船站","元/公秉"),
            record(FUTURE,"95E3酒精汽油",32.7,"1881221"),
            record(NO_PAIR,"同價不同品號",32.7,"1141214")]


def html(price="32.7",date="2025/12/14"):
    def tr(values):return "<tr>"+"".join(f"<td>{v}</td>" for v in values)+"</tr>"
    content=(f'<span id="Label_prodtype">「汽柴油零售」參考牌價表</span>'
         f'<span id="Label_Date">實施日期:{date}</span><table id="MyGridView">'+tr(p.HEAD)
         +tr([CODE,"95無鉛汽油","散裝","一般自用客戶","中油自營站","元/ 公升",price,"5%","內含",""])
         +tr([MARINE,"海運輕柴油","散裝","一般自用客戶","中油自營漁船站","元/ 公秉","29,900","5%","內含",""])+"</table>")
    return content.encode()


class CpcPriceTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()));self.db=self.root/"lab.sqlite"
        self.c=self.enterContext(closing(connect(self.db)));self.results={}
        for k,b in ((p.DATA,json.dumps(raw_rows(),ensure_ascii=False).encode()),(p.BOARD,html())):
            self.assertEqual(URLS[k],p.URLS[k]);source(self.c,k,URLS[k],k)
            self.store(k,b)
    def store(self,k,raw):
        sha=digest(raw);(self.root/(sha+".gz")).write_bytes(gzip.compress(raw))
        self.results[k]=index(self.c,k,raw,sha)
    def get(self,k=CODE,effective="2025-12-14",known="2100-01-01T00:00:00Z"):
        return p.lookup(self.c,self.root,[self.results[q]["raw_sha256"] for q in p.URLS],k,effective,known)

    def test_scope_exact_date_no_future_no_duplicate_price_join(self):
        ok=self.get()
        self.assertEqual(ok["quote"]["reference_amount_exact_twd"],"327/10")
        self.assertEqual(ok["quote"]["reported_commodity_tax_column"],"內含")
        self.assertEqual(self.get(MARINE)["status"],"UNSUPPORTED_SALES_SCOPE")
        self.assertEqual(self.get(FUTURE,"2099-12-21")["status"],"NOT_EFFECTIVE_IN_ARCHIVED_OBSERVATION")
        self.assertEqual(self.get(NO_PAIR)["status"],"SOURCE_PAIR_MISSING_FOR_EXACT_DATE")
        self.assertEqual(self.get(effective="2025-12-13")["status"],"NO_EXACT_PRODUCT_EDITION")
        self.assertEqual(self.get(known="2025-12-15T00:00:00+08:00")["status"],"NOT_KNOWN_AT_CUTOFF")

    def test_rehydrate_and_fail_closed_on_source_or_sqlite_disagreement(self):
        r=p.audit(self.c,"checks",self.results,self.root,record)
        self.assertEqual(r["status"],"DIAGNOSTIC_Z3")
        self.assertEqual(len(r["checks"]),1)
        self.assertEqual(len(r["uncorroborated_or_future"]),2)
        check(self.c);self.c.commit()
        with closing(connect(self.db)) as c:
            r=reload_solver_models(c,"checks")
            self.assertEqual((r["status"],r["reloaded"]),("PASS",1))
        self.store(p.BOARD,html("32.8"))
        self.assertEqual(self.get()["status"],"SOURCES_DISAGREE")
        self.c.execute("UPDATE document_sections SET text='forged price' WHERE locator=?",(CODE+":2025-12-14",))
        self.assertEqual(self.get()["status"],"UNVERIFIED_ARCHIVE")
        self.assertNotEqual(reload_solver_models(self.c,"checks")["status"],"PASS")

    def test_rejects_duplicate_product_date_or_swapped_heading(self):
        rows=raw_rows()
        with self.assertRaises(ValueError):p.parse(p.DATA,json.dumps(rows+[rows[0]],ensure_ascii=False).encode())
        with self.assertRaises(ValueError):p.parse(p.BOARD,html().replace("計價單位".encode(),"金額".encode()))
        for weird in ("32,7","3e7","NaN","-1"):
            with self.assertRaises(ValueError):p.plausible_price(weird)
