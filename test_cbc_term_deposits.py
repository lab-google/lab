import csv
from datetime import date
import io
from pathlib import Path
import tempfile
import unittest

from core.db import canonical,connect,digest,document,section,source,check
from core.official_finance import URL,parse
from core.pipeline import index
from core.cbc_term_deposits import evaluate
from core.rehydrate import reload_solver_models
from core.usability import latest,record

HEADER=["0資料日期","1金融機構代號","2金融機構名稱","3牌告利率項目","4牌告利率名稱",
        "5存期起日","6存期迄日","7存期中文","8額度代碼","9額度代碼中文","10生效日期",
        "11生效時間","12固定利率(2位整數/3位小數)","13機動利率(2位整數/3位小數)"]
def row(kind="定期存款",code="30",lower="00030",upper="00059",label="１月",tier="00000",
        tier_label="一般",rate="01225",floating="00000",quoted="1151215",effective="1130325"):
    return [quoted,"0040000","示例銀行",code,kind,lower,upper,label,tier,tier_label,effective,"0000",rate,floating]
def make(rows):
    f=io.StringIO();writer=csv.writer(f);writer.writerow(HEADER);writer.writerows(rows);return f.getvalue().encode("utf-8-sig")
DEMAND=row("活期存款","10","00000","00000","",rate="00000",floating="00705")

