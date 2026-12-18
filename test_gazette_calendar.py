from pathlib import Path
import json
import tempfile
import unittest
from xml.etree import ElementTree as E

from core import gazette_calendar as g
from core.db import canonical, connect, digest, source
from core.pipeline import index
from core.rehydrate import reload_solver_models
from core.usability import record


def xml(*records):
    root = E.Element("Gazette")
    for id, published, deadline, days in records:
        node = E.SubElement(root, "Record")
        for k, v in zip(("MetaId", "Date_Published", "Comment_Deadline", "Comment_Days", "Title"),
                        (id, published, deadline, days, "測試")):
            E.SubElement(node, k).text = v
    return E.tostring(root, encoding="utf-8")


def with_body(raw,html):
    root=E.fromstring(raw)
    E.SubElement(root[0],"HTMLContent").text=html
    return E.tostring(root,encoding="utf-8")


class GazetteCalendarTest(unittest.TestCase):
    def test_explicit_original_duration_binds_to_published_not_created_day(self):
        import gzip
        from core.query import readonly
        a,d="中華民國115年12月18日","中華民國116年2月16日"
        base=E.fromstring(xml(("101",a,d,"60")))
        E.SubElement(base[0],"Date_Created").text="中華民國115年12月17日"
        clause="<p>其他資料</p><p>請於本公告刊登公報之次日起六十日內陳述意見或洽詢：</p>"
        raw=with_body(E.tostring(base,encoding="utf-8"),clause);h=digest(raw)
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp);db=path/"test.sqlite"
            (path/(h+".gz")).write_bytes(gzip.compress(raw))
            with connect(db) as c:
                source(c,g.KEY,g.URL,g.KEY);r=index(c,g.KEY,raw,h)
                out=g.evaluate(c,"body",{g.KEY:r},record,as_of="2026-12-18")
                self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
                self.assertEqual(out["notices"][0]["original_first_calendar_day"],"2026-12-19")
                self.assertEqual(out["notices"][0]["original_comment_days"],60)
            original_db=db.read_bytes()
            with readonly(db) as c:
                o=g.lookup(c,h,"101","2026-12-18",raw_dir=path)
                self.assertEqual(o["status"],"VERIFIED_ARCHIVED_DEADLINE")
                self.assertEqual(o["validation_basis"],"index_and_original_clause")
                self.assertEqual(o["original_clause"]["locator"],"Record[1]:101/HTMLContent/p[2]")
                self.assertTrue(o["raw_verified"])
                self.assertEqual(g.lookup(c,h,"101","2026-12-17"),{"status":"NOT_PUBLISHED_AT_CUTOFF"})
                self.assertEqual(reload_solver_models(c,"body")["reloaded"],4)
                self.assertEqual(c.total_changes,0)
            self.assertEqual(db.read_bytes(),original_db)
            (path/(h+".gz")).write_bytes(gzip.compress(raw.replace("六十".encode(),"七十".encode())))
            with readonly(db) as c:
                self.assertEqual(g.lookup(c,h,"101","2026-12-18",raw_dir=path),{"status":"RAW_ARCHIVE_UNAVAILABLE"})

    def test_source_metadata_can_agree_and_still_conflict_with_original_text(self):
        a,d="中華民國115年12月18日","中華民國116年1月1日"
        base=xml(("1",a,d,"14"))
        good="<p>請於本公告刊登公報隔日起14日內陳述意見或洽詢：</p>"
        unknown=good.replace("隔日","當日")
        for body,why in ((good.replace("14","60"),"original_clause_conflicts_with_index"),
                         (unknown,"original_clause_unverified"),
                         (good.replace("14日","14工作日"),"original_clause_unverified"),
                         (good+good,"original_clause_unverified")):
            with self.subTest(why=why,body=body),connect(":memory:") as c:
                source(c,g.KEY,g.URL,g.KEY); raw=with_body(base,body); h=digest(raw); src=index(c,g.KEY,raw,h)
                item=g.lookup(c,h,"1","2026-12-18")
                self.assertEqual((item["status"],item["reason"]),("UNVERIFIED_DEADLINE",why))
                self.assertNotIn("listed_deadline",item)
                run=g.evaluate(c,"bad-body",{g.KEY:src},record,as_of="2026-12-18")
                self.assertEqual(run["excluded"],{why:1})
                self.assertEqual(run["checks"],[])
                window=g.deadline_window(c,h,"2026-12-18","2027-01-01")
                self.assertEqual((window["status"],window["notices"],window["unresolved_original_clauses"]),
                                 ("PARTIAL_ARCHIVED_DEADLINE_WINDOW",[],1))
        with connect(":memory:") as c:
            source(c,g.KEY,g.URL,g.KEY)
            h=digest(base);index(c,g.KEY,base,h)
            self.assertEqual(g.lookup(c,h,"1","2026-12-18")["validation_basis"],"legacy_index_fields_only")

    def test_future_conflict_no_deadline_and_exact_snapshot(self):
        a, d = "中華民國115年12月15日", "中華民國115年12月29日"
        raw = xml(("1", a, d, "14"), ("2", a, "", ""), ("3", a, d, "21"),
                  ("4", "中華民國115年12月30日", "", ""), ("5", a, "", ""), ("5", a, "", ""))
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp)/"test.sqlite"
            with connect(db) as c:
                source(c, g.KEY, g.URL, g.KEY)
                r = index(c, g.KEY, raw, digest(raw))
                # Later snapshots cannot substitute for the exact raw digest.
                raw2 = xml(("7", a, "", ""))
                index(c, g.KEY, raw2, digest(raw2))
                data = g.evaluate(c, "fixture", {g.KEY:r}, record, as_of="2026-12-29")
                self.assertEqual(data["counts"], {"deadline_day":1, "no_deadline_listed":1})
                self.assertEqual(data["excluded"], {"invalid_or_inconsistent_deadline":1,
                    "future_publication":1, "missing_or_nonunique_identity":2})
                self.assertEqual(data["notices"][0]["meta_id"], "1")
                self.assertEqual(data["publication_coverage"]["archived_rows"], 3)
                self.assertEqual(data["publication_coverage"]["status"], "DIAGNOSTIC_Z3")
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in
                                    data["publication_coverage"]["checks"]))
                self.assertEqual(data["notices"][0]["signed_calendar_days_until_deadline"], 0)
                for day, diff in (("2026-12-16", 13), ("2026-12-30", -1)):
                    near = g.evaluate(c, "deadline-distance", {g.KEY:r}, record, as_of=day)
                    self.assertEqual(near["notices"][0]["signed_calendar_days_until_deadline"], diff)
                    self.assertEqual(near["notices"][0]["calendar_days_from_publication_to_deadline"], 14)
                    self.assertEqual(near["notices"][0]["calendar_days_since_publication"], 14-diff)
                    self.assertTrue(all(x["matched"] for x in near["checks"]))
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in data["checks"]))
                self.assertEqual(g.evaluate(c, "wrong", {g.KEY:{**r,"raw_sha256":"missing"}}, record)["status"],"SOURCE_UNAVAILABLE")
                bad=b"<!DOCTYPE Gazette><Gazette/>"
                with self.assertRaisesRegex(ValueError, "invalid gazette XML"):
                    index(c, g.KEY, bad, digest(bad))
                with self.assertRaisesRegex(ValueError, "raw identity mismatch"):
                    index(c, g.KEY, raw, "0"*64)
            with connect(db) as c:
                result = reload_solver_models(c, "fixture")
                self.assertEqual((result["status"], result["reloaded"]), ("PASS", 4))

    def test_missing_snapshot_section_blocks_calendar(self):
        a, d = "中華民國115年12月15日", "中華民國115年12月29日"
        raw = xml(("1", a, d, "14"), ("2", a, d, "14"))
        with tempfile.TemporaryDirectory() as tmp:
            with connect(Path(tmp)/"test.sqlite") as c:
                source(c, g.KEY, g.URL, g.KEY)
                r = index(c, g.KEY, raw, digest(raw))
                c.execute("DELETE FROM document_sections WHERE document_id=? AND locator=?",
                          (r["document_id"], "Record[2]:2"))
                data = g.evaluate(c, "partial", {g.KEY:r}, record, as_of="2026-12-29")
                self.assertEqual(data, {"status":"SOURCE_INCOMPLETE", "checks":[]})

    def test_forged_calendar_fields_block_before_z3(self):
        raw = xml(("1", "中華民國115年12月15日", "中華民國115年12月29日", "14"))
        with tempfile.TemporaryDirectory() as tmp:
            with connect(Path(tmp)/"test.sqlite") as c:
                source(c, g.KEY, g.URL, g.KEY)
                r = index(c, g.KEY, raw, digest(raw))
                sec, text = c.execute("SELECT id,text FROM document_sections WHERE document_id=?",
                                      (r["document_id"],)).fetchone()
                row = json.loads(text)
                row.update(Comment_Deadline="中華民國115年12月30日", Comment_Days="15")
                c.execute("UPDATE document_sections SET text=? WHERE id=?", (canonical(row), sec))
                data = g.evaluate(c, "forged", {g.KEY:r}, record, as_of="2026-12-29")
                self.assertEqual(data, {"status":"SOURCE_INCOMPLETE", "checks":[]})

    def test_duplicate_deadline_fields_rejected_before_index(self):
        raw = xml(("1", "中華民國115年12月15日", "中華民國115年12月29日", "14"))
        raw = raw.replace(b"</Record>", b"<Comment_Deadline>different</Comment_Deadline></Record>")
        with tempfile.TemporaryDirectory() as tmp:
            with connect(Path(tmp)/"test.sqlite") as c:
                source(c, g.KEY, g.URL, g.KEY)
                with self.assertRaisesRegex(ValueError, "unknown gazette schema"):
                    index(c, g.KEY, raw, digest(raw))

    def test_nested_or_qualified_evidence_fields_rejected_before_index(self):
        a, d = "中華民國115年12月15日", "中華民國115年12月29日"
        base = xml(("1", a, d, "14"))
        variants = (
            base.replace(b"</Comment_Deadline>", b"<Correction>30</Correction></Comment_Deadline>"),
            base.replace(d.encode(), b"<Value>" + d.encode() + b"</Value>"),
            base.replace(b"<Comment_Days>", b'<Comment_Days status="withdrawn">'),
            base.replace(b"</Record>", b'<v:Comment_Deadline xmlns:v="urn:correction">30</v:Comment_Deadline></Record>'),
        )
        for number, raw in enumerate(variants):
            with self.subTest(number=number), tempfile.TemporaryDirectory() as tmp:
                with connect(Path(tmp)/"test.sqlite") as c:
                    source(c, g.KEY, g.URL, g.KEY)
                    with self.assertRaisesRegex(ValueError, "unknown gazette schema"):
                        index(c, g.KEY, raw, digest(raw))
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)

    def test_publication_proof_does_not_require_deadline_or_include_future_row(self):
        a, b = "中華民國115年12月15日", "中華民國115年12月16日"
        raw = xml(("9", a, "", ""), ("10", b, "", ""))
        with tempfile.TemporaryDirectory() as tmp:
            with connect(Path(tmp)/"test.sqlite") as c:
                source(c, g.KEY, g.URL, g.KEY)
                src = index(c, g.KEY, raw, digest(raw))
                data = g.evaluate(c, "publication-only", {g.KEY:src}, record, as_of="2026-12-15")
                self.assertEqual(data["status"], "INVENTORY_ONLY")
                self.assertEqual(data["publication_coverage"]["status"], "DIAGNOSTIC_Z3")
                self.assertEqual(data["publication_coverage"]["archived_rows"], 1)
                self.assertEqual(data["counts"], {"no_deadline_listed": 1})
                self.assertEqual(data["excluded"], {"future_publication": 1})
                self.assertEqual(data["notices"], [])

    def test_read_only_lookup_rejects_duplicates_and_never_guesses_missing_deadline(self):
        from core.query import readonly
        a,d="中華民國115年12月15日","中華民國115年12月29日"
        raw=xml(("1",a,d,"14"),("2",a,"",""),("3",a,"","14"),("4",a,d,"15"),
                ("5",a,d,"14"),("5",a,d,"14"))
        h=digest(raw)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"test.sqlite"
            with connect(path) as c:
                source(c,g.KEY,g.URL,g.KEY)
                receipt=index(c,g.KEY,raw,h)
                newer=xml(("1",a,"",""))
                index(c,g.KEY,newer,digest(newer))
                out=g.evaluate(c,"durations",{g.KEY:receipt},record,as_of="2026-12-29")
                self.assertEqual(out["excluded"]["invalid_or_inconsistent_deadline"],2)
            with readonly(path) as c:
                find=lambda id,day="2026-12-29":g.lookup(c,h,id,day)
                self.assertEqual(find("1","2026-12-14"),{"status":"NOT_PUBLISHED_AT_CUTOFF"})
                for day,rel,signed in (("2026-12-16","before_deadline_day",13),
                        ("2026-12-29","deadline_day",0),("2026-12-30","after_deadline_day",-1)):
                    row=find("1",day)
                    self.assertEqual(row["status"],"VERIFIED_ARCHIVED_DEADLINE")
                    self.assertEqual((row["as_of_relation"],row["signed_calendar_days_until_deadline"]),(rel,signed))
                    self.assertEqual(row["provenance"]["locator"],"Record[1]:1")
                self.assertEqual(find("2")["status"],"NO_DEADLINE_LISTED")
                for key in ("3","4"):
                    self.assertEqual(find(key)["status"],"UNVERIFIED_DEADLINE")
                self.assertEqual(find("5"),{"status":"AMBIGUOUS_NOTICE"})
                self.assertEqual(find("8"),{"status":"NO_NOTICE"})
            with connect(path) as c:
                c.execute("UPDATE document_sections SET locator='Record[99]:2' WHERE document_id=? AND locator='Record[2]:2'",
                          (receipt["document_id"],))
            with readonly(path) as c:
                self.assertEqual(g.lookup(c,h,"1","2026-12-29"),{"status":"SNAPSHOT_UNAVAILABLE"})

    def test_deadline_window_does_not_approximate_days_or_publish_future_notice(self):
        from unittest.mock import patch
        a,d,f="中華民國115年12月15日","中華民國115年12月29日","中華民國115年12月16日"
        raw=xml(("2",a,d,"14"),("1",a,d,"14"),("3",f,d,"13"),("4",a,d,"15"),
                ("5",a,"",""),("9",a,d,"14"),("9",a,d,"14"))
        h=digest(raw)
        with connect(":memory:") as c:
            source(c,g.KEY,g.URL,g.KEY)
            receipt=index(c,g.KEY,raw,h)
            index(c,g.KEY,xml(("100",a,d,"14")),digest(xml(("100",a,d,"14"))))
            n=c.total_changes
            lookup=lambda start,end:g.deadline_window(c,h,start,end)
            out=lookup("2026-12-15","2026-12-29")
            self.assertEqual([r["meta_id"] for r in out["notices"]],["1","2"])
            self.assertEqual([r["provenance"]["locator"] for r in out["notices"]],["Record[2]:1","Record[1]:2"])
            self.assertEqual(out["excluded"],{"invalid_publication_or_deadline":1,"invalid_or_ambiguous_notice":2})
            self.assertEqual(lookup("2026-12-15","2026-12-28")["notices"],[])
            self.assertEqual(len(lookup("2026-12-29","2026-12-29")["notices"]),3)
            self.assertEqual(lookup("2026-12-30","2026-12-31")["notices"],[])
            self.assertEqual(c.total_changes,n)
            with self.assertRaises(ValueError):lookup("2026-12-30","2026-12-29")
            with patch.object(g,"verify_calendar",return_value=None):
                self.assertEqual(lookup("2026-12-29","2026-12-29"),{"status":"UNVERIFIED_WINDOW","notices":[]})
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator='Record[2]:1'",(receipt["document_id"],))
            self.assertEqual(lookup("2026-12-29","2026-12-29"),{"status":"SNAPSHOT_UNAVAILABLE"})

    def test_agency_inventory_matches_coissuers_without_prefix_or_future_leak(self):
        a,b="中華民國115年12月15日","中華民國115年12月16日"
        root=E.fromstring(xml(("1",a,"",""),("2",a,"",""),("3",b,"",""),("4",a,"","")))
        agencies=("交通部；內政部","交通部觀光署","交通部","交通部")
        urls=("https://gazette.nat.gov.tw/EG_FileManager/eguploadpub/eg012345/ch02/Eg.htm","",
              "","https://gazette.nat.gov.tw.evil.invalid/EG_FileManager/eguploadpub/eg012345/ch02/Eg.htm")
        for node,agency,url in zip(root,agencies,urls):
            E.SubElement(node,"PubGovName").text=agency
            E.SubElement(node,"GazetteHTML").text=url
        raw=E.tostring(root,encoding="utf-8");sha=digest(raw)
        with connect(":memory:") as c:
            source(c,g.KEY,g.URL,g.KEY)
            r=index(c,g.KEY,raw,sha)
            match=g.agency_inventory(c,sha,"交通部","2026-12-15")
            self.assertEqual(match["status"],"VERIFIED_AGENCY_INVENTORY")
            self.assertEqual([x["meta_id"] for x in match["notices"]],["1","4"])
            self.assertEqual(match["notices"][0]["issuing_agencies"],["交通部","內政部"])
            self.assertEqual(match["notices"][0]["notice_url"],urls[0])
            self.assertIsNone(match["notices"][1]["notice_url"])
            self.assertEqual(g.agency_inventory(c,sha,"交通","2026-12-15")["notices"],[])
            self.assertEqual(g.agency_inventory(c,sha,"交通部","2026-12-14")["notices"],[])
            self.assertEqual(g.agency_inventory(c,"f"*64,"交通部","2026-12-15"),{"status":"SNAPSHOT_UNAVAILABLE"})
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator='Record[2]:2'",(r["document_id"],))
            self.assertEqual(g.agency_inventory(c,sha,"交通部","2026-12-15"),{"status":"SNAPSHOT_UNAVAILABLE"})

    def test_filtered_deadline_window_requires_exact_agency_and_respects_cutoff(self):
        a,d="中華民國115年12月15日","中華民國115年12月29日"
        root=E.fromstring(xml(("1",a,d,"14"),("2",a,d,"14"),
                              ("3","中華民國115年12月16日",d,"13")))
        for node,name in zip(root,("行政院；經濟部","經濟部產業發展署","經濟部")):
            E.SubElement(node,"PubGovName").text=name
        raw=E.tostring(root,encoding="utf-8"); h=digest(raw)
        with connect(":memory:") as c:
            source(c,g.KEY,g.URL,g.KEY)
            r=index(c,g.KEY,raw,h)
            def check(agency,as_of="2026-12-15"):
                return g.deadline_window(c,h,as_of,"2026-12-29",agency=agency)
            self.assertEqual([x["meta_id"] for x in check("經濟部")["notices"]],["1"])
            self.assertEqual([x["meta_id"] for x in check("經濟部","2026-12-16")["notices"]],["1","3"])
            self.assertEqual(check("經濟")["notices"],[])
            self.assertEqual([x["meta_id"] for x in check("經濟部產業發展署")["notices"]],["2"])
            with self.assertRaises(ValueError):check("經濟部；行政院")
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator LIKE 'Record[2]%'",
                      (r["document_id"],))
            self.assertEqual(check("經濟部")["status"],"SNAPSHOT_UNAVAILABLE")

    def test_calendar_and_publication_outputs_require_their_proofs(self):
        raw=xml(("1","中華民國115年12月15日","中華民國115年12月29日","14"))
        with connect(":memory:") as c:
            source(c,g.KEY,g.URL,g.KEY)
            src={g.KEY:index(c,g.KEY,raw,digest(raw))}
            def inject(fail_coverage):
                def proof(*args):
                    out=record(*args)
                    if args[3].startswith("publication:")==fail_coverage:
                        return {**out,"matched":False}
                    return out
                return g.evaluate(c,str(fail_coverage),src,proof,as_of="2026-12-16")
            failed=inject(True)
            self.assertEqual((failed["status"],failed["publication_dates"],failed["counts"],failed["notices"]),
                             ("FAILED",{},{},[]))
            self.assertTrue(all(check["matched"] for check in failed["checks"]))
            deadline_failed=inject(False)
            self.assertEqual((deadline_failed["status"],deadline_failed["publication_dates"],
                              deadline_failed["counts"],deadline_failed["notices"]),
                             ("FAILED",{"2026-12-15":1},{},[]))

    def test_unfiltered_window_requires_exact_notice_membership(self):
        from unittest.mock import patch
        from datetime import date
        as_of=date(2026,12,15)
        through=date(2026,12,29)
        day=lambda s: date.fromisoformat(s).toordinal()
        raw=xml(("1","中華民國115年12月15日","中華民國115年12月29日","14"),
                ("2","中華民國115年12月16日","中華民國115年12月29日","13"))
        h=digest(raw)
        with connect(":memory:") as c:
            source(c,g.KEY,g.URL,g.KEY)
            index(c,g.KEY,raw,h)
            got=g.deadline_window(c,h,str(as_of),str(through))
            self.assertEqual([n["meta_id"] for n in got["notices"]],["1"])
            self.assertEqual(g.deadline_window(c,h,str(as_of),str(as_of))["notices"],[])
            with patch.object(g,"verify_deadline_selection",return_value=False):
                self.assertEqual(g.deadline_window(c,h,str(as_of),str(through)),
                                 {"status":"UNVERIFIED_WINDOW","notices":[]})
        rows=[("1",True,day("2026-12-15"),through.toordinal()),
              ("2",True,day("2026-12-16"),through.toordinal())]
        for invalid in ([],[{"meta_id":"2"}],[{"meta_id":"3"}],[{"meta_id":"1"}]*2):
            self.assertFalse(g.verify_deadline_selection(rows,invalid,as_of,through))


    def test_retrospective_deadline_bounds_are_independent_from_publication_cutoff(self):
        from datetime import date
        a,b,c,d="中華民國115年12月10日","中華民國115年12月15日","中華民國115年12月16日","中華民國115年12月18日"
        # A, B lie exactly on opposite boundaries; C's deadline is in the
        # window but had not been published by the query cutoff.
        root=E.fromstring(xml(("1",a,b,"5"),("2",a,d,"8"),("3",c,d,"2"),("4",a,c,"6"),("5",a,"","")))
        for node,name in zip(root,("行政院；經濟部","經濟部","經濟部","經濟部產業發展署","經濟部")):
            E.SubElement(node,"PubGovName").text=name
        raw=E.tostring(root,encoding="utf-8");sha=digest(raw)
        with connect(":memory:") as conn:
            source(conn,g.KEY,g.URL,g.KEY)
            index(conn,g.KEY,raw,sha)
            def check(cutoff,first,last,agency="經濟部"):
                return g.deadline_window(conn,sha,cutoff,last,agency=agency,start=first)
            data=check("2026-12-15","2026-12-15","2026-12-18")
            self.assertEqual([(x["meta_id"],x["as_of_relation"]) for x in data["notices"]],
                             [("1","deadline_day"),("2","before_deadline_day")])
            self.assertEqual([x["meta_id"] for x in check("2026-12-16","2026-12-15","2026-12-18")["notices"]],["1","2","3"])
            data=check("2026-12-30","2026-12-15","2026-12-18")
            self.assertEqual(data["from_date"],"2026-12-15")
            self.assertEqual([(x["meta_id"],x["signed_calendar_days_until_deadline"]) for x in data["notices"]],
                             [("1",-15),("2",-12),("3",-12)])
            self.assertEqual(check("2026-12-30","2026-12-15","2026-12-18","經濟")["notices"],[])
            for invalid in (("2026-12-19","2026-12-18"),("2025-12-28","2026-12-18"),("2026-12-15","2028-01-01")):
                with self.assertRaises(ValueError):check("2026-12-30",*invalid)
        d=lambda s: date.fromisoformat(s)
        rows=[("1",True,d("2026-12-15").toordinal(),d("2026-12-18").toordinal()),
              ("2",True,d("2026-12-16").toordinal(),d("2026-12-18").toordinal())]
        self.assertTrue(g.verify_deadline_selection(rows,[{"meta_id":"1"}],d("2026-12-15"),d("2026-12-18"),start_day=d("2026-12-18")))
        self.assertFalse(g.verify_deadline_selection(rows,[{"meta_id":"1"},{"meta_id":"2"}],d("2026-12-15"),d("2026-12-18"),start_day=d("2026-12-18")))
