from pathlib import Path
import tempfile,unittest,json
from core.agri_trace import KEY,URL,evaluate
from core.db import connect,source,digest
from core.pipeline import index
from core.usability import latest,record
from core.rehydrate import reload_solver_models

def row(crop,**kw):
    return {"交易日期":"2026-12-15","作物代號":crop,"市場代號":"104","溯源代號":"X",
      "交易金額_元":"14.25","交易量_公斤":"2.5",**kw}

class AgriTraceTest(unittest.TestCase):
    def test_closed_conflicting_future_and_zero_are_not_prices(self):
        rows=[row("ok"),row("closed",溯源代號="休市"),row("zero",交易量_公斤="0"),
              row("duplicate"),row("duplicate",交易金額_元="50"),row("future",交易日期="2026-12-17")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"test.sqlite"
            with connect(db) as c:
                source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw))
                p=evaluate(c,"run",{KEY:info},latest,record,as_of="2026-12-16")
                self.assertEqual(p["rows_modeled"],1)
                self.assertEqual(p["excluded"],{"market_closed":1,"invalid_or_zero_amount_weight":1,
                             "non_unique_key":2,"future_observation":1})
                self.assertEqual(p["status"],"DIAGNOSTIC_Z3")
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in p["checks"]))
            with connect(db) as c:
                self.assertEqual(reload_solver_models(c,"run")["reloaded"],4)

    def test_market_comparison_never_combines_day_or_trace(self):
        rows=[row("pair"),row("pair",市場代號="105",交易金額_元="15"),
              row("pair",市場代號="106",溯源代號="4",交易金額_元="99"),
              row("pair",市場代號="106",交易日期="2026-12-14",交易金額_元="99")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with tempfile.TemporaryDirectory() as tmp:
            with connect(Path(tmp)/"test.sqlite") as c:
                source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw))
                comparison=evaluate(c,"test",{KEY:info},latest,record,as_of="2026-12-16")["market_comparison"]
                self.assertEqual(comparison["market_groups"],1)
                self.assertEqual(comparison["single_market_groups"],2)
                [r]=comparison["reports"]
                self.assertEqual((r["trace_code"],r["markets"],r["difference"]),("X",2,"3/10"))
                self.assertEqual(r["min_markets"],["104"])
                self.assertEqual(r["max_markets"],["105"])
                self.assertEqual(r["hypothetical_break_even_extra_cost_per_kg"],"3/10")
                self.assertEqual(comparison["top_historical_spreads"],[r])
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in comparison["checks"]))

    def test_failed_verification_must_fail_domain_and_withhold_ranking(self):
        rows=[row("pair"),row("pair",市場代號="105",交易金額_元="15")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        for failed_key in (KEY,"commodity_trace_market_range","commodity_trace_weighted_market"):
            def failed_proof(c,run,key,*args):
                p=record(c,run,key,*args)
                if key==failed_key:
                    p["matched"]=False
                return p
            with self.subTest(failed_key=failed_key), tempfile.TemporaryDirectory() as tmp:
                with connect(Path(tmp)/"test.sqlite") as c:
                    source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw))
                    p=evaluate(c,"test",{KEY:info},latest,failed_proof,as_of="2026-12-16")
                    expected_range="FAILED" if failed_key=="commodity_trace_market_range" else "DIAGNOSTIC_Z3"
                    self.assertEqual(p["market_comparison"]["status"],expected_range)
                    self.assertEqual(p["status"],"FAILED")
                    self.assertEqual(p["market_comparison"]["top_historical_spreads"],[])
                    self.assertEqual(p["market_comparison"]["reports"],[])
                    self.assertEqual(p["weighted_market_observations"]["reports"],[])

    def test_altered_archived_row_cannot_be_used_as_official_evidence(self):
        raw=json.dumps([row("valid"),row("pair",市場代號="105")],ensure_ascii=False).encode()
        with tempfile.TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw));doc=latest(c,KEY)
            adjusted=json.dumps(row("valid",交易金額_元="14250"),ensure_ascii=False)
            c.execute("UPDATE document_sections SET text=? WHERE document_id=? AND locator='0'",(adjusted,doc))
            result=evaluate(c,"run",{KEY:info},latest,record,as_of="2026-12-16")
            self.assertEqual((result["status"],result["checks"]),("SOURCE_UNAVAILABLE",[]))


    def test_pooled_price_weights_market_observations_by_actual_volume(self):
        rows=[row("pair",交易金額_元="10",交易量_公斤="1"),
              row("pair",市場代號="105",交易金額_元="30",交易量_公斤="9"),
              row("pair",市場代號="106",溯源代號="different",交易金額_元="600",交易量_公斤="2")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw))
            out=evaluate(c,"pooled",{KEY:info},latest,record,as_of="2026-12-16")
            [item]=out["market_comparison"]["reports"]
            self.assertEqual(item["weighted_observed_per_kg"],"4")
            self.assertEqual(item["total_observed_amount_twd"],"40")
            self.assertEqual(item["total_observed_weight_kg"],"10")
            self.assertEqual(item["min_reported_weight_share"],"9/10")
            self.assertEqual(item["max_reported_weight_share"],"1/10")
            self.assertFalse(item["extremes_same_observation_level"])
            self.assertEqual(reload_solver_models(c,"pooled")["reloaded"],6)

    def test_equal_observed_price_counts_same_weight_at_both_extremes(self):
        rows=[row("pair",交易金額_元="10",交易量_公斤="1"),
              row("pair",市場代號="105",交易金額_元="90",交易量_公斤="9")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw))
            result=evaluate(c,"ties",{KEY:info},latest,record,as_of="2026-12-16")
            [item]=result["market_comparison"]["reports"]
            self.assertEqual((item["min_reported_weight_share"], item["max_reported_weight_share"]),("1","1"))
            self.assertTrue(item["extremes_same_observation_level"])
            self.assertTrue(all(x["matched"] for x in result["market_comparison"]["checks"]))

    def test_market_summary_is_mass_weighted_and_never_mixes_crop_date_or_market(self):
        rows=[row("a",交易金額_元="6",交易量_公斤="1"),
              row("a",溯源代號="Y",交易金額_元="10",交易量_公斤="4"),
              row("a",市場代號="106"),row("b"),
              row("a",交易日期="2026-12-14")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with tempfile.TemporaryDirectory() as tmp:
            with connect(Path(tmp)/"test.sqlite") as c:
                source(c,KEY,URL,KEY);info=index(c,KEY,raw,digest(raw))
                weighted=evaluate(c,"weighted",{KEY:info},latest,record,as_of="2026-12-16")["weighted_market_observations"]
                self.assertEqual(weighted["groups"],4)
                [combined]=[r for r in weighted["reports"] if r["rows"]==2]
                self.assertEqual((combined["amount"],combined["kilograms"],combined["amount_per_kg"]),("16","5","16/5"))
                self.assertTrue(all(x["matched"] and not x["executable_profit"] for x in weighted["checks"]))
                import z3
                smt=c.execute("SELECT model FROM solver_results WHERE run_id=? AND model LIKE ?",
                              ("weighted","%observed_market_kg%")).fetchall()
                self.assertTrue(smt, "weighted proof must contain the observed mass")
                for (model,) in smt:
                    self.assertIn("observed_market_amount",model)
                    self.assertIn("observed_market_kg",model)
                witnesses=[]
                for (model,) in smt:
                    solver=z3.Solver();solver.from_string(model)
                    if solver.check()==z3.sat:witnesses.append(solver)
                [witness]=witnesses
                index_of_combined=weighted["reports"].index(combined)
                witness.add(z3.Int("weighted_market_group")==index_of_combined)
                self.assertEqual(witness.check(),z3.sat)
                witness.add(z3.Or(z3.Real("observed_market_kg")!=5,z3.Real("observed_market_amount")!=16))
                self.assertEqual(witness.check(),z3.unsat)

    def test_explicit_historical_lookup_never_substitutes_scope_or_unverified_rows(self):
        from core.agri_trace import lookup
        from core.query import readonly
        from core.db import canonical
        rows=[row("ok"),row("dup"),row("dup"),row("invalid",交易量_公斤="0")]
        raw=canonical(rows).encode()
        h=digest(raw)
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"test.sqlite"
            with connect(db) as c:
                source(c,KEY,URL,KEY)
                index(c,KEY,raw,h)
            with readonly(db) as c:
                result=lookup(c,h,"2026-12-15","ok","104","X")
                self.assertEqual(result["status"],"VERIFIED_HISTORICAL_OBSERVATION")
                self.assertEqual(result["observed_twd_per_kg"],"57/10")
                self.assertEqual(result["provenance"]["locator"],"0")
                self.assertEqual(lookup(c,h,"2026-12-14","ok","104","X")["status"],"NO_OBSERVATION")
                self.assertEqual(lookup(c,h,"2026-12-15","ok","105","X")["status"],"NO_OBSERVATION")
                self.assertEqual(lookup(c,h,"2026-12-15","dup","104","X")["status"],"AMBIGUOUS_OBSERVATION")
                self.assertEqual(lookup(c,h,"2026-12-15","invalid","104","X")["status"],"INVALID_OBSERVATION")
                self.assertEqual(lookup(c,"0"*64,"2026-12-15","ok","104","X")["status"],"SNAPSHOT_UNAVAILABLE")
                self.assertEqual(c.total_changes,0)
            with connect(db) as c:
                forged=[row("ok",交易金額_元="999"),*rows[1:]]
                c.execute("UPDATE document_sections SET text=? WHERE locator='0'",(canonical(forged[0]),))
                c.execute("UPDATE documents SET metadata=json_set(metadata,'$.section_digest',?)",(digest(forged),))
                self.assertEqual(lookup(c,h,"2026-12-15","ok","104","X")["status"],"SNAPSHOT_UNAVAILABLE")

    def test_weighted_archived_lookup_refuses_to_drop_bad_rows_from_the_exact_group(self):
        from core.agri_trace import lookup_weighted_group
        from core.db import canonical
        first=row("ok",交易金額_元="90",交易量_公斤="3")
        second=row("ok",溯源代號="Y",交易金額_元="10",交易量_公斤="2")
        normal=[first,second,row("ok",市場代號="105"),row("other")]
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            def store_raw(rows):
                raw=canonical(rows).encode();h=digest(raw);index(c,KEY,raw,h);return h
            def get(h,day="2026-12-15"):return lookup_weighted_group(c,h,day,"ok","104")
            h=store_raw(normal)
            before=c.total_changes;r=get(h)
            self.assertEqual((r["status"],r["reported_amount_twd"],r["reported_weight_kg"],r["weighted_twd_per_kg"]),
                 ("VERIFIED_ARCHIVED_MARKET_GROUP","100","5","20"))
            self.assertEqual([x["original_position"] for x in r["provenance"]["rows"]],[0,1])
            self.assertEqual(get(h,"2026-12-16")["status"],"NO_OBSERVATION")
            self.assertEqual(c.total_changes,before)
            for bad in (first,row("ok",溯源代號="Z",交易量_公斤="0"),row("ok",溯源代號="")):
                self.assertEqual(get(store_raw([*normal,bad]))["status"],"UNVERIFIABLE_GROUP")
            doc=r["provenance"]["document_id"]
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator='1'",(doc,))
            self.assertEqual(get(h)["status"],"SNAPSHOT_UNAVAILABLE")

    def test_archived_weighted_comparison_requires_both_exact_market_groups(self):
        from core.agri_trace import compare_archived_groups
        rows=[row("pair"),row("pair",市場代號="105",交易金額_元="15"),
              row("pair",市場代號="106",溯源代號="休市")]
        raw=json.dumps(rows,ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY);r=index(c,KEY,raw,digest(raw))
            def compare(a,b):return compare_archived_groups(c,digest(raw),"2026-12-15","pair",a,b)
            self.assertEqual(compare("104","105")["signed_b_minus_a_twd_per_kg"],"3/10")
            self.assertEqual(compare("105","104")["signed_b_minus_a_twd_per_kg"],"-3/10")
            self.assertEqual(compare("104","106")["status"],"COMPARISON_UNAVAILABLE")
            with self.assertRaises(ValueError):compare("104","104")
            c.execute("DELETE FROM document_sections WHERE document_id IN (SELECT id FROM documents WHERE source_id=?) AND locator='2'",(KEY,))
            self.assertEqual(compare("104","105")["status"],"COMPARISON_UNAVAILABLE")

    def test_incomplete_cohorts_are_not_reported_as_aggregate_prices(self):
        raw=json.dumps([row("partial"),row("partial",市場代號="105"),
                        row("partial",市場代號="106"),row("partial",市場代號="106",交易量_公斤="0"),
                        row("partial",市場代號="104",溯源代號="Y",交易量_公斤="0"),
                        row("complete"),row("complete",市場代號="105")],ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY); info=index(c,KEY,raw,digest(raw))
            out=evaluate(c,"coverage",{KEY:info},latest,record,as_of="2026-12-16")
            self.assertEqual(out["rows_modeled"],4)
            self.assertEqual({r["crop"] for r in out["market_comparison"]["reports"]},{"complete"})
            self.assertEqual(out["market_comparison"]["incomplete_cohorts"],2)
            weighted=out["weighted_market_observations"]
            self.assertEqual({(r["crop"],r["market"]) for r in weighted["reports"]},
                             {("complete","104"),("complete","105"),("partial","105")})
            self.assertEqual(weighted["incomplete_cohorts"],2)

    def test_report_requires_raw_archive_hash_and_matching_source_header(self):
        raw=json.dumps([row("crop")],ensure_ascii=False).encode()
        valid=digest(raw)
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            with self.assertRaisesRegex(ValueError,"agriculture trace raw identity"):
                index(c,KEY,raw+b" ",valid)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM documents").fetchone()[0],0)
            info=index(c,KEY,raw,valid)
            c.execute("UPDATE documents SET metadata=json_set(metadata,'$.source_url','incorrect')")
            result=evaluate(c,"invalid-header",{KEY:info},latest,record,as_of="2026-12-16")
            self.assertEqual((result["status"],result["checks"]),("SOURCE_UNAVAILABLE",[]))

    def test_run_uses_bound_archive_not_later_ingestion_or_future_rows(self):
        raw=json.dumps([row("known"),row("not-yet",交易日期="2026-12-17")],ensure_ascii=False).encode()
        later=json.dumps([row("later")],ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            receipt=index(c,KEY,raw,digest(raw))
            newer=index(c,KEY,later,digest(later))
            self.assertNotEqual(receipt["document_id"],newer["document_id"])
            c.execute("UPDATE documents SET fetched_at=? WHERE id=?",("2026-12-15T16:01:00+00:00",receipt["document_id"]))
            out=evaluate(c,"same",{KEY:receipt},latest,record,as_of="2026-12-18")
            self.assertEqual((out["status"],out["archive_document_id"],out["rows_modeled"]),
                             ("DIAGNOSTIC_Z3",receipt["document_id"],1))
            self.assertEqual(out["excluded"],{"post_capture_observation":1})
            self.assertEqual(out["effective_cutoff"],"2026-12-16")
            for bad in ({"document_id":newer["document_id"]},{"raw_sha256":newer["raw_sha256"]}):
                invalid=evaluate(c,"bad",{KEY:{**receipt,**bad}},latest,record,as_of="2026-12-18")
                self.assertEqual(invalid["status"],"SOURCE_UNAVAILABLE")

    def test_archived_crop_inventory_reports_unverified_markets_without_inventing_data(self):
        from core.agri_trace import archived_crop_markets
        raw=json.dumps([row("A"),row("A",市場代號="105",交易量_公斤="0"),
                        row("B",市場代號="106")],ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            receipt=index(c,KEY,raw,digest(raw))
            result=archived_crop_markets(c,receipt["raw_sha256"],"2026-12-15","A")
            self.assertEqual(result["status"],"PARTIAL_ARCHIVED_CROP_INVENTORY")
            self.assertIsNone(result["crop_summary"])
            self.assertEqual([(m["market"],m["status"]) for m in result["markets"]],
                             [("104","VERIFIED_ARCHIVED_MARKET_GROUP"),("105","UNVERIFIABLE_GROUP")])
            self.assertEqual(archived_crop_markets(c,"f"*64,"2026-12-15","A")["status"],"SNAPSHOT_UNAVAILABLE")

    def test_crop_inventory_aggregate_weights_all_verified_rows_not_market_means(self):
        from core.agri_trace import archived_crop_markets
        raw=json.dumps([row("A",交易金額_元="100",交易量_公斤="5"),
                        row("A",市場代號="105",交易金額_元="900",交易量_公斤="15")],ensure_ascii=False).encode()
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            receipt=index(c,KEY,raw,digest(raw))
            result=archived_crop_markets(c,receipt["raw_sha256"],"2026-12-15","A")
            self.assertEqual(result["status"],"VERIFIED_ARCHIVED_CROP_INVENTORY")
            self.assertEqual(result["crop_summary"],{"source_rows":2,"reported_amount_twd":"1000",
                "reported_weight_kg":"20","weighted_twd_per_kg":"50"})

    def test_trace_comparison_uses_exact_daily_pair_or_no_gap(self):
        from core.agri_trace import compare_archived_trace
        rows=[row("A1",溯源代號="7",交易金額_元="120",交易量_公斤="3"),
              row("A1",市場代號="105",溯源代號="7",交易金額_元="135",交易量_公斤="5"),
              row("A1",市場代號="105",溯源代號="6",交易金額_元="800"),
              row("A1",市場代號="104",溯源代號="6",交易日期="2026-12-14"),
              row("rest",溯源代號="休市",交易金額_元="0",交易量_公斤="0")]
        with connect(":memory:") as c:
            source(c,KEY,URL,KEY)
            def ingest(items):
                blob=json.dumps(items,ensure_ascii=False).encode()
                return index(c,KEY,blob,digest(blob))
            first=ingest(rows)
            def query(sha=first["raw_sha256"],crop="A1",a="104",b="105",trace="7"):
                return compare_archived_trace(c,sha,"2026-12-15",crop,a,b,trace)
            changes=c.total_changes
            found=query()
            self.assertEqual(found["status"],"VERIFIED_ARCHIVED_TRACE_COMPARISON")
            self.assertEqual(found["signed_b_minus_a_twd_per_kg"],"-13")
            self.assertEqual(found["absolute_gap_twd_per_kg"],"13")
            self.assertEqual([obs["provenance"]["locator"] for obs in found["markets"]],["0","1"])
            self.assertEqual(query(a="105",b="104")["signed_b_minus_a_twd_per_kg"],"13")
            self.assertEqual(query(trace="6"),{"status":"COMPARISON_UNAVAILABLE",
                "market_statuses":["NO_OBSERVATION","VERIFIED_HISTORICAL_OBSERVATION"]})
            self.assertEqual(query(crop="rest",trace="休市"),{"status":"COMPARISON_UNAVAILABLE",
                "market_statuses":["NO_OBSERVATION","NO_OBSERVATION"]})
            self.assertEqual(c.total_changes,changes)
            with self.assertRaises(ValueError):query(a="104",b="104")
            with self.assertRaises(ValueError):query(trace=" 7")
            duplicate=ingest([*rows,dict(rows[0],交易金額_元="200")])
            self.assertEqual(query(duplicate["raw_sha256"])["market_statuses"][0],"AMBIGUOUS_OBSERVATION")
            c.execute("DELETE FROM document_sections WHERE document_id=? AND locator='0'",(first["document_id"],))
            self.assertEqual(query()["market_statuses"],["SNAPSHOT_UNAVAILABLE","SNAPSHOT_UNAVAILABLE"])