class CBCTermDepositsTests(unittest.TestCase):
    def test_typed_terms_without_mixing_products_or_tiers(self):
        source_bytes=make([DEMAND,row(),row(lower="00360",upper="00719",label="１年",rate="01700"),
             row("定期儲蓄存款","40","00360","00719","１年",rate="01725",floating="01705"),
             row(tier="00300",tier_label="大額",rate="09900"),row(tier_label="專案",rate="09900"),
             row("無實體存單定期存款利率","50",rate="09900"),row(code="40",rate="09900"),
             row(lower="00058",upper="00057",rate="09900"),row(effective="1151216",rate="09900")])
        old,new=parse(source_bytes),parse(source_bytes,include_terms=True)
        self.assertEqual(len(old),1)
        self.assertEqual(len(new),5)
        term=new[1]
        self.assertEqual((term["term_start_field"],term["term_end_field"],term["term_label"]),(30,59,"1月"))
        self.assertEqual((term["annual_rate"],term["effective_date"],term["quoted_date"]),("49/4000","2024-03-25","2026-12-15"))
        self.assertEqual([x["kind"] for x in new].count("term_savings"),2)
    def test_ambiguous_header_columns_do_not_supply_a_rate_or_term_identity(self):
        for label in ("14資料日期", "14固定利率(備用)", "14機動利率(備用)"):
            with self.subTest(label=label):
                f=io.StringIO()
                writer=csv.writer(f)
                writer.writerow([*HEADER,label])
                writer.writerow([*row(), "1151214" if label.endswith("資料日期") else "05500"])
                with self.assertRaisesRegex(ValueError,"ambiguous CBC"):
                    parse(f.getvalue().encode("utf-8-sig"),include_terms=True)

    def test_equal_demand_rate_does_not_hide_conflicting_source_identity(self):
        # The same observed rate does not establish its effective date or bank name.
        for field, value in ((10, "1140325"), (2, "另一家銀行")):
            variant = DEMAND.copy()
            variant[field] = value
            for rows in ([DEMAND, variant], [variant, DEMAND]):
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "conflicting CBC rates"):
                    parse(make(rows), include_terms=True)
        duplicates = parse(make([DEMAND, DEMAND]), include_terms=True)
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(duplicates[0]["source_lines"], [2, 2])

    def test_term_conflicts_fail_closed(self):
        with self.assertRaisesRegex(ValueError,"conflicting CBC rates"):
            parse(make([row(),row(rate="09900")]),include_terms=True)
    def test_receipt_readback_ignores_newer_snapshot_and_rejects_missing_rows(self):
        c=connect(":memory:")
        source(c,"bank_deposit_cbc",URL,"finance")
        first=make([row()]); second=make([row(rate="05500")])
        receipt=index(c,"bank_deposit_cbc",first,digest(first))
        doc=latest(c,"bank_deposit_cbc")
        index(c,"bank_deposit_cbc",second,digest(second))
        run=lambda name:evaluate(c,name,{"bank_deposit_cbc":receipt},record,
          lambda *_: (_ for _ in ()).throw(AssertionError("unbound latest snapshot")),as_of=date(2026,12,15))
        self.assertEqual(run("historical")["status"],"DIAGNOSTIC_Z3")
        locator,text=c.execute("SELECT locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchone()
        import json
        changed=json.loads(text)
        changed["annual_rate"]="1/10"
        c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator=?",(canonical(changed),doc,locator))
        self.assertEqual(run("altered")["status"],"FAILED")
        c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator=?",(text,doc,locator))
        c.execute("UPDATE document_sections SET locator='bad' WHERE document_id=?",(doc,))
        self.assertEqual(run("missing")["status"],"FAILED")
    def test_same_source_bytes_reindex_then_solve_and_reload(self):
        data=make([DEMAND,row(),row(quoted="1151216",effective="1151216",rate="09900")])
        h=digest(data)
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"proof.sqlite")
            source(c,"bank_deposit_cbc",URL,"finance")
            old,_=document(c,"bank_deposit_cbc","snapshot",h,h)
            section(c,old,"0",canonical(parse(data)[0]))
            report={"bank_deposit_cbc":index(c,"bank_deposit_cbc",data,h)}
            self.assertNotEqual(old,latest(c,"bank_deposit_cbc"))
            self.assertEqual(c.execute("SELECT count(*) FROM documents").fetchone(),(2,))
            index(c,"bank_deposit_cbc",data,h)
            self.assertEqual(c.execute("SELECT count(*) FROM documents").fetchone(),(2,))
            out=evaluate(c,"term-test",report,record,latest,as_of=date(2026,12,15))
            self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(out["rows_by_kind_and_mode"],{"term:fixed":1})
            self.assertEqual(out["observation_date"],"2026-12-15")
            self.assertEqual([x["status"] for x in out["checks"]],["SAT","UNSAT","UNSAT"])
            self.assertTrue(all(not x["executable_profit"] and len(x["evidence"])==1 for x in out["checks"]))
            self.assertEqual(reload_solver_models(c,"term-test")["reloaded"],3)
            self.assertEqual(c.execute("SELECT raw_sha256 FROM documents WHERE id=?",(latest(c,"bank_deposit_cbc"),)).fetchone(),(h,))
            check(c)

    def test_overlapping_labels_keep_ambiguous_rates_without_inventing_priority(self):
        data=make([row(lower="00090",upper="00120",label="3月",rate="00200"),
                   row(lower="00120",upper="00150",label="4月",rate="00100"),
                   row(lower="00091",upper="00110",label="另一3月",rate="00200"),
                   row("定期儲蓄存款","40","00120","00150","4月",rate="00900")])
        h=digest(data)
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/"proof.sqlite"
            c=connect(db)
            source(c,"bank_deposit_cbc",URL,"finance")
            report={"bank_deposit_cbc":index(c,"bank_deposit_cbc",data,h)}
            out=evaluate(c,"overlap",report,record,latest,as_of=date(2026,12,15))
            result=out["term_overlap"]
            self.assertEqual(result["same_rate_intervals"],1)
            [issue]=result["ambiguous_intervals"]
            self.assertEqual((issue["status"],issue["term_start_field"],issue["term_end_field"]),("AMBIGUOUS_TERM_RATE",120,120))
            self.assertEqual({(a["label"],a["annual_rate"]) for a in issue["alternatives"]},{("3月","1/500"),("4月","1/1000")})
            self.assertTrue(all(x["matched"] and not x["executable_profit"] and len(x["evidence"])==2 for x in result["checks"]))
            c.commit();c.close()
            with connect(db) as saved:
                self.assertEqual(reload_solver_models(saved,"overlap")["reloaded"],len(out["checks"])+2)

    def test_only_matching_product_and_mode_can_overlap(self):
        data=make([row(rate="00100",floating="00050"),
                   row("定期儲蓄存款","40","00030","00059","1月",rate="00900")])
        h=digest(data)
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"proof.sqlite")
            source(c,"bank_deposit_cbc",URL,"finance")
            report={"bank_deposit_cbc":index(c,"bank_deposit_cbc",data,h)}
            out=evaluate(c,"separate-products",report,record,latest,as_of=date(2026,12,15))
            self.assertEqual(out["term_overlap"],{"same_rate_intervals":0,"ambiguous_intervals":[],"checks":[]})

    def test_mode_comparison_requires_the_same_original_row(self):
        data=make([row(rate="01100",floating="01000"),
                   row(lower="00060",upper="00089",label="2月",rate="01200",floating="01200"),
                   row(lower="00090",upper="00119",label="3月",rate="01300",floating="01400"),
                   row(lower="00120",upper="00149",label="4月",rate="01110"),
                   row(lower="00120",upper="00149",label="4月",rate="00000",floating="01200")])
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"terms.sqlite")
            self.addCleanup(c.close)
            source(c,"bank_deposit_cbc",URL,"finance")
            h=digest(data)
            result=evaluate(c,"pairs",{"bank_deposit_cbc":index(c,"bank_deposit_cbc",data,h)},
                            record,latest,as_of=date(2026,12,15))
            out=result["published_mode_comparison"]
            self.assertEqual((out["paired_rows"],out["unpaired_rows"]),(3,2))
            self.assertEqual(out["direction_counts"],{"FIXED_HIGHER":1,"EQUAL":1,"FLOATING_HIGHER":1})
            self.assertEqual([x["status"] for x in out["checks"]],["SAT","UNSAT"])
            self.assertTrue(all(len(x["evidence"])==6 and not x["executable_profit"] for x in out["checks"]))
            self.assertEqual(reload_solver_models(c,"pairs")["status"],"PASS")

    def test_raw_line_locator_keeps_blank_and_multiline_records_and_both_modes(self):
        from core.official_finance import locator,resolve_row
        original=row(rate="01100",floating="01000")
        original[2]="示例\n銀行"
        bytes0=make([original,row(lower="00060",upper="00089",label="2月")])
        first,rest=bytes0.split(b"\r\n",1)
        data=first+b"\r\n\r\n"+rest
        h=digest(data)
        records=parse(data,include_terms=True)
        self.assertEqual([locator(r) for r in records],[
            "csv:lines:3-4:fixed","csv:lines:3-4:floating","csv:lines:5-5:fixed"])
        for r in records:
            self.assertEqual(resolve_row(data,h,locator(r))["original"],r["original"])
        with self.assertRaisesRegex(ValueError,"checksum"):
            resolve_row(data+b"\n",h,locator(records[0]))
        with self.assertRaisesRegex(ValueError,"not present"):
            resolve_row(data,h,"csv:lines:3-3:fixed")
        with tempfile.TemporaryDirectory() as tmp:
            c=connect(Path(tmp)/"raw.sqlite")
            self.addCleanup(c.close)
            source(c,"bank_deposit_cbc",URL,"finance")
            index(c,"bank_deposit_cbc",data,h)
            self.assertEqual({x[0] for x in c.execute("SELECT locator FROM document_sections")},
                             {locator(r) for r in records})

    def test_historical_lookup_keeps_overlaps_and_rejects_tampering(self):
        from core.cbc_term_deposits import lookup
        from core.query import readonly
        d1=row(lower="00030",upper="00059",label="1月",rate="01225")
        d2=row(lower="00059",upper="00080",label="2月",rate="01500")
        d3=row(lower="00080",upper="00090",label="3月",rate="01500")
        h=digest(raw:=make([d1,d2,d3]))
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"archive.sqlite"
            with connect(path) as c:
                source(c,"bank_deposit_cbc",URL,"finance")
                receipt=index(c,"bank_deposit_cbc",raw,h)
                other=digest(newer:=make([row(quoted="1151216",rate="02500")]))
                index(c,"bank_deposit_cbc",newer,other)
            with readonly(path) as c:
                def find(term,day="2026-12-15",bank="0040000",mode="fixed",sha=h):
                    return lookup(c,sha,day,bank,"term",mode,term)
                ambiguous=find(59)
                self.assertEqual(ambiguous["status"],"AMBIGUOUS_TERM_RATE")
                self.assertIsNone(ambiguous["annual_rate_fraction"])
                self.assertEqual({x["annual_rate_fraction"] for x in ambiguous["matches"]},{"49/4000","3/200"})
                self.assertEqual({x["locator"] for x in ambiguous["matches"]},{"csv:lines:2-2:fixed","csv:lines:3-3:fixed"})
                self.assertEqual(find(80)["annual_rate_fraction"],"3/200")
                self.assertEqual(len(find(80)["matches"]),2)
                for void in (find(29),find(60,mode="floating"),find(35,day="2026-12-16"),find(35,bank="0030000")):
                    self.assertEqual(void,{"status":"NO_OBSERVATION"})
                self.assertEqual(find(35,sha="f"*64),{"status":"SNAPSHOT_UNAVAILABLE"})
                with self.assertRaises(ValueError):find(35,day="2026-02-30")
            with connect(path) as c:
                c.execute("UPDATE document_sections SET text='{}' WHERE document_id=?",(receipt["document_id"],))
            with readonly(path) as c:
                self.assertEqual(lookup(c,h,"2026-12-15","0040000","term","fixed",35),{"status":"SNAPSHOT_UNAVAILABLE"})

    def test_solver_never_models_rate_dated_after_snapshot_capture(self):
        key="bank_deposit_cbc"
        data=make([row(),row(quoted="1151216",effective="1151216",rate="09900")])
        with connect(":memory:") as c:
            source(c,key,URL,"finance"); receipt=index(c,key,data,digest(data))
            doc=receipt["document_id"]
            # UTC 16:00 on the 14th is midnight on the 15th in Taiwan.
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",("2026-12-14T16:00:00+00:00",doc))
            out=evaluate(c,"bounded",{key:receipt},record,latest,as_of=date(2026,12,17))
            self.assertEqual((out["status"],out["observation_date"],out["freshness"]),
                             ("DIAGNOSTIC_Z3","2026-12-15","HISTORICAL"))
            self.assertEqual(out["post_capture_rows_excluded"],1)
            self.assertEqual(reload_solver_models(c,"bounded")["reloaded"],3)
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",("2026-12-14T16:00:00",doc))
            self.assertEqual(evaluate(c,"bad",{key:receipt},record,latest,as_of=date(2026,12,17))["status"],"FAILED")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM solver_results WHERE run_id='bad'").fetchone()[0],0)


    def test_proof_requires_cbc_endpoint_metadata_and_original_section_ids(self):
        import json
        from core.cbc_term_deposits import validated_snapshot
        key="bank_deposit_cbc"; data=make([row()])
        with connect(":memory:") as c:
            source(c,key,URL,"finance")
            receipt=index(c,key,data,digest(data))
            doc=receipt["document_id"]
            meta=json.loads(c.execute("SELECT metadata FROM documents WHERE id=?",(doc,)).fetchone()[0])
            self.assertIsNotNone(validated_snapshot(c,receipt))
            for patch in ({"rows":True},{"source_url":"https://example.invalid"},{"locator_scheme":"outdated"}):
                c.execute("UPDATE documents SET metadata=? WHERE id=?",(canonical({**meta,**patch}),doc))
                self.assertIsNone(validated_snapshot(c,receipt))
            c.execute("UPDATE documents SET metadata=? WHERE id=?",(canonical(meta),doc))
            source(c,key,"https://example.invalid","finance")
            self.assertIsNone(validated_snapshot(c,receipt))
            source(c,key,URL,"finance")
            c.execute("UPDATE document_sections SET id='relabelled' WHERE document_id=?",(doc,))
            self.assertIsNone(validated_snapshot(c,receipt))
            result=evaluate(c,"bad-proof",{key:receipt},record,latest,as_of=date(2026,12,15))
            self.assertEqual(result["status"],"FAILED")
            self.assertFalse(c.execute("SELECT id FROM solver_results WHERE run_id='bad-proof'").fetchone())

    def test_fixed_floating_prefers_complete_physical_row_and_requires_proof(self):
        duplicated=row(rate="01100",floating="01000")
        raw=make([row(rate="01100"),row(rate="00000",floating="01000"),duplicated,duplicated,
                  row(lower="00060",upper="00089",rate="01000",floating="01100")])
        self.assertEqual([r["source_lines"] for r in parse(raw,include_terms=True)[:2]],[[4,4],[4,4]])
        with tempfile.TemporaryDirectory() as d,connect(Path(d)/"proof.sqlite") as c:
            source(c,"bank_deposit_cbc",URL,"finance")
            receipt={"bank_deposit_cbc":index(c,"bank_deposit_cbc",raw,digest(raw))}
            def run(name,rec):
                return evaluate(c,name,receipt,rec,latest,as_of=date(2026,12,15))["published_mode_comparison"]
            out=run("ordinary",record)
            self.assertEqual((out["paired_rows"],out["direction_counts"]),
                             (2,{"FIXED_HIGHER":1,"EQUAL":0,"FLOATING_HIGHER":1}))
            def fail(*args):
                result=record(*args)
                return {**result,"matched":False} if args[2]=="cbc_mode_comparison" else result
            failed=run("failed",fail)
            self.assertEqual((failed["status"],failed["direction_counts"]),("FAILED",{}))

    def test_term_inventory_exposes_overlap_and_never_fills_a_gap_or_other_product(self):
        from core.cbc_term_deposits import archived_term_bands,lookup
        from unittest.mock import patch
        raw=make([row(upper="00079"),
                  row(lower="00060",upper="00089",label="區間乙",rate="01350"),
                  row(lower="00100",upper="00105",label="區間丙",rate="01800"),
                  row("定期儲蓄存款","40","00090","00099",label="不同商品")])
        with connect(":memory:") as c:
            source(c,"bank_deposit_cbc",URL,"CBC")
            receipt=index(c,"bank_deposit_cbc",raw,digest(raw))
            def ask(day="2026-12-15",bank="0040000",mode="fixed"):
                return archived_term_bands(c,receipt["raw_sha256"],day,bank,"term",mode)
            before=c.total_changes
            result=ask()
            self.assertEqual(result["status"],"VERIFIED_ARCHIVED_TERM_BANDS")
            self.assertEqual([(b["lower"],b["upper"],b["status"],b["annual_rate_fractions"])
                              for b in result["bands"]],
                [(30,59,"VERIFIED_NOMINAL_RATE",["49/4000"]),
                 (60,79,"AMBIGUOUS_TERM_RATE",["49/4000","27/2000"]),
                 (80,89,"VERIFIED_NOMINAL_RATE",["27/2000"]),
                 (100,105,"VERIFIED_NOMINAL_RATE",["9/500"])])
            self.assertEqual(lookup(c,receipt["raw_sha256"],"2026-12-15","0040000","term","fixed",90)["status"],"NO_OBSERVATION")
            self.assertEqual(ask("2026-12-14")["status"],"NO_OBSERVATION")
            self.assertEqual(ask(bank="0050000")["status"],"NO_OBSERVATION")
            self.assertEqual(ask(mode="floating")["status"],"NO_OBSERVATION")
            self.assertEqual(c.total_changes,before)
            with patch("core.cbc_term_deposits.split_term_bands",return_value=[]):
                self.assertEqual(ask(),{"status":"UNVERIFIED_TERM_BANDS","bands":[]})
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=?",(receipt["document_id"],))
            self.assertEqual(ask(),{"status":"SNAPSHOT_UNAVAILABLE","bands":[]})
