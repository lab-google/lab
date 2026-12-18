import tempfile
import unittest
from pathlib import Path
from core.action_store import init,current_actions
from core.db import connect,digest,document,evidence,section,source
from core.domain_actions import fx_actions
from core.fx_quote_time import explicit_quote_time,live_quote_time,quote_instant,quote_inventory,MARKER
from core.rehydrate import reload_solver_models
from core.usability import record
from lab import compare_rates

def row(source,stamp,bid="31",ask="32"):
    return {"source":source,"source_time":stamp,"currency":"USD","kind":"cash","bid":bid,"ask":ask}

class FXQuoteTimeTests(unittest.TestCase):
    def test_unlabelled_or_conflicting_timestamps_not_used(self):
        self.assertIsNone(explicit_quote_time("s01","新聞時間 2026/12/15 08:55"))
        self.assertEqual(explicit_quote_time("s01","新聞 2026/12/15 08:55 牌價最新掛牌時間：2026/12/15 09:00"),"2026/12/15 09:00")
        self.assertIsNone(explicit_quote_time("s03","更新時間：2026/12/15 09:00 更新時間：2026/12/15 10:00"))
    def test_malformed_label_or_timestamp_suffix_prevents_freshness(self):
        base="牌價最新掛牌時間：2026/12/15 09:00"
        self.assertEqual(explicit_quote_time("s01",base+" 掛牌時間：2026/12/15 09:00:00"),"2026/12/15 09:00:00")
        for suffix in (":9", ":999", "0", ".123", " 更新 掛牌時間：資料缺漏",
                       " 掛牌時間：2026/02/30 09:00"):
            self.assertIsNone(explicit_quote_time("s01",base+suffix),suffix)
    def test_offset_bearing_timestamp_is_not_mislabeled_taipei_local(self):
        base="更新時間：2026/12/15 09:00"
        for suffix in ("Z", "z", "+00:00", " +09:00", " UTC", " (GMT+0)", " UTC+08:00"):
            with self.subTest(suffix=suffix):
                self.assertIsNone(explicit_quote_time("s03",base+suffix))
        self.assertEqual(explicit_quote_time("s03",base+" 匯率資訊"),"2026/12/15 09:00")

    def test_stale_different_day_and_missing_are_not_paired(self):
        a=row("a","2026/12/16 00:01")
        for stamp in (None,"2026/12/15 23:59","2026/12/16 00:11:01","invalid"):
            b=row("b",stamp,"33","34")
            self.assertEqual(compare_rates([a,b])["comparisons"],0)
        b=row("b","2026/12/16 00:11","33","34")
        self.assertEqual(compare_rates([a,b])["results"][0]["difference_per_unit"],"1")
    def test_fetch_timestamp_does_not_make_an_old_published_quote_current(self):
        at=quote_instant("2026/12/16 00:50")
        self.assertFalse(live_quote_time("2026/12/15 23:59",at))
        with tempfile.TemporaryDirectory() as d:
            from core.fx_quote_time import archive_quotes
            raw='<p>更新時間：2026/12/16 00:43</p><table><tr><td>美元(USD)</td><td>現金</td><td>31</td><td>32</td></tr><tr><td>美元(USD)</td><td>即期</td><td>31.2</td><td>31.8</td></tr></table>'.encode()
            meta={"id":"s04","source_time":"2026/12/16 00:43","layout":"separate",
                  "sha256":digest(raw),"url":"https://www.firstbank.com.tw/sites/fcb/ForexInquiry"}
            c=connect(Path(d)/"fx.db");init(c);source(c,"bank:s04",meta["url"],"fx")
            doc,rows=archive_quotes(c,"bank:s04",meta,raw)
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(at.isoformat(),doc))
            r=next(row for row in rows if row["kind"]=="cash")
            def register_at_fixture(q):
                registered=fx_actions(c,[q],at=at)
                # Replay a fully materialized historical fixture rather than
                # implicitly letting present-day actions enter that old query.
                for rid in registered:
                    c.execute("UPDATE rules SET system_from=? WHERE id=?",(at.isoformat(),rid))
                    c.execute("UPDATE action_ir SET created_at=? WHERE id=?",(at.isoformat(),rid))
                return registered
            ids=register_at_fixture(r);self.assertEqual(len(ids),2)
            self.assertEqual(len(current_actions(c,ids,at)),2)
            forged=register_at_fixture({**r,"ask":"33"})
            self.assertEqual(len(current_actions(c,forged,at)),1)
            sec,original=c.execute("SELECT id,text FROM document_sections WHERE document_id=? AND locator='USD:spot'",(doc,)).fetchone()
            c.execute("UPDATE document_sections SET text='tampered' WHERE id=?",(sec,))
            self.assertEqual(current_actions(c,ids,at),[])
            c.execute("UPDATE document_sections SET text=? WHERE id=?",(original,sec))
            self.assertEqual(current_actions(c,ids,quote_instant("2026/12/16 00:54")),[])
            c.execute("UPDATE documents SET metadata='{}' WHERE id=?",(doc,))
            self.assertEqual(current_actions(c,ids,at),[])
            inv=quote_inventory(c,"fx",[r],record)
            self.assertEqual(inv["status"],"DIAGNOSTIC_Z3")
            diag,=inv["quoted_gap_observations"]
            self.assertEqual((diag["currency"],diag["quote_kind"],diag["quoted_gap_twd_per_unit"],diag["quoted_roundtrip_loss_fraction"]),("USD","cash","1","1/32"))
            inverted=quote_inventory(c,"inverted",[{**r,"ask":"30"}],record)
            self.assertEqual((inverted["status"],inverted["quoted_gap_observations"]),("FAILED",[]))

            self.assertEqual(reload_solver_models(c,"fx")["reloaded"],2)

    def test_duplicate_numeric_format_does_not_discard_quote(self):
        from bs4 import BeautifulSoup
        from lab import quotes
        meta={"id":"s04","source_time":"2026/12/16 00:43","layout":"separate"}
        raw="<table><tr><td>美元(USD)</td><td>即期</td><td>31.00</td><td>32.0</td></tr><tr><td>美元(USD)</td><td>即期</td><td>31</td><td>32.000</td></tr></table>"
        rows=quotes(meta,BeautifulSoup(raw,"html.parser"))
        self.assertEqual(len(rows),1)
        self.assertIn("31.00",rows[0]["evidence"])
        raw=raw.replace("32.000","32.001")
        with self.assertRaisesRegex(ValueError,"conflicting duplicate quote"):
            quotes(meta,BeautifulSoup(raw,"html.parser"))

    def test_bank_archive_checks_raw_digest_and_requires_exact_sqlite_rows(self):
        from core.fx_quote_time import archive_quotes
        from core.db import canonical
        raw='<p>更新時間：2026/12/16 00:43</p><table><tr><td>美元(USD)</td><td>即期</td><td>31</td><td>32</td></tr></table>'.encode()
        key="bank:s04"
        meta={"id":"s04","source_time":"2026/12/16 00:43","layout":"separate","sha256":digest(raw),"url":"https://www.firstbank.com.tw/sites/fcb/ForexInquiry"}
        with tempfile.TemporaryDirectory() as d,connect(Path(d)/"fx.db") as c:
            source(c,key,meta["url"],"bank")
            legacy,_=document(c,key,"snapshot",{"raw_sha256":digest(raw),"parser":MARKER,"source_time":meta["source_time"]},digest(raw))
            doc,rows=archive_quotes(c,key,meta,raw)
            self.assertNotEqual(doc,legacy)
            self.assertEqual(archive_quotes(c,key,meta,raw),(doc,rows))
            with self.assertRaisesRegex(ValueError,"raw identity"):
                archive_quotes(c,key,meta,raw+b" ")
            sec,body=c.execute("SELECT id,text FROM document_sections WHERE document_id=?",(doc,)).fetchone()
            c.execute("UPDATE document_sections SET text=? WHERE id=?",(canonical({"ask":"320"}),sec))
            with self.assertRaisesRegex(ValueError,"archive rows"):
                archive_quotes(c,key,meta,raw)
            c.execute("UPDATE document_sections SET text=? WHERE id=?",(body,sec))
            c.execute("UPDATE documents SET metadata='{}' WHERE id=?",(doc,))
            with self.assertRaisesRegex(ValueError,"archive header"):
                archive_quotes(c,key,meta,raw)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM evidence WHERE document_id=?",(doc,)).fetchone()[0],1)

    def test_exact_readonly_quote_refuses_relabelled_time_or_corrupt_archive(self):
        from core.fx_quote_time import archive_quotes,lookup
        from core.query import readonly
        from core.db import canonical
        raw='<p>更新時間：2026/12/16 00:43</p><table><tr><td>美元(USD)</td><td>即期</td><td>31.25</td><td>32.75</td></tr></table>'.encode()
        sha=digest(raw)
        key="bank:s04"
        stamp="2026-12-16T00:43:00+08:00"
        args=(sha,"s04","USD","spot",stamp)
        meta={"id":"s04","source_time":"2026/12/16 00:43","layout":"separate",
              "sha256":sha,"url":"https://www.firstbank.com.tw/sites/fcb/ForexInquiry"}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"fx.db"
            with connect(path) as c:
                source(c,key,meta["url"],"bank")
                with self.assertRaisesRegex(ValueError,"public page"):
                    archive_quotes(c,key,{**meta,"source_time":"2026/12/16 00:44"},raw)
                with self.assertRaisesRegex(ValueError,"source mismatch"):
                    archive_quotes(c,key,{**meta,"url":"https://example.invalid"},raw)
                doc,_=archive_quotes(c,key,meta,raw)
            with readonly(path) as c:
                result=lookup(c,*args)
                self.assertEqual((result["status"],result["quoted_gap"]),("OBSERVED","3/2"))
                self.assertEqual(result["provenance"]["locator"],"USD:spot")
                self.assertEqual(c.total_changes,0)
                self.assertEqual(lookup(c,*args[:-1],"2026-12-16T00:44:00+08:00")["status"],"OBSERVATION_UNAVAILABLE")
                self.assertEqual(lookup(c,sha,"s04","USD","cash",stamp)["status"],"OBSERVATION_UNAVAILABLE")
            with connect(path) as c:
                c.execute("INSERT INTO document_sections VALUES(?,?,?,?)",("damaged",doc,"unbound",canonical({})))
                self.assertEqual(lookup(c,*args)["status"],"OBSERVATION_UNAVAILABLE")

    def test_exact_same_snapshot_fx_kind_gap_comparison(self):
        from core.fx_quote_time import archive_quotes, compare_quote_kinds
        raw=('<p>更新時間：2026/12/16 00:43</p><table>'
             '<tr><td>美元(USD)</td><td>即期</td><td>31.25</td><td>31.75</td></tr>'
             '<tr><td>美元(USD)</td><td>現金</td><td>30.25</td><td>32.00</td></tr></table>').encode()
        sha=digest(raw)
        url="https://www.firstbank.com.tw/sites/fcb/ForexInquiry"
        meta={"id":"s04","source_time":"2026/12/16 00:43","layout":"separate","sha256":sha,"url":url}
        when="2026-12-16T00:43:00+08:00"
        with connect(":memory:") as c:
            source(c,"bank:s04",url,"bank")
            document_id,rows=archive_quotes(c,"bank:s04",meta,raw)
            self.assertEqual(len(rows),2)
            found=compare_quote_kinds(c,sha,"s04","USD",when)
            self.assertEqual((found["status"],found["cash_gap"],found["spot_gap"],found["cash_minus_spot_gap"]),
                             ("VERIFIED_HISTORICAL_COMPARISON","7/4","1/2","5/4"))
            self.assertEqual(found["provenance"]["document_id"],document_id)
            self.assertEqual(set(found["provenance"]["quote_sections"]),{"cash","spot"})
            for bad_args in [(sha,"s04","USD",when.replace("43","44")),("1"*64,"s04","USD",when),(sha,"s04","EUR",when)]:
                self.assertEqual(compare_quote_kinds(c,*bad_args),{"status":"OBSERVATION_UNAVAILABLE"})
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator='USD:cash'",(document_id,))
            self.assertEqual(compare_quote_kinds(c,sha,"s04","USD",when),{"status":"OBSERVATION_UNAVAILABLE"})

    def test_unknown_quote_cell_never_shifts_spot_or_cash_columns(self):
        from bs4 import BeautifulSoup
        from lab import quotes
        for sid,layout,kind in (("s01","cash_first","spot"),("s03","spot_first","cash")):
            cells=["美元 (USD)","31","暫停報價","33","34","查詢","31","35","33","34"]
            def parse(values):
                table="<table><tr>"+"".join("<td>"+v+"</td>" for v in values)+"</tr></table>"
                return quotes({"id":sid,"layout":layout,"source_time":"2026/12/16 00:43"},
                              BeautifulSoup(table,"html.parser"))
            for unavailable in ("暫停報價","--",""):
                with self.subTest(sid=sid,value=unavailable):
                    cells[2]=unavailable
                    out=parse(cells)
                    self.assertEqual([(r["kind"],r["bid"],r["ask"]) for r in out],[(kind,"33","34")])

    def test_firstbank_effective_timestamp_belongs_to_the_cash_and_spot_tab(self):
        from bs4 import BeautifulSoup
        from core.fx_quote_time import source_quote_time,archive_quotes,lookup
        from lab import SOURCES
        url=SOURCES["s04"][1]
        raw=('''<div id="forex_rate_content"><small>資料生效日期 ： 2026/12/18 14:23:41</small>
            <table><caption>各幣別牌告匯率表格</caption><tr><td>美金(USD)</td><td>即期</td><td>33.099</td><td>33.199</td></tr></table></div>
            <div id="forward_forex_content"><small>資料生效日期 ： 2026/12/18 14:26:58</small>
            <table><caption>遠期外匯匯率表格</caption><tr><td>美金(USD)</td><td>即期</td><td>1</td><td>2</td></tr></table></div>''').encode()
        soup=BeautifulSoup(raw,"html.parser")
        self.assertEqual(source_quote_time("s04",soup),"2026/12/18 14:23:41")
        self.assertIsNone(source_quote_time("s04",BeautifulSoup(raw.replace(b'14:23:41',b'broken'),"html.parser")))
        duplicate=raw+raw.split(b'<div id="forward_forex_content">')[0]
        self.assertIsNone(source_quote_time("s04",BeautifulSoup(duplicate,"html.parser")))
        forward=raw[raw.index(b'<div id="forward_forex_content">'):]
        self.assertIsNone(source_quote_time("s04",BeautifulSoup(forward,"html.parser")))
        meta={"id":"s04","url":url,"layout":"separate","source_time":"2026/12/18 14:23:41","sha256":digest(raw)}
        with connect(":memory:") as c:
            source(c,"bank:s04",url,"bank")
            _,rows=archive_quotes(c,"bank:s04",meta,raw)
            self.assertEqual(len(rows),1)
            self.assertEqual(lookup(c,digest(raw),"s04","USD","spot","2026-12-18T14:23:41+08:00")["quoted_gap"],"1/10")
            self.assertEqual(lookup(c,digest(raw),"s04","USD","spot","2026-12-18T14:26:58+08:00")["status"],"OBSERVATION_UNAVAILABLE")

    def test_cross_bank_public_quote_pair_uses_exact_kind_time_and_both_directions(self):
        from core.fx_quote_time import archive_quotes,compare_banks
        from lab import SOURCES
        specs=[("s03","2026/12/18 14:24:00","spot_first",
                '<p>更新時間：2026/12/18 14:24:00</p><table><tr><td>美金(USD)</td><td>33.099</td><td>33.199</td><td>32.719</td><td>33.429</td></tr></table>'),
               ("s04","2026/12/18 14:23:41","separate",
                '<p>更新時間：2026/12/18 14:23:41</p><table><tr><td>美金(USD)</td><td>現金</td><td>32.892</td><td>33.407</td></tr></table>')]
        with connect(":memory:") as c:
            items=[]
            for bank,stamp,layout,body in specs:
                raw=body.encode()
                url=SOURCES[bank][1]
                source(c,"bank:"+bank,url,"bank")
                meta={"id":bank,"url":url,"layout":layout,"sha256":digest(raw),"source_time":stamp}
                archive_quotes(c,"bank:"+bank,meta,raw)
                items.append((digest(raw),bank,quote_instant(stamp).isoformat()))
            a,b=items
            result=compare_banks(c,a,b,"USD","cash")
            self.assertEqual(result["status"],"VERIFIED_HISTORICAL_COMPARISON")
            self.assertEqual(result["quote_gap_seconds"],19)
            self.assertEqual([x["quoted_difference_per_unit"] for x in result["directions"]],["-537/1000","-86/125"])
            for args in [(a,a,"USD","cash"),(a,b,"USD","spot"),(a,b,"JPY","cash"),
                         (a,(b[0],b[1],b[2].replace("14:23","15:23")),"USD","cash")]:
                self.assertEqual(compare_banks(c,*args)["status"],"OBSERVATION_UNAVAILABLE")
            c.execute("UPDATE document_sections SET text='{}' WHERE locator='USD:spot'")
            self.assertEqual(compare_banks(c,a,b,"USD","cash")["status"],"OBSERVATION_UNAVAILABLE")
