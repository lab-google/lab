from pathlib import Path
import tempfile
import unittest
from core.db import canonical,check,connect,digest,document,section,source,evidence
from core.pipeline import index
from core.procurement_award_timeline import eligible_award_observations,evaluate
from core.procurement_history import URLS,parse,money
from core.usability import latest,record
from core.rehydrate import reload_solver_models

KEY="procurement_mof_award"
RAW=("機關名稱,標案案號,標案名稱,決標日期,決標公告日期,決標/無法決標序號,預算金額,總決標金額,底價金額\n"
     "測試機關,A01,測試標案,2025/01/07,2025/01/09,001,1000,1200,\n").encode("utf-8-sig")

class ProcurementAwardTimelineTests(unittest.TestCase):
    def test_printed_procurement_date_requires_a_valid_optional_time_suffix(self):
        from core.procurement_history import day
        for good in ("20261217","115/12/17","2026-12-17T11:05:20+08:00","115/12/17 09:30"):
            with self.subTest(good=good):self.assertEqual(day(good),"2026-12-17")
        for bad in ("20261217Tgarbage","2026/12-17","20261217 25:04:00","20261217 09:03 fake",
                    "2026-02-30T00:00:00","2026-12-17T01:02:03+99:99","2026-12-17T01:02:03+08:99"):
            with self.subTest(bad=bad):self.assertIsNone(day(bad))

    def test_money_requires_real_grouping_and_no_rounding(self):
        self.assertEqual(money("１２,０００.０"),12000)
        for x in ["1,00","12,00,000","1,,000","1,000.01","$1000","未公開"]:
            self.assertIsNone(money(x),x)
    def test_availability_and_same_identity_conflicts(self):
        r={**parse(RAW,KEY)[0],"evidence_id":"fixture-1"}
        self.assertEqual(eligible_award_observations([r],"2025-01-08"),([],{"published_after_cutoff":1}))
        self.assertEqual(eligible_award_observations([{**r,"publication_date":None}],"2025-01-09"),
                         ([],{"missing_publication_date":1}))
        self.assertEqual(eligible_award_observations([{**r,"publication_date":"2025-01-06"}],"2025-01-09"),
                         ([],{"publication_before_award":1}))
        self.assertEqual(eligible_award_observations([r,{**r,"budget_twd":700}],"2025-01-09"),([],{"ambiguous":2}))
        a,exc=eligible_award_observations([r,{**r,"evidence_id":"fixture-2"}],"2025-01-09")
        self.assertEqual(exc,{})
        self.assertEqual(len(a),1)
        self.assertEqual(a[0]["refs"],["fixture-1","fixture-2"])
        self.assertIsNone(a[0]["reserve"])
    def test_reindex_same_snapshot_and_verify_models(self):
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"work.db");source(c,KEY,URLS[KEY],"procurement")
            h=digest(RAW);legacy,_=document(c,KEY,"snapshot",h,h)
            section(c,legacy,"0",canonical({"budget_twd":1000,"award_twd":1200}))
            self.assertEqual(index(c,KEY,RAW,h)["rows"],1)
            self.assertNotEqual(latest(c,KEY),legacy)
            self.assertEqual(c.execute("SELECT raw_sha256 FROM documents WHERE id=?",(latest(c,KEY),)).fetchone(),(h,))
            doc=latest(c,KEY)
            sid,locator,text=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchone()
            r={**parse(RAW,KEY)[0],"evidence_id":evidence(c,doc,locator,text,sid)}
            early=evaluate(c,"tests-early",[r],"2025-01-08",record)
            self.assertEqual(early["status"],"NO_MODEL")
            out=evaluate(c,"tests",[r],"2025-01-09",record)
            self.assertEqual(out["award_vs_budget"],{"below":0,"equal":0,"above":1})
            self.assertEqual(out["publication_lag_days"],{"min":2,"max":2})
            self.assertEqual(out["publication_lag_median_days"],"2")
            self.assertEqual(out["award_to_budget_ratio"],{"min":"6/5","median":"6/5","max":"6/5"})
            self.assertEqual(out["unknown_reserve_price"],1)
            self.assertEqual([k["status"] for k in out["checks"]],["SAT","UNSAT","UNSAT"])
            self.assertEqual(reload_solver_models(c,"tests")["reloaded"],3)
            check(c)

    def test_primary_history_cannot_read_unpublished_award(self):
        from core.procurement_history import evaluate as full_history
        from core.decision import compile_ir
        import json
        import z3
        from datetime import date
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"work.db");source(c,KEY,URLS[KEY],"procurement")
            report={KEY:index(c,KEY,RAW,digest(RAW))}
            before=full_history(c,"before",report,latest,record,as_of="2025-01-08")
            self.assertEqual((before["status"],before["historical_awards_modeled"],before["checks"]),("INVENTORY_ONLY",0,[]))
            self.assertEqual(before["historical_awards_excluded"],{"published_after_cutoff":1})
            after=full_history(c,"after",report,latest,record,as_of="2025-01-09")
            self.assertEqual((after["status"],after["historical_awards_modeled"]),("DIAGNOSTIC_Z3",1))
            [row]=c.execute("SELECT payload FROM decision_ir WHERE run_id='after'").fetchall()
            env,terms,_=compile_ir(json.loads(row[0]))
            s=z3.Solver()
            s.add(*terms,env["publication_day"]<=date(2025,1,8).toordinal())
            self.assertEqual(s.check(),z3.unsat)
            self.assertEqual(reload_solver_models(c,"after")["reloaded"],5)
            check(c)

    def test_amount_only_history_does_not_treat_missing_budget_as_zero(self):
        r={**parse(RAW,KEY)[0],"budget_twd":None,"evidence_id":"fixture"}
        self.assertEqual(eligible_award_observations([r],"2025-01-09"),([] ,{"missing_amounts":1}))
        [award],exc=eligible_award_observations([r],"2025-01-09",require_budget=False)
        self.assertIsNone(award["budget"])
        self.assertEqual((award["award"],exc),(1200,{}))

    def test_joined_gpa_rows_keep_both_evidence_refs_and_require_a_publication_date(self):
        import json
        from core.procurement_history import evaluate as full_history
        tender="procurement_gpa_tender";award="procurement_gpa_award"
        identity={"機關名稱":"測試機關","標案案號":"G01","標案名稱":"測試採購"}
        td=json.dumps([{**identity,"截標日期":"114/01/06"}]).encode()
        def raw(day):
            return json.dumps([{**identity,"決標日期":"114/01/07","決標公告日期":day,
                "決標/無法決標序號":"001","總決標金額(元)":"1,200"}]).encode()
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"work.db")
            for key in (tender,award):source(c,key,URLS[key],"procurement")
            report={tender:index(c,tender,td,digest(td)),award:index(c,award,raw(""),digest(raw("")))}
            result=full_history(c,"unknown",report,latest,record,as_of="2025-01-09")
            self.assertEqual((result["exact_tender_award_joins"],result["historical_awards_modeled"]),(1,0))
            self.assertEqual(result["historical_awards_excluded"],{"missing_publication_date":1})
            dated=raw("114/01/08")
            report[award]=index(c,award,dated,digest(dated))
            result=full_history(c,"after",report,latest,record,as_of="2025-01-09")
            self.assertEqual(result["historical_awards_modeled"],1)
            self.assertTrue(all(len(r["evidence"])==2 and not r["executable_profit"] for r in result["checks"]))

    def test_future_revision_does_not_change_the_earlier_snapshot(self):
        r={**parse(RAW,KEY)[0],"evidence_id":"earlier"}
        later={**r,"publication_date":"2025-01-10","award_twd":1150,
               "evidence_id":"later","related_evidence":["later-tender"]}
        [original],excluded=eligible_award_observations([r,later],"2025-01-09")
        self.assertEqual((original["award"],original["refs"],excluded),
                         (1200,["earlier"],{"published_after_cutoff":1}))
        self.assertEqual(eligible_award_observations([r,later],"2025-01-10"),([],{"ambiguous":2}))
        self.assertEqual(eligible_award_observations([r,{**later,"publication_date":None}],"2025-01-09"),
                         ([],{"ambiguous":2}))

    def test_altered_archived_amount_cannot_reach_solver(self):
        from core.procurement_history import evaluate as full_history
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"work.db");source(c,KEY,URLS[KEY],"procurement")
            report={KEY:index(c,KEY,RAW,digest(RAW))}
            result=full_history(c,"intact",report,latest,record,as_of="2025-01-09")
            self.assertEqual(result["historical_awards_modeled"],1)
            original=parse(RAW,KEY)[0]
            c.execute("UPDATE document_sections SET text=? WHERE document_id=?",
                      (canonical({**original,"award_twd":12000}),latest(c,KEY)))
            invalid=full_history(c,"tampered",report,latest,record,as_of="2025-01-09")
            self.assertEqual((invalid["historical_awards_modeled"],invalid["checks"]),(0,[]))
            self.assertEqual(invalid["unverified_archives"],[KEY])

    def test_award_title_or_date_revision_cannot_create_a_second_award(self):
        r={**parse(RAW,KEY)[0],"evidence_id":"original"}
        edited={**r,"title":"更正標案名稱","award_date":"2025-01-08",
                "publication_date":"2025-01-10","evidence_id":"revision"}
        earlier,_=eligible_award_observations([r,edited],"2025-01-09")
        self.assertEqual([x["refs"] for x in earlier],[["original"]])
        self.assertEqual(eligible_award_observations([r,edited],"2025-01-10"),([] ,{"ambiguous":2}))
        separate,excluded=eligible_award_observations([r,{**edited,"award_sequence":"002"}],"2025-01-10")
        self.assertEqual((len(separate),excluded),(2,{}))

    def test_csv_and_json_reject_ambiguous_columns_without_dropping_official_trailing_separator(self):
        import json
        header,row=RAW.decode("utf-8-sig").splitlines()
        self.assertEqual(parse((header+"\n"+row+",\n").encode(),KEY),parse(RAW,KEY))
        for raw in (header+", 總決標金額\n"+row+",1\n",header+"\n"+row+",1000000\n",header+"\n"+row.rsplit(",",2)[0]+"\n"):
            with self.assertRaises(ValueError):
                parse(raw.encode(),KEY)
        gpa="procurement_gpa_award"
        record=json.loads('{"機關名稱":"測試","標案案號":"01","標案名稱":"測試","決標日期":"2025/01/07","總決標金額":"1,200"}')
        equivalent={**record,"總決標金額（元）":"1200.0"}
        self.assertEqual(parse(json.dumps([equivalent],ensure_ascii=False).encode(),gpa)[0]["award_twd"],1200)
        self.assertEqual(parse(json.dumps([{**equivalent,"總決標金額（元）":""}],ensure_ascii=False).encode(),gpa)[0]["award_twd"],1200)
        for bad in (99,"invalid"):
            with self.assertRaisesRegex(ValueError,"conflicting award"):
                parse(json.dumps([{**equivalent,"總決標金額（元）":bad}],ensure_ascii=False).encode(),gpa)
        encoded=json.dumps(equivalent,ensure_ascii=False)
        with self.assertRaisesRegex(ValueError,"ambiguous procurement field"):
            parse(("["+encoded[:-1]+'," 總決標金額(元)":"450000"}]').encode(),gpa)
        with self.assertRaisesRegex(ValueError,"ambiguous procurement field"):
            parse(("["+encoded[:-1]+',"總決標金額":"450000"}]').encode(),gpa)

    def test_read_only_award_lookup_uses_physical_source_and_publication(self):
        from core.procurement_history import lookup_mof_award
        from core.query import readonly
        header,entry=RAW.decode("utf-8-sig").splitlines()
        changed=entry.replace("測試標案",'"跨行標案\n續"')
        later=entry.replace("2025/01/09","2025/01/10").replace(",1200,",",1300,")
        raw=(header+"\n\n"+changed+"\n"+later+"\n").encode("utf-8-sig")
        self.assertEqual([r["source_locator"] for r in parse(raw,KEY)],["csv:lines:3-4","csv:lines:5-5"])
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"source.sqlite"
            h=digest(raw)
            with connect(path) as c:
                source(c,KEY,URLS[KEY],"procurement")
                index(c,KEY,raw,h)
                later_doc=latest(c,KEY)
                newer=raw.replace(b",1300,",b",1400,")
                index(c,KEY,newer,digest(newer))
            with readonly(path) as c:
                find=lambda dt,sequence="001":lookup_mof_award(c,h,"測試機關","A01",sequence,dt)
                self.assertEqual(find("2025-01-08"),{"status":"NO_PUBLIC_OBSERVATION"})
                result=find("2025-01-09")
                self.assertEqual(result["status"],"VERIFIED_HISTORICAL_OBSERVATION")
                self.assertEqual((result["published_award_twd"],result["notice_lag_days"],result["published_reserve_twd"]),(1200,2,None))
                self.assertEqual(result["provenance"]["rows"][0]["locator"],"csv:lines:3-4")
                self.assertEqual(find("2025-01-10"),{"status":"AMBIGUOUS_OBSERVATION"})
                self.assertEqual(find("2025-01-09","002"),{"status":"NO_PUBLIC_OBSERVATION"})
                self.assertEqual(find("2099-01-09"),{"status":"CUTOFF_AFTER_SNAPSHOT"})
            with connect(path) as c:
                c.execute("UPDATE document_sections SET locator='csv:lines:300-301' WHERE document_id=? AND locator='csv:lines:3-4'",(later_doc,))
            with readonly(path) as c:
                self.assertEqual(lookup_mof_award(c,h,"測試機關","A01","001","2025-01-09"),{"status":"SNAPSHOT_UNAVAILABLE"})

    def test_procurement_rejects_unmatched_raw_hash(self):
        with connect(":memory:") as c:
            source(c,KEY,URLS[KEY],"procurement")
            with self.assertRaisesRegex(ValueError,"raw identity mismatch"):
                index(c,KEY,RAW,"0"*64)

    def test_gpa_archive_retains_source_index_after_skipped_rows(self):
        import json
        from core.procurement_history import verified_archive
        key="procurement_gpa_tender"
        valid={"機關名稱":"測試機關","標案案號":"A01","標案名稱":"測試標案","截標日期":"114/01/06"}
        raw=json.dumps({"data":[{},valid,None,{**valid,"標案案號":"A02"}]}).encode()
        h=digest(raw)
        with connect(":memory:") as c:
            source(c,key,URLS[key],"procurement")
            receipt=index(c,key,raw,h)
            archive=verified_archive(c,key,latest(c,key),h,receipt["rows"],current=True)
            self.assertEqual([(loc,item["case"]) for _,loc,_,item in archive],[("json:index:1","A01"),("json:index:3","A02")])

    def test_incomplete_mof_revision_is_not_discarded_before_ambiguity_check(self):
        from core.procurement_history import lookup_mof_award, evaluate as full_history
        header,entry=RAW.decode("utf-8-sig").splitlines()
        for date_text,amount in (("2025/01/07","未公開"),("2025/01/99","1300")):
            with self.subTest(date=date_text,amount=amount), connect(":memory:") as c:
                source(c,KEY,URLS[KEY],"procurement")
                later=entry.replace("2025/01/09","2025/01/10").replace("2025/01/07",date_text).replace(",1200,",f",{amount},")
                raw=(header+"\n"+entry+"\n"+later+"\n").encode("utf-8-sig");h=digest(raw)
                report={KEY:index(c,KEY,raw,h)}
                def find(day):return lookup_mof_award(c,h,"測試機關","A01","001",day)
                self.assertEqual(find("2025-01-09")["published_award_twd"],1200)
                self.assertEqual(find("2025-01-10"),{"status":"AMBIGUOUS_OBSERVATION"})
                self.assertEqual(report[KEY]["rows"],2)
                out=full_history(c,"withheld",report,latest,record,as_of="2025-01-10")
                self.assertEqual((out["historical_awards_modeled"],out["checks"]), (0,[]))
                self.assertEqual(out["historical_awards_excluded"],{"ambiguous":2})


    def test_failed_amount_proof_withholds_comparison_buckets(self):
        r={**parse(RAW,KEY)[0],"evidence_id":"fixture"}
        with connect(":memory:") as c:
            def refuse_amount_proof(*args):
                return {"matched":not args[3].endswith(":mixed_budget_and_award")}
            out=evaluate(c,"failed",[r],"2025-01-09",refuse_amount_proof)
            self.assertEqual(out["status"],"FAILED")
            self.assertEqual(out["records"],1)
            self.assertIsNone(out["award_vs_budget"])
            self.assertIsNone(out["award_to_budget_ratio"])
            self.assertIsNone(out["publication_lag_days"])


    def test_timeline_proof_failure_propagates_to_history_status(self):
        from core.procurement_history import evaluate as full_history
        with connect(":memory:") as c:
            source(c,KEY,URLS[KEY],"procurement")
            report={KEY:index(c,KEY,RAW,digest(RAW))}
            def failing_record(c,run,domain,name,solver,expected,evidence,scope):
                check=record(c,run,domain,name,solver,expected,evidence,scope)
                return {**check,"matched":False} if name.endswith(":before_publication") else check
            failed=full_history(c,"failed-timeline",report,latest,failing_record,as_of="2025-01-09")
            self.assertTrue(all(row["matched"] for row in failed["checks"]))
            self.assertEqual(failed["mof_publication_timeline"]["status"],"FAILED")
            self.assertIsNone(failed["mof_publication_timeline"]["award_vs_budget"])
            self.assertEqual(failed["status"],"FAILED")
            ok=full_history(c,"valid-timeline",report,latest,record,as_of="2025-01-09")
            self.assertEqual(ok["status"],"DIAGNOSTIC_Z3")

    def test_lag_buckets_honor_boundary_and_hide_failed_results(self):
        from datetime import date,timedelta
        seed={**parse(RAW,KEY)[0],"evidence_id":"fixture"}
        adjudicated=date(2025,1,7)
        rows=[{**seed,"case":str(i),"publication_date":str(adjudicated+timedelta(days=d))}
              for i,d in enumerate((0,1,7,8,30,31,32))]
        with connect(":memory:") as c:
            source(c,KEY,URLS[KEY],"procurement")
            doc,_=document(c,KEY,"lag-fixture",rows,digest(rows))
            for i,row in enumerate(rows):
                loc="fixture:"+str(i);body=canonical({k:v for k,v in row.items() if k!="evidence_id"})
                sid=section(c,doc,loc,body);row["evidence_id"]=evidence(c,doc,loc,body,sid)
            ok=evaluate(c,"lag",rows,"2025-02-07",record)
            self.assertEqual(ok["publication_lag_distribution"],
                             {"same_day":1,"1_to_7_days":2,"8_to_30_days":2,"31_days_or_more":1})
            self.assertEqual(ok["excluded"],{"published_after_cutoff":1})
            def broken(*args):
                outcome=record(*args)
                return {**outcome,"matched":False} if args[3].endswith("mixed_budget_and_award") else outcome
            bad=evaluate(c,"bad",rows,"2025-02-07",broken)
            self.assertIsNone(bad["publication_lag_distribution"])

    def test_archived_monthly_summary_groups_publications_and_keeps_unique_evidence(self):
        from core.procurement_history import lookup_mof_publication_summary
        from unittest.mock import patch
        text=RAW.decode("utf-8-sig").splitlines()
        another="測試機關,A02,跨月標案,2025/01/20,2025/02/01,001,,500,"
        # A01 exact duplicate is a single sequence. A03 conflicting known revisions
        # must not be added; a different agency's plus a future row must not leak.
        raw=("\n".join([*text,text[1],another,
                       "測試機關,A03,衝突,2025/01/20,2025/02/01,001,,300,",
                       "測試機關,A03,衝突,2025/01/20,2025/02/02,001,,310,",
                       "其他機關,A04,其他,2025/01/21,2025/01/25,001,,700,",
                       "測試機關,A05,未來,2025/02/02,2025/03/01,001,,900,"])+"\n").encode("utf-8-sig")
        with connect(":memory:") as c:
            source(c,KEY,URLS[KEY],"procurement")
            r=index(c,KEY,raw,digest(raw))
            def lookup(as_of="2025-02-02",agency="測試機關"):
                return lookup_mof_publication_summary(c,r["raw_sha256"],agency,as_of)
            before=c.total_changes
            out=lookup()
            self.assertEqual((out["status"],out["published_award_twd"],out["record_count"]),
                             ("VERIFIED_ARCHIVED_PUBLICATION_SUMMARY",1700,2))
            self.assertEqual([(m["month"],m["published_award_twd"],m["record_count"])
                              for m in out["months"]],[("2025-01",1200,1),("2025-02",500,1)])
            self.assertEqual([r["locator"] for r in out["months"][0]["records"][0]["rows"]],
                             ["csv:lines:2-2","csv:lines:3-3"])
            self.assertEqual(out["excluded"],{"ambiguous":2,"published_after_cutoff":1})
            self.assertEqual(lookup("2025-01-08")["record_count"],0)
            self.assertEqual(lookup(agency="測試")["status"],"AGENCY_NOT_IN_ARCHIVE")
            self.assertEqual(c.total_changes,before)
            from core.procurement_history import mof_publication_month_model
            def failing_proof(entries,months,cutoff,count,total):
                shifted=[{**months[0],"published_award_twd":months[0]["published_award_twd"]+1},*months[1:]]
                return mof_publication_month_model(entries,shifted,cutoff,count,total)
            with patch("core.procurement_history.mof_publication_month_model",side_effect=failing_proof):
                self.assertEqual(lookup(),{"status":"UNVERIFIED_PUBLICATION_SUMMARY"})
            c.execute("UPDATE documents SET fetched_at='2025-02-02T23:00:00+08:00' WHERE id=?",(out["provenance"]["document_id"],))
            self.assertEqual(lookup("2025-02-03")["status"],"CUTOFF_AFTER_SNAPSHOT")
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=?",(out["provenance"]["document_id"],))
            self.assertEqual(lookup()["status"],"SNAPSHOT_UNAVAILABLE")
