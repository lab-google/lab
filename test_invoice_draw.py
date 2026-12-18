import tempfile,unittest
from pathlib import Path
from core.db import connect,source,digest
from core.invoice_draw import KEY,URL,parse,store,evaluate
from core.usability import record
from core.rehydrate import reload_solver_models

def fixture(conflict=False):
    items=[("特別獎","12345678","8","1,000萬"),("特獎","23456789","8","200萬"),
           ("頭獎","00000 001 12345 678 98765 432","8","20萬"),("二獎","","7","4萬"),
           ("三獎","","6","1萬"),("四獎","","5","4千"),("五獎","","4","1千"),("六獎","","3","2百")]
    def official_row(k,n,d,a):
        rule=(f"8位數號碼與{k}號碼相同者" if k in ("特別獎","特獎","頭獎") else
              f"末{d}位數號碼與頭獎中獎號碼末{d}位相同者各得")
        return f"<tr><td>{k}</td><td>{n} 同期統一發票收執聯{rule}獎金{a}元</td></tr>"
    table="<table>"+''.join(official_row(*item) for item in items)+"<tr><td colspan='2'>領獎期間自115年12月06日起至116年03月05日止</td></tr></table>"
    return ("<html><a class='etw-on' href='index.html'>115年09-10月中獎號碼單</a><a>115年07-08月中獎號碼單</a>"+table+(table.replace("2百元","3百元") if conflict else table)+"</html>").encode()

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
                out=evaluate(c,"run",{KEY:r},record,"2026-12-06")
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

    def test_incomplete_duplicate_is_not_silently_discarded(self):
        import re
        left, right = fixture().split(b"</table>", 1)
        damaged = re.sub(r"<tr><td>六獎</td>.*?</tr>".encode(), b"", right, count=1)
        damaged = damaged.replace(b"12345678", b"12345679")
        raw = left + b"</table>" + damaged
        with tempfile.TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            source(c,KEY,URL,KEY)
            with self.assertRaisesRegex(ValueError,"incomplete invoice draw"):
                store(c,raw,digest(raw))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM documents").fetchone()[0],0)

    def test_conflicting_redemption_windows_in_one_table_are_rejected(self):
        raw = fixture()
        notice = "<tr><td>領獎期間自115年12月06日起至116年03月06日止</td></tr>".encode()
        raw = raw.replace(b"</table>", notice+b"</table>", 1)
        with self.assertRaisesRegex(ValueError,"conflicting invoice redemption dates"):
            parse(raw)

    def test_contradictory_published_digits_references_and_prize_amounts_never_reach_sqlite(self):
        cases=[("頭獎中獎號碼末7位","頭獎中獎號碼末6位"),("頭獎中獎號碼末7位","特獎中獎號碼末7位"),
               ("與特別獎號碼相同者","與特獎號碼相同者"),("獎金4萬元","獎金4萬元或獎金8萬元"),
               ("獎金1,000萬元","獎金10,00萬元")]
        for original,replacement in cases:
            with self.subTest(invalid=replacement),connect(":memory:") as c:
                source(c,KEY,URL,KEY)
                raw=fixture().replace(original.encode(),replacement.encode())
                with self.assertRaisesRegex(ValueError,"invoice tier rule"):store(c,raw,digest(raw))
                self.assertEqual(c.execute("SELECT COUNT(*) FROM documents").fetchone()[0],0)
                self.assertEqual(c.execute("SELECT COUNT(*) FROM solver_results").fetchone()[0],0)

    def test_unrelated_table_does_not_block_complete_draw(self):
        raw = fixture().replace(b"</html>", b"<table><tr><td>Intro</td></tr></table></html>")
        self.assertEqual(parse(raw)["period"],"2026-09/10")

    def test_read_only_ordinary_number_check_matches_highest_tier_and_preserves_zeroes(self):
        from core.invoice_draw import check_number
        raw=fixture()
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"test.sqlite"
            with connect(db) as c:
                source(c,KEY,URL,KEY)
                store(c,raw,digest(raw))
            from core.query import readonly
            with readonly(db) as c:
                before=c.total_changes
                first=check_number(c,"2026-09/10","00000001",as_of="2026-12-06")
                self.assertEqual((first["tier"],first["face_value_twd"]),("頭獎",200000))
                self.assertNotIn("00000001",str(first))
                self.assertEqual(first["provenance"]["raw_sha256"],digest(raw))
                top=check_number(c,"2026-09/10","12345678",as_of="2026-12-05")
                self.assertEqual(top["tier"],"特別獎")
                self.assertFalse(top["published_window"]["within"])
                suffix=check_number(c,"2026-09/10","10000001")
                self.assertEqual(suffix["tier"],"二獎")
                self.assertNotEqual(suffix["provenance"]["tier_locator"],suffix["provenance"]["number_locator"])
                self.assertEqual(check_number(c,"2026-09/10","00000000")["status"],"NO_MATCH")
                self.assertEqual(check_number(c,"2026-07/08","00000001")["status"],"DRAW_UNAVAILABLE")
                with self.assertRaises(ValueError):check_number(c,"2026-09/10","0000001")
                self.assertEqual(c.total_changes,before)
            with connect(db) as c:source(c,KEY,URL,KEY,status="FAILED")
            with readonly(db) as c:
                self.assertEqual(check_number(c,"2026-09/10","00000001")["status"],"DRAW_UNAVAILABLE")

    def test_run_binds_original_document_instead_of_latest_and_rejects_false_hash(self):
        raw=fixture()
        changed=raw.replace(b"12345678",b"12345679")
        with tempfile.TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            source(c,KEY,URL,KEY)
            with self.assertRaisesRegex(ValueError,"archive digest mismatch"):
                store(c,changed,digest(raw))
            original=store(c,raw,digest(raw))
            newer=store(c,changed,digest(changed))
            for bad in ({"raw_sha256": newer["raw_sha256"]},{"document_id":newer["document_id"]}):
                result=evaluate(c,"bad",{KEY:{**original,**bad}},record)
                self.assertEqual(result["status"],"SOURCE_UNAVAILABLE")
            ids=c.execute("SELECT id FROM document_sections WHERE document_id=?",(original["document_id"],)).fetchall()
            assert ids
            out=evaluate(c,"old",{KEY:original},record,"2026-12-06")
            self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
            self.assertTrue(all(x["matched"] for x in out["checks"]))

    def test_number_and_solver_reject_modified_or_unbound_archived_sections(self):
        import json
        from core.db import canonical
        from core.invoice_draw import check_number
        raw=fixture()
        with tempfile.TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            source(c,KEY,URL,KEY)
            receipt=store(c,raw,digest(raw))
            doc=receipt["document_id"]
            rows=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
            for sec,loc,body in rows:
                obj=json.loads(body)
                if loc.endswith(":redemption"):
                    obj["claim_end"]="2027-12-31"
                else:
                    obj["amount_twd"]+=100
                with self.subTest(locator=loc):
                    c.execute("UPDATE document_sections SET text=? WHERE id=?",(canonical(obj),sec))
                    self.assertEqual(check_number(c,"2026-09/10","00000001")["status"],"DRAW_UNAVAILABLE")
                    self.assertEqual(evaluate(c,"changed",{KEY:receipt},record)["status"],"SOURCE_INCOMPLETE")
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM solver_results").fetchone()[0],0)
                    c.execute("UPDATE document_sections SET text=? WHERE id=?",(body,sec))
            self.assertEqual(check_number(c,"2026-09/10","00000001")["face_value_twd"],200000)
            c.execute("UPDATE documents SET sha256=? WHERE id=?",(digest(digest(raw)),doc))
            self.assertEqual(check_number(c,"2026-09/10","00000001")["status"],"DRAW_UNAVAILABLE")
            self.assertEqual(evaluate(c,"legacy",{KEY:receipt},record)["status"],"SOURCE_INCOMPLETE")
            refreshed=store(c,raw,digest(raw))
            self.assertNotEqual(refreshed["document_id"],doc)
            self.assertEqual(check_number(c,"2026-09/10","00000001")["status"],"MATCH")

    def test_overlapping_redemption_periods_use_only_the_matching_source(self):
        from core.invoice_draw import PRIOR_KEY,PRIOR_URL,check_number
        from core.pipeline import URLS,index
        current=fixture()
        prior=current.replace(b"index.html",b"lastNumber.html").replace(
            "115年09-10月".encode(),"115年07-08月".encode()).replace(
            "115年12月06日".encode(),"115年10月06日".encode()).replace(
            "116年03月05日".encode(),"116年01月05日".encode()).replace(b"12345678",b"01023456")
        self.assertEqual(URLS[PRIOR_KEY],PRIOR_URL)
        with tempfile.TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            source(c,KEY,URL,KEY)
            source(c,PRIOR_KEY,PRIOR_URL,PRIOR_KEY)
            a=index(c,KEY,current,digest(current))
            b=index(c,PRIOR_KEY,prior,digest(prior))
            self.assertEqual((a["period"],b["period"]),("2026-09/10","2026-07/08"))
            with self.assertRaisesRegex(ValueError,"navigation"):
                index(c,PRIOR_KEY,current,digest(current))
            for period,number,url,ends in ((a["period"],"12345678",URL,"2027-03-05"),
                                            (b["period"],"01023456",PRIOR_URL,"2027-01-05")):
                out=check_number(c,period,number,as_of="2026-12-17")
                self.assertEqual((out["status"],out["tier"]),("MATCH","特別獎"))
                self.assertEqual((out["provenance"]["url"],out["published_window"]["claim_end"]),(url,ends))
                self.assertTrue(out["published_window"]["within"])
                self.assertNotIn(number,str(out))
            self.assertEqual(check_number(c,a["period"],"01023456")["status"],"NO_MATCH")
            out=evaluate(c,"two",{KEY:a,PRIOR_KEY:b},record,key=PRIOR_KEY)
            self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(reload_solver_models(c,"two")["reloaded"],6)
            source(c,PRIOR_KEY,PRIOR_URL,PRIOR_KEY,status="FAILED")
            self.assertEqual(check_number(c,b["period"],"01023456")["status"],"DRAW_UNAVAILABLE")
            self.assertEqual(check_number(c,a["period"],"12345678")["status"],"MATCH")

    def test_archived_window_uses_only_requested_period_and_intact_archive(self):
        from core.invoice_draw import archived_window
        raw=fixture(); h=digest(raw)
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            r=store(c,raw,h)
            source(c,KEY,URL,KEY,status="FAILED")  # Explicit historical lookup, not live freshness.
            start=c.total_changes
            for day,status,remaining in (("2026-12-05","BEFORE_WINDOW",90),("2026-12-06","WITHIN_WINDOW",89),
                  ("2027-03-05","WITHIN_WINDOW",0),("2027-03-06","AFTER_WINDOW",-1)):
                result=archived_window(c,h,"2026-09/10",day)
                self.assertEqual((result["status"],result["signed_calendar_days_to_end"]),(status,remaining))
                self.assertEqual(result["provenance"]["raw_sha256"],h)
            self.assertEqual(archived_window(c,h,"2026-07/08","2026-12-17")["status"],"DRAW_UNAVAILABLE")
            self.assertEqual(c.total_changes,start)
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator LIKE '%:redemption'",(r["document_id"],))
            self.assertEqual(archived_window(c,h,"2026-09/10","2026-12-17")["status"],"DRAW_UNAVAILABLE")

    def test_exact_archived_number_never_substitutes_active_draw(self):
        from core.invoice_draw import check_number
        old=fixture()
        new=old.replace(b"00000 001",b"00000 002")
        period="2026-09/10"
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            a=store(c,old,digest(old))
            store(c,new,digest(new))
            self.assertEqual(check_number(c,period,"00000001")["status"],"NO_MATCH")
            out=check_number(c,period,"00000001",snapshot=digest(old))
            self.assertEqual((out["tier"],out["provenance"]["document_id"]),("頭獎",a["document_id"]))
            self.assertNotIn("00000001",str(out))
            self.assertEqual(check_number(c,period,"00000001",snapshot="f"*64)["status"],"DRAW_UNAVAILABLE")
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator LIKE '%:redemption'",(a["document_id"],))
            self.assertEqual(check_number(c,period,"00000001",snapshot=digest(old))["status"],"DRAW_UNAVAILABLE")

    def test_bad_draw_provenance_never_passes_or_throws_on_archive_metadata(self):
        from core.db import canonical
        from core.invoice_draw import check_number,archived_window
        raw=fixture(); h=digest(raw)
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            r=store(c,raw,h); doc=r["document_id"]; p=r["period"]
            for bad in ("{", "[]", canonical({"source_url":"https://example.org/index.html","period":p})):
                with self.subTest(bad=bad):
                    c.execute("UPDATE documents SET metadata=? WHERE id=?",(bad,doc))
                    self.assertEqual(check_number(c,p,"00000001")["status"],"DRAW_UNAVAILABLE")
                    self.assertEqual(check_number(c,p,"00000001",snapshot=h)["status"],"DRAW_UNAVAILABLE")
                    self.assertEqual(archived_window(c,h,p,"2026-12-06")["status"],"DRAW_UNAVAILABLE")
                    self.assertEqual(evaluate(c,"bad",{KEY:r},record)["status"],"SOURCE_INCOMPLETE")
            self.assertEqual(c.execute("SELECT count(*) FROM solver_results").fetchone()[0],0)

    def test_exact_draw_cutoff_uses_capture_instant_not_calendar_and_replays(self):
        import gzip
        from unittest.mock import patch
        from core.invoice_draw import archived_window,check_number
        from core.query import readonly
        raw=fixture();h=digest(raw);period="2026-09/10"
        seen="2026-12-05T16:00:00+00:00"
        just_before="2026-12-05T23:59:59.999999+08:00"
        boundary="2026-12-06T00:00:00+08:00"
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); db=p/"test.sqlite"
            (p/(h+".gz")).write_bytes(gzip.compress(raw))
            with connect(db) as c,patch("core.db.now",return_value=seen):
                source(c,KEY,URL,KEY); r=store(c,raw,h)
                denied=evaluate(c,"early",{KEY:r},record,"2026-12-06",known_at=just_before,raw_dir=p)
                self.assertEqual(denied,{"status":"DRAW_NOT_OBSERVED_BY_CUTOFF","checks":[]})
                out=evaluate(c,"boundary",{KEY:r},record,"2026-12-05",known_at=boundary,raw_dir=p)
                self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
                self.assertFalse(out["within_published_dates"])
                self.assertEqual({x["name"]:x["status"] for x in out["checks"][-2:]},
                                 {"archive_observed_by_cutoff":"SAT","archive_after_cutoff":"UNSAT"})
            before=db.read_bytes()
            with readonly(db) as c:
                self.assertEqual(reload_solver_models(c,"boundary")["reloaded"],8)
                unavailable={"status":"DRAW_NOT_OBSERVED_BY_CUTOFF","period":period}
                self.assertEqual(archived_window(c,h,period,"2026-12-06",known_at=just_before,raw_dir=p),unavailable)
                self.assertEqual(check_number(c,period,"00000001",snapshot=h,known_at=just_before,raw_dir=p),unavailable)
                admitted=archived_window(c,h,period,"2026-12-05",known_at=boundary,raw_dir=p)
                self.assertEqual(admitted["status"],"BEFORE_WINDOW")
                self.assertEqual(admitted["evidence_time"]["known_at"],seen)
                self.assertTrue(admitted["evidence_time"]["raw_verified"])
                match=check_number(c,period,"00000001",as_of="2026-12-06",snapshot=h,known_at=boundary,raw_dir=p)
                self.assertEqual((match["status"],match["tier"]),("MATCH","頭獎"))
                self.assertNotIn("00000001",str(match))
                ex_post=archived_window(c,h,period,"2026-11-10")
                self.assertEqual(ex_post["status"],"BEFORE_WINDOW")
                self.assertIsNone(ex_post["evidence_time"]["known_at"])
                self.assertFalse(ex_post["evidence_time"]["raw_verified"])
                self.assertEqual(c.total_changes,0)
            self.assertEqual(db.read_bytes(),before)

    def test_temporal_query_refuses_missing_or_substituted_bytes_and_naive_cutoff(self):
        import gzip
        from unittest.mock import patch
        from core.invoice_draw import archived_window,check_number
        raw=fixture();h=digest(raw);period="2026-09/10"; at="2026-12-06T00:00:00Z"
        with tempfile.TemporaryDirectory() as tmp,connect(":memory:") as c,patch("core.db.now",return_value=at):
            source(c,KEY,URL,KEY);r=store(c,raw,h)
            p=Path(tmp);target=p/(h+".gz")
            def lookup():return archived_window(c,h,period,"2026-12-06",known_at=at,raw_dir=p)
            self.assertEqual(lookup()["status"],"RAW_ARCHIVE_UNAVAILABLE")
            target.write_bytes(gzip.compress(raw.replace(b"00000 001",b"00000 002")))
            self.assertEqual(lookup()["status"],"RAW_ARCHIVE_UNAVAILABLE")
            self.assertEqual(evaluate(c,"bad",{KEY:r},record,known_at=at,raw_dir=p)["checks"],[])
            target.write_bytes(gzip.compress(raw))
            self.assertEqual(lookup()["status"],"WITHIN_WINDOW")
            with self.assertRaisesRegex(ValueError,"with UTC offset"):
                archived_window(c,h,period,"2026-12-06",known_at=at[:-1],raw_dir=p)
            with self.assertRaisesRegex(ValueError,"raw-dir"):
                archived_window(c,h,period,"2026-12-06",known_at=at)
            with self.assertRaisesRegex(ValueError,"snapshot"):
                check_number(c,period,"00000001",known_at=at,raw_dir=p)
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",(at[:-1],r["document_id"]))
            self.assertEqual(lookup()["status"],"DRAW_UNAVAILABLE")

    def test_later_identical_refetch_cannot_override_earlier_archived_observation(self):
        import gzip
        from unittest.mock import patch
        from core.invoice_draw import archived_window
        raw=fixture();h=digest(raw);period="2026-09/10"
        later=raw.replace(b"00000 001",b"00000 002")
        with tempfile.TemporaryDirectory() as tmp,connect(":memory:") as c:
            p=Path(tmp);(p/(h+".gz")).write_bytes(gzip.compress(raw))
            with patch("core.db.now",return_value="2026-12-05T10:00:00+00:00"):
                source(c,KEY,URL,KEY);original=store(c,raw,h)
            with patch("core.db.now",return_value="2026-12-07T10:00:00+00:00"):
                store(c,later,digest(later))
            with patch("core.db.now",return_value="2026-12-09T10:00:00+00:00"):
                refreshed=store(c,raw,h)
            self.assertNotEqual(original["document_id"],refreshed["document_id"])
            before_refetch="2026-12-08T18:00:00+08:00"
            k={"known_at":before_refetch,"raw_dir":p}
            out=archived_window(c,h,period,"2026-12-08",**k)
            self.assertEqual(out["provenance"]["document_id"],original["document_id"])
            c.execute("DELETE FROM document_sections WHERE document_id=?",(original["document_id"],))
            self.assertEqual(archived_window(c,h,period,"2026-12-08",**k)["status"],"DRAW_UNAVAILABLE")
