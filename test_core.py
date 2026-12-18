import tempfile, unittest
from pathlib import Path
from fractions import Fraction as F
from core.db import connect,source,document,section,evidence,counts,check
from core.ir import Rule,solve,replay
from core.policy import extract_refund,test_fragment

class StoreTests(unittest.TestCase):
    def test_schema_version_restore(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"lab.sqlite"
            c=connect(p);source(c,"test","https://example.org","test")
            a,new=document(c,"test","law",{"x":1},"h")
            self.assertTrue(new)
            sid=section(c,a,"art1","text");evidence(c,a,"art1","text",sid)
            self.assertEqual(document(c,"test","law",{"x":1},"h"),(a,False))
            c.commit();c.close()
            c=connect(p);b,new=document(c,"test","law",{"x":2},"h2")
            self.assertTrue(new);self.assertNotEqual(a,b)
            self.assertEqual(counts(c)["documents"],2)
            self.assertEqual(c.execute("SELECT count(*) FROM documents WHERE system_to IS NULL").fetchone()[0],1)
            back,new=document(c,"test","law",{"x":1},"h")
            self.assertTrue(new);self.assertNotEqual(back,a)
            self.assertEqual(document(c,"test","law",{"x":1},"h"),(back,False))
            check(c);c.close()

def r(id,src,dst,rate,**kw):
    return Rule(id,{src:F(1)},{dst:F(rate)},F(1),F(100),kw.pop("uses",1),"synthetic",kw.pop("eligibility","TRUE"),kw.pop("costs_known",True),**kw)

class SolverTests(unittest.TestCase):
    def test_hidden_routes(self):
        for i in range(100):
            # Positive and nonpositive worlds, distractor and arbitrary ordering.
            rules=[r("a","cash","token",2),r("b","token","cash",F(3,4) if i%2==0 else F(1,2)),r("c","cash","junk",1)]
            rules=rules[i%3:]+rules[:i%3]
            result=solve(rules,{"cash":10},"cash",3)
            self.assertEqual(result["status"],"SAT" if i%2==0 else "UNSAT")
            if i%2==0:self.assertEqual(result["replay"],"MATCH")
    def test_unknown_and_shared_limit(self):
        rules=[r("a","cash","token",2,group="first"),r("b","token","cash",1,group="first")]
        self.assertEqual(solve(rules,{"cash":10},"cash",2)["status"],"UNSAT")
        rules=[r("a","cash","token",2,eligibility="UNKNOWN"),r("b","token","cash",1)]
        self.assertEqual(solve(rules,{"cash":10},"cash",2)["status"],"UNSAT")
        self.assertEqual(solve(rules,{"cash":10},"cash",2,strict=False)["status"],"SAT")
    def test_multi_input(self):
        rules=[r("a","cash","token",2),r("b","cash","other",1),Rule("c",{"token":F(2),"other":F(1)},{"cash":F(4)},F(1),F(10),1,"synthetic","TRUE",True)]
        self.assertEqual(solve(rules,{"cash":10},"cash",3)["status"],"SAT")
    def test_replay_rejects(self):
        a=r("a","cash","token",2)
        with self.assertRaises(ValueError):replay({"a":a},{"cash":10},[("a",11)])
class PolicyTests(unittest.TestCase):
    def test_evidence_and_cap(self):
        text="非供銷售，未退貨或換貨，每臺減徵稅額以新臺幣二千元為限"
        rule=extract_refund(text)
        self.assertEqual(rule["status"],"UNKNOWN")
        self.assertTrue(all(text[s["start"]:s["end"]]==s["text"] for s in rule["evidence_spans"]))
        self.assertEqual(set(test_fragment(rule).values()),{"UNSAT"})
        self.assertIsNone(extract_refund("每臺減徵稅額以新臺幣二千元為限"))
class LotteryTests(unittest.TestCase):
    def test_isolated_tables(self):
        from core.lottery import parse
        raw=("<p>遊 戲 今彩539 期 別 第 123 期 本期銷售總額 新臺幣 10,000 本期獎金分配 獎項 對中獎號數 每注中獎獎金 中獎注數 頭獎 5個 800 1 貳獎 任4個 20 3 參獎 任3個 3 10 肆獎 任2個 1 50 註：</p>"
             "<p>遊 戲 3星彩 期 別 第 123 期 本期銷售總額 新臺幣 20,000 本期獎金分配 獎項 中獎方式 單注中獎獎金 中獎注數 壹獎 三位數 659 100 1 貳獎 X59 20 3 參獎 XX9 1 6 註：</p>").encode()
        result=parse(raw)
        self.assertEqual(result["status"],"PARTIAL")
        self.assertEqual([x["awarded_before_tax"] for x in result["observations"]],[940,166])
class UsabilityTests(unittest.TestCase):
    def test_crop_header_and_exact_values(self):
        from core.usability import crop_parse,crop_values
        html="<table><tr><th>交易日期</th><th>作物代號</th><th>市場代號</th><th>平均價(元_公斤)</th><th>交易量(公斤)</th></tr><tr><td>115.12.09</td><td>A</td><td>M</td><td>12.50</td><td>1,000</td></tr></table>"
        rows=crop_parse(html)
        self.assertEqual(crop_values(rows[0]),("115.12.09","A","M",F(25,2),F(1000)))
        with self.assertRaises(ValueError):crop_values({"交易日期":"115.12.09"})
    def test_corpus_rule_uses_source(self):
        from core.usability import corpus
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"a.sqlite");source(c,"law","https://example.org","law")
            doc,_=document(c,"law","invoice",{"x":1},"raw")
            sec=section(c,doc,"11","統一發票有下列各款情形之一，不適用本辦法給獎之規定：無金額，或金額載明為零或負數者。已註明作廢者。逾規定領獎期限未經領取獎金者。")
            c.execute("INSERT INTO laws VALUES(?,?,?,?,?,?,?)",("l","law","統一發票給獎辦法","https://example.org",doc,"2026","LISTED"))
            c.execute("INSERT INTO law_articles VALUES(?,?,?,?,?)",("a","l",doc,"第 11 條",sec))
            report=corpus(c,"test",True)
            self.assertEqual(report["invoice"]["status"],"PARTIAL_Z3")
            self.assertEqual([x["status"] for x in report["invoice"]["checks"]],["UNSAT","UNSAT","UNSAT","SAT"])
            self.assertEqual(corpus(c,"test",False)["invoice"]["status"],"FAILED")
            check(c);c.close()
class ReloadTests(unittest.TestCase):
    def test_saved_smt_reloads(self):
        import z3
        from core.usability import record
        from core.rehydrate import reload_solver_models
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"m.sqlite")
            s=z3.Solver();x=z3.Int("x");s.add(x>1,x<1)
            record(c,"unit","test","contradiction",s,"UNSAT",[],"synthetic")
            c.commit();c.close()
            c=connect(Path(d)/"m.sqlite")
            self.assertEqual(reload_solver_models(c,"unit")["reloaded"],1)
            c.close()
class BankTermsTests(unittest.TestCase):
    def test_explicit_partial_terms(self):
        from core.bank_adapter import parse_offer
        from datetime import date
        text="活動期間：2026/12/1~2026/12/31首次成功開戶且不限金額成功付款1次即可獲得新台幣300元現金回饋。不得與其他樂天國際銀行新戶活動併用。成功付款次數不包含「儲值」、「提領」"
        r=parse_offer(text,date(2026,12,15))
        self.assertEqual(r["status"],"PARTIAL")
        self.assertIsNone(r["cost"])
        self.assertTrue(all(text[x["start"]:x["end"]]==x["text"] for x in r["spans"].values()))
        self.assertEqual(parse_offer(text,date(2027,1,1))["status"],"EXPIRED_OR_FUTURE")
class FallbackSourcesTests(unittest.TestCase):
    def test_deposit_row(self):
        from core.fallback_sources import deposit_rows
        raw=b"<p>Quoted Date: 2026/12/15</p><table><tr><td>Demand Deposits</td><td>0.705</td></tr></table>"
        self.assertEqual(deposit_rows(raw)[0]["annual_rate"],"141/20000")
    def test_deposit_roc_and_duplicate_dates(self):
        from core.fallback_sources import deposit_rows
        raw="<p>掛牌日期：民國115年12月15日</p><p>掛牌時間：2026/12/15</p><table><tr><th>活期儲蓄存款利率</th><td>0.825</td></tr></table>".encode()
        self.assertEqual(deposit_rows(raw)[0]["quoted_date"],"2026-12-15")
        self.assertEqual(deposit_rows(raw)[0]["annual_rate"],"33/4000")
        with self.assertRaises(ValueError):deposit_rows(raw+"<p>掛牌日期：2026/12/14</p>".encode())
    def test_historical_crop(self):
        from core.fallback_sources import historical_crop
        raw=("<p>資料截至日 2026-11-08 農業部農產品交易行情 snapshot：sha256:"+"a"*64+"</p><table><tr><th>市場</th><th>原始代碼</th><th>原始名稱</th><th>平均價</th><th>交易量</th><th>狀態</th></tr><tr><td>台北二（104）</td><td>A1</td><td>香蕉</td><td>NT$ 42.70/kg</td><td>1,000 kg</td><td>有效</td></tr></table>").encode()
        r=historical_crop(raw)
        self.assertEqual(r[0]["交易日期"],"2026-11-08")
        self.assertEqual(r[0]["status"],"HISTORICAL_THIRD_PARTY")
class LegalNumericTests(unittest.TestCase):
    def test_number_and_source_bounds(self):
        from core.legal_numeric import cnint,extract_bounds
        self.assertEqual(cnint("二千四百萬元"[:-1]),24000000)
        self.assertEqual(cnint("一億二千三百四十五萬六千七百八十九"),123456789)
        self.assertEqual(cnint("１，２３４"),1234)
        for malformed in ("1,2", "1,,000", "１，２３", "1,2345", "一,百", "12三"):
            with self.subTest(malformed=malformed),self.assertRaises(ValueError):cnint(malformed)
        self.assertEqual(extract_bounds("補助以新臺幣1,2元為限。"),[])
        self.assertEqual(extract_bounds("補助以新臺幣１，２３４元為限。")[0]["limit"],1234)
        with self.assertRaises(ValueError):cnint("二三十")
        t="但每一代徵人每年以新臺幣二千四百萬元為限。其餘另定。"
        f=extract_bounds(t)[0]
        self.assertEqual(f["limit"],24000000)
        self.assertEqual(f["applicability"],"UNKNOWN")
        self.assertEqual(t[f["start"]:f["end"]],f["quote"])
        self.assertIn("每一代徵人",f["context"])
        self.assertEqual(extract_bounds("以新臺幣一千元購買。"),[])
    def test_guarded_facts_persist_and_reload(self):
        import json
        import z3
        from core.legal_numeric import store_caps,evaluate_caps
        from core.usability import record
        from core.rehydrate import reload_solver_models
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"x.sqlite");source(c,"law","https://example.org","law")
            doc,_=document(c,"law","l",{"x":1},"raw")
            sec=section(c,doc,"1","每年以新臺幣五萬元為限。")
            c.execute("INSERT INTO laws VALUES(?,?,?,?,?,?,?)",("l","law","sample","https://example.org",doc,"2026","LISTED"))
            c.execute("INSERT INTO law_articles VALUES(?,?,?,?,?)",("a","l",doc,"第 1 條",sec))
            self.assertEqual(store_caps(c,"x")["new"],1)
            self.assertEqual(store_caps(c,"x")["new"],0)
            x=evaluate_caps(c,"x",record)
            self.assertEqual(x["guarded_facts_loaded"],1)
            self.assertEqual(x["checks"][0]["status"],"UNSAT")
            self.assertEqual(reload_solver_models(c,"x")["reloaded"],1)
            # Identical legal text from another document must not authenticate this rule.
            foreign,_=document(c,"law","foreign",{"x":2},"raw")
            foreign_sec=section(c,foreign,"1","每年以新臺幣五萬元為限。")
            c.execute("UPDATE evidence SET section_id=?", (foreign_sec,))
            denied=evaluate_caps(c,"foreign",record)
            self.assertEqual((denied["status"],denied["rejected"],denied["checks"]),("FAILED",1,[]))
            c.execute("UPDATE evidence SET section_id=?,locator='第 99 條:0'", (sec,))
            denied=evaluate_caps(c,"wrong-locator",record)
            self.assertEqual((denied["status"],denied["rejected"]),("FAILED",1))

            # A preserved quote is not proof that the stored number is correct.
            ident,raw=c.execute("SELECT id,ir FROM rules WHERE kind='quantitative_cap_candidate'").fetchone()
            altered=json.loads(raw)
            altered["limit"]*=10
            c.execute("UPDATE rules SET ir=? WHERE id=?",(json.dumps(altered),ident))
            original_locator="第 1 條:"+str(altered["start"])
            c.execute("UPDATE evidence SET locator=?", (original_locator,))
            blocked=evaluate_caps(c,"altered",record)
            self.assertEqual((blocked["status"],blocked["rejected"],blocked["checks"]),("FAILED",1,[]))
            check(c);c.close()
    def test_tax_join_source(self):
        import json
        from core.corpus_reconciliation import reconcile
        from core.legal_numeric import tax_rule
        from core.pipeline import laws
        clause="公司發行之股票及表明股票權利之證書或憑證徵千分之"
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"x.sqlite");source(c,"law","https://example.org","law")
            for text,expected in ((clause+"三。",F(3,1000)),(clause+"三點五。",None),
                                  (clause+"三。"+clause+"四。",None),(clause+"一千。",None)):
                raw=json.dumps([{"LawPCode":"l","LawName":"證券交易稅條例","LawURL":"https://example.org",
                                 "LawArticles":[{"ArticleNo":"第 2 條","ArticleContent":text}]}],ensure_ascii=False).encode()
                from core.db import digest
                h=digest(raw)
                laws(c,"law",raw,h)
                self.assertIsNone(tax_rule(c))
                self.assertEqual(reconcile(c,h,"law",raw,h)["status"],"MATCH")
                result=tax_rule(c)
                self.assertEqual(result["rate"] if result else None,expected)
                if expected:
                    c.execute("UPDATE document_sections SET text=?",(clause+"七。",))
                    self.assertIsNone(tax_rule(c))
            c.close()

class CampaignTests(unittest.TestCase):
    def test_richart_requires_scope(self):
        from core.campaign import parse_richart
        from datetime import date
        self.assertEqual(parse_richart("最高5%現金回饋",date(2026,12,15))["status"],"FAILED")
    def test_richart_source_fields(self):
        from core.campaign import parse_richart
        from datetime import date
        t="本活動限18歲~26歲用戶，尚未申辦Richart數位存款帳戶並於活動期間開戶始符合活動資格。使用Richart Mastercard簽帳金融卡於LINE Pay綁定消費，始符合活動資格。加碼權益4.5%，每人每期加碼回饋上限300元。活動期間最高每人享最高600元現金回饋，每期回饋人數限量3,000名。本活動僅計算消費日於2026年11月1日至2027年1月15日，且商店請款入帳日於2027年1月31日前之消費。以消費金額乘以回饋比率，四捨五入計算至整數位。本活動各符合回饋資格名單依照台新銀行審核或公告為準。參加者於活動獎項發放前，需持台新銀行有效Richart Mastercard簽帳金融卡。參加者應保證所有填寫或提出之資料均為真實且正確。"
        r=parse_richart(t,date(2026,12,15))
        self.assertEqual(r["status"],"PARTIAL")
        self.assertEqual(r["rate"],"9/200")
        self.assertEqual(r["period_cap"],300)
        self.assertEqual(r["applicability"],"UNKNOWN")
        self.assertEqual(parse_richart(t,date(2027,2,1))["status"],"FAILED")
class FetchTests(unittest.TestCase):
    def test_retry_transient_not_refusal(self):
        from unittest.mock import patch
        from core.pipeline import fetch
        import requests
        r=requests.Response();r.status_code=503
        exc=requests.HTTPError(response=r)
        with patch("core.pipeline.fetch_once",side_effect=[exc,(b"ok","h")]) as f,patch("core.pipeline.time.sleep"):
            self.assertEqual(fetch("https://example.org"),(b"ok","h"))
            self.assertEqual(f.call_count,2)
        r=requests.Response();r.status_code=403
        with patch("core.pipeline.fetch_once",side_effect=requests.HTTPError(response=r)) as f:
            with self.assertRaises(requests.HTTPError):fetch("https://example.org")
            self.assertEqual(f.call_count,1)
class TemporalPlannerTests(unittest.TestCase):
    def action(self,id,src,dst,rate,**kw):
        from core.planner import Action,Limit
        return Action(id,kw.pop("domain","test"),("synthetic",),{src:F(1)},{dst:F(rate)},F(1),F(10),
          kw.pop("limit",Limit(id,1,F(10))),lot=F(1),closes=10,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True,**kw)
    def test_temporal_cross_domain(self):
        from core.planner import plan
        rules=[self.action("a","cash","asset",2,duration=2,domain="a"),self.action("b","asset","ticket",1,domain="b"),self.action("c","ticket","cash",1,domain="c",fixed_inputs={"cash":F(1)})]
        x=plan(rules,{"cash":10},"cash",3,4)
        self.assertEqual(x["status"],"SAT")
        self.assertEqual(x["replay"],"MATCH")
        self.assertGreaterEqual(x["trace"][1]["time"],x["trace"][0]["time"]+2)
        self.assertEqual(plan(rules,{"cash":10},"cash",3,1)["status"],"UNSAT")
    def test_saved_temporal_witness_rejects_coerced_days(self):
        from core.planner import plan,replay
        from core.verify import repeat
        from core.opportunity_verifier import cash_metrics
        rules=[self.action("a","cash","cash",2,duration=1)]
        initial={"cash":F(2)}
        valid=plan(rules,initial,"cash",1,2)
        self.assertEqual(valid["status"],"SAT")
        row=valid["trace"][0]
        self.assertEqual(cash_metrics(rules,initial,[row],"cash",2)["last_cash_settlement"],row["time"]+1)
        for bad_day in (0.5,-0.5,True,"0",None):
            with self.subTest(bad_day=bad_day):
                trace=[{**row,"time":bad_day}]
                with self.assertRaisesRegex(ValueError,"trace day"):
                    replay(rules,initial,trace,2,{})
                with self.assertRaisesRegex(ValueError,"trace day"):
                    cash_metrics(rules,initial,trace,"cash",2)
                self.assertEqual(repeat(rules,initial,"cash",trace,{},2,2)["status"],"INVALID_CYCLE_WINDOW")
        self.assertEqual(repeat(rules,initial,"cash",[row],{},2,2)["completed"],1)
        with self.assertRaisesRegex(ValueError,"time"):
            replay(rules,initial,[{**row,"time":2}],2,{})
    def test_zero_spend_noncash_goal_without_cash_account(self):
        import z3
        from core.planner import plan
        # A no-spend entitlement improvement uses only existing noncash rights.
        # Equal fixed input/output preserves the original right at closure.
        rules=[self.action("a","existing-right","redeemed-benefit",2,
                           duration=2,fixed_outputs={"existing-right":F(1)})]
        def solve(days, budget):
            return plan(rules,{"existing-right":1},"bank:TWD",1,days,
                        target=("redeemed-benefit",F(2)),max_spend=budget)
        self.assertEqual(solve(1,0)["status"],"UNSAT")
        answer=solve(2,0)
        self.assertEqual((answer["status"],answer["net"],answer["goal_delta"],answer["replay"]),
                         ("SAT","0","2","MATCH"))
        self.assertEqual(answer["objective"],"NONCASH_GOAL")
        self.assertIs(answer["executable"],False)
        reloaded=z3.Solver();reloaded.from_string(answer["model"])
        self.assertEqual(reloaded.check(),z3.sat)
        self.assertEqual(plan(rules,{"existing-right":1},"bank:TWD",1,2)["status"],"UNSAT")

    def test_guard_and_fixed_fee(self):
        from core.planner import plan,stress
        rules=[self.action("a","cash","asset",2,requires=("eligible",)),self.action("b","asset","cash",1)]
        self.assertEqual(plan(rules,{"cash":10},"cash",2,2)["status"],"NO_MODEL")
        x=plan(rules,{"cash":10},"cash",2,2,{"eligible":"TRUE"})
        self.assertEqual(x["status"],"SAT")
        self.assertEqual(stress(rules,{"cash":10},"cash",x["trace"],2,{"eligible":"TRUE"},{"lost":{"eligible":"FALSE"}})[0]["status"],"COUNTEREXAMPLE")
    def test_shared_and_repetition(self):
        from core.planner import plan,Limit,replay
        shared=Limit("once",1,F(10))
        rules=[self.action("a","cash","asset",2,shared_limits=(shared,)),self.action("b","asset","cash",1)]
        x=plan(rules,{"cash":10},"cash",2,2)
        self.assertEqual(x["status"],"SAT")
        balance,ledger=replay(rules,{"cash":10},x["trace"],2,{})
        self.assertEqual(plan(rules,balance,"cash",2,2,prior=ledger)["status"],"UNSAT")
    def test_period_and_obligation(self):
        from core.planner import plan,Action,Limit
        a=Action("a","a",("test",),{"cash":F(1)},{"cash":F(2),"debt":F(1)},F(1),F(1),Limit("a",1,F(1),1),closes=3,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True,obligation_resources=("debt",))
        self.assertEqual(plan([a],{"cash":2},"cash",2,3)["status"],"UNSAT")
class ReferenceTests(unittest.TestCase):
    def test_number(self):
        from core.references import article_key
        self.assertEqual(article_key("第 11-1 條"),"11-1")
        self.assertEqual(article_key("第十一條之一"),"11-1")
class BlindWorldTests(unittest.TestCase):
    def test_independent_oracle(self):
        from core.blind import run_cases
        x=run_cases(100)
        print("TEMPORAL_BLIND_RESULTS",x,flush=True)
        self.assertGreater(x["positive"],0)
        self.assertGreater(x["negative"],0)
        self.assertEqual(x["errors"],[])
class DiscoveryTests(unittest.TestCase):
    def test_official_source_policy(self):
        from core.discovery import official
        self.assertTrue(official("https://data.gov.tw/dataset/1"))
        self.assertFalse(official("https://data.gov.tw.evil.example/"))
        self.assertFalse(official("https://data.gov.tw@evil.example/"))
        self.assertFalse(official("http://data.gov.tw/"))
    def test_bank_chinese_table(self):
        from core.fallback_sources import deposit_rows
        t="<p>掛牌日期 ： 2026/12/15</p><table><tr><td>活期存款利率</td><td>0.705</td></tr><tr><td>活期儲蓄存款利率</td><td>0.825</td></tr></table>"
        x=deposit_rows(t.encode())
        self.assertEqual({r["kind"]:r["annual_rate"] for r in x},{"demand":"141/20000","savings":"33/4000"})
class VerificationTests(unittest.TestCase):
    def test_exact_optimum_and_qualification_counterexample(self):
        from core.planner import Action,Limit,plan
        from core.verify import maximize_cents,qualification_counterexample
        a=Action("a","test",("fixture",),{"cash":F(1)},{"cash":F(2)},F(1),F(3),Limit("a",1,F(3)),lot=F(1),closes=0,requires=("eligible",),reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True)
        r=maximize_cents([a],{"cash":10},"cash",1,0,{"eligible":"TRUE"})
        self.assertEqual(r["lower_gain"],"3")
        self.assertTrue(r["cent_optimal"])
        x=qualification_counterexample([a],r["best"]["trace"],{"eligible":"TRUE"},{"eligible"})
        self.assertEqual(x["status"],"SAT")
        self.assertFalse(x["counterexample"]["eligible"])
    def test_100_explicit_periods(self):
        from core.planner import Action,Limit
        from core.verify import repeat
        a=Action("a","test",("fixture",),{"cash":F(1)},{"cash":F(2)},F(1),F(1),Limit("a",1,F(1),1),lot=F(1),closes=99,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True)
        x=repeat([a],{"cash":10},"cash",[{"id":"a","time":0,"qty":"1"}],{},100,1)
        self.assertEqual(x["completed"],100)
        self.assertEqual(x["net"],"100")
        from dataclasses import replace
        b=replace(a,limit=Limit("a",1,F(1)))
        self.assertEqual(repeat([b],{"cash":10},"cash",[{"id":"a","time":0,"qty":"1"}],{},100,1)["completed"],1)
class SemanticsTests(unittest.TestCase):
    def test_three_value_and_explicit_exception(self):
        from core.semantics import evaluate,assess
        p={"id":"p","applies_to":["a"],"effect":"deny","when":{"op":"fact","name":"restricted"},
           "exceptions":[{"op":"fact","name":"exception"}],"reviewed":True,"evidence":["fixture"]}
        self.assertEqual(assess([p],"a",{"restricted":True})["status"],"UNKNOWN")
        self.assertEqual(assess([p],"a",{"restricted":True,"exception":False})["status"],"FALSE")
        self.assertEqual(assess([p],"a",{"restricted":True,"exception":True})["status"],"TRUE")
        self.assertEqual(evaluate({"op":"le","name":"amount","value":"1/3"},{"amount":"1/4"}),"TRUE")
    def test_missing_evidence_registration(self):
        from core.registry import register
        from core.action_store import init
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"x.sqlite");init(c)
            with self.assertRaises(ValueError):register(c,"fake",{"id":"fake"})
            c.close()
class PlannerPolicyTests(unittest.TestCase):
    def test_policy_guard_in_actual_solver(self):
        from core.planner import Action,Limit,plan
        a=Action("a","test",("fixture",),{"cash":F(1)},{"cash":F(2)},F(1),F(1),Limit("a",1,F(1)),lot=F(1),closes=0,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True)
        p={"id":"ban","applies_to":["a"],"effect":"deny","when":{"op":"fact","name":"restricted"},"exceptions":[{"op":"fact","name":"exception"}],"reviewed":True,"evidence":["fixture"]}
        self.assertEqual(plan([a],{"cash":2},"cash",1,0,policies=[p],policy_facts={"restricted":True})["status"],"NO_MODEL")
        self.assertEqual(plan([a],{"cash":2},"cash",1,0,policies=[p],policy_facts={"restricted":True,"exception":False})["status"],"NO_MODEL")
        self.assertEqual(plan([a],{"cash":2},"cash",1,0,policies=[p],policy_facts={"restricted":True,"exception":True})["status"],"SAT")
class SemanticQueueTests(unittest.TestCase):
    def test_exact_candidate_and_compiler(self):
        from core.semantic_queue import deterministic,validate,compile_candidate
        import z3
        t="每人每年不得超過新臺幣五萬元。"
        obj=next(deterministic(t));v=validate(obj,t)
        self.assertEqual(v["value"],"50000")
        a,g,p=compile_candidate(v,"fixture")
        s=z3.Solver();s.add(a,g,z3.Not(p));self.assertEqual(s.check(),z3.unsat)
        with self.assertRaises(ValueError):validate({**obj,"value":"50001"},t)
class FormulaGoalTests(unittest.TestCase):
    def test_round_cap_and_goal(self):
        from core.planner import Action,Limit,plan
        from core.formulas import calc,smt
        import z3
        f={"op":"min","args":[{"op":"const","value":"300"},{"op":"half_up","unit":"1","arg":{"op":"scale","factor":"9/200","arg":{"op":"qty"}}}]}
        self.assertEqual(calc(f,1000),45)
        self.assertEqual(calc(f,10000),300)
        a=Action("a","test",("fixture",),{"cash":F(1)},{"consumption":F(1)},F(1),F(10000),Limit("a",1,F(10000)),lot=F(1),closes=0,computed_outputs={"cash":f})
        r=plan([a],{"cash":10000},"cash",1,0,strict=False,target=("consumption",1000),max_spend=1000)
        self.assertEqual(r["status"],"SAT")
        self.assertEqual(r["objective"],"NONCASH_GOAL")
        self.assertEqual(r["replay"],"MATCH")
        self.assertEqual(plan([a],{"cash":10000},"cash",1,0,strict=False)["status"],"UNSAT")
class ReviewSchemaTests(unittest.TestCase):
    def test_missing_review_cannot_promote(self):
        from core.review import validate_review,resolve
        from core.action_store import init
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"review.sqlite");init(c)
            with self.assertRaises(ValueError):validate_review(c,{})
            self.assertEqual(resolve(c,[]),([],[],{}))
            c.close()
class DecisionIRTests(unittest.TestCase):
    def test_unknown_cost_changes_outcome(self):
        from core.decision import V,N,O,C,profit_ir,analyze
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"d.sqlite");source(c,"test","https://example.org","test")
            doc,_=document(c,"test","budget",{"budget":100},"hash")
            sec=section(c,doc,"1","100");ev=evidence(c,doc,"1","100",sec)
            ir=profit_ir(variables={"cost":"real"},constraints=[C(O("ge",V("cost"),N(0)),assumption="unknown cost")],
                objective=O("sub",N(100),V("cost")),evidence=[ev],scope="CONDITIONAL",missing=["actual cost"])
            r=analyze(c,"test","test","budget",ir)
            self.assertEqual(r["classification"],"INDETERMINATE")
            self.assertTrue(all(x["replay"]=="MATCH" for x in r["checks"]))
            c.close()
    def test_exact_distribution_and_unknown_rejection(self):
        from core.probability import evaluate
        r=evaluate([{"probability":"1/2","payout":"0","cost":"0","evidence":["fixture"]},{"probability":"1/2","payout":"2","cost":"0","evidence":["fixture"]}],1)
        self.assertEqual(r["expected_net"],"0")
        self.assertEqual(r["loss_probability"],"1/2")
        with self.assertRaises(ValueError):evaluate([{"probability":"1/2","payout":"2","cost":"0","evidence":["fixture"]}],1)
class ActionProposalTests(unittest.TestCase):
    def test_literal_and_source_scoped_exchange(self):
        from core.action_proposals import validate,resource
        text="甲點數100點可兌換乙點數50點。"
        p={"quote":text,"verb":"兌換","input":{"label":"甲點數","amount":"100","unit":"點"},"output":{"label":"乙點數","amount":"50","unit":"點"},"conditions":[],"exceptions":[]}
        self.assertEqual(validate(p,text)["status"],"UNKNOWN")
        self.assertNotEqual(resource("a",p["input"]),resource("b",p["input"]))
        with self.assertRaises(ValueError):validate({**p,"output":{**p["output"],"amount":"51"}},text)
    def test_public_source_guard(self):
        from core.public_sources import eligible
        self.assertTrue(eligible("https://www.esunbank.com.tw/terms"))
        self.assertFalse(eligible("https://www.esunbank.com.tw.evil.example/terms"))
        self.assertFalse(eligible("https://www.esunbank.com.tw/login"))
class CryptoActionTests(unittest.TestCase):
    def test_published_lot_and_minimum(self):
        from core.crypto_actions import size_rules
        lot,minimum=size_rules("max",{"base_unit_precision":4,"min_base_amount":"0.001","min_quote_amount":"10"},F(1000))
        self.assertEqual(lot,F(1,10000))
        self.assertEqual(minimum,F(1,100))
        with self.assertRaises(ValueError):size_rules("max",{},F(1))
class SemanticBatchTests(unittest.TestCase):
    def test_manifest_hash_and_segmentation(self):
        from core.semantic_batch import envelope,write,segment
        from core.db import digest
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"p.json";payload={"run":"fixture","slot":0,"items":[]}
            write(p,{"payload":payload,"sha256":digest(payload)})
            self.assertEqual(envelope(p)["payload"],payload)
            write(p,{"payload":payload,"sha256":"bad"})
            with self.assertRaises(ValueError):envelope(p)
        self.assertEqual("".join(segment("甲。乙；丙。")),"甲。乙；丙。")
class TransferAndCashMetricsTests(unittest.TestCase):
    def test_transfer_has_explicit_delay_and_fee(self):
        from core.transfers import payload
        from core.planner import Action,Limit
        from core.opportunity_verifier import cash_metrics
        p=payload(domain="test",source_resource="bank:TWD",destination_resource="wallet:TWD",minimum=100,maximum=1000,fixed_fee=30,proportional_fee=0,lot=1,duration=1,opens=0,closes=2,limit_id="x",limit_count=1,limit_volume=1000,evidence=["fixture"],conditions=["eligible"])
        self.assertEqual(p["fixed_inputs"],{"bank:TWD":"30"})
        self.assertEqual(p["duration"],1)
        a=Action("a","test",("fixture",),{"bank:TWD":F(1)},{"bank:TWD":F(2)},F(1),F(1),Limit("a",1,F(1)),duration=1,closes=1)
        x=cash_metrics([a],{"bank:TWD":10},[{"id":"a","time":0,"qty":"1"}],"bank:TWD",1)
        self.assertEqual(x["net"],"1")
        self.assertEqual(x["maximum_cash_draw"],"1")
        self.assertEqual(x["last_cash_settlement"],1)
class ChangeAndCapitalTests(unittest.TestCase):
    def test_change_ledger(self):
        from core.changes import snapshot,finish
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"db.sqlite")
            before=snapshot(c);source(c,"s","https://example.org","test")
            document(c,"s","a",{"v":1},"h")
            r=finish(c,"run",before)
            self.assertEqual(r["counts"],{"source_new":1,"document_new":1})
            self.assertEqual(finish(c,"run",before)["ledger_rows"],2)
            c.close()
    def test_minimum_capital(self):
        from core.planner import Action,Limit
        from core.verify import minimize_capital
        a=Action("a","test",("fixture",),{"TWD":F(2)},{"TWD":F(3)},F(1),F(1),Limit("a",1,F(1)),opens=0,closes=0)
        r=minimize_capital([a],"TWD",F(10),steps=1,horizon=0,strict=False)
        self.assertEqual(r["upper_capital"],"2")
        self.assertTrue(r["cent_optimal"])
class EvidenceSearchTests(unittest.TestCase):
    def test_cjk_index_current_source_only(self):
        from core.evidence_search import update_index,search
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"db.sqlite");source(c,"test","https://example.org","test")
            doc,_=document(c,"test","a",{"v":1},"h")
            sec=section(c,doc,"body","本活動的回饋上限為五百元。")
            self.assertEqual(update_index(c)["indexed_this_run"],1)
            self.assertEqual(update_index(c)["indexed_this_run"],0)
            self.assertEqual(search(c,"回饋上限")[0]["section_id"],sec)
            doc2,_=document(c,"test","a",{"v":2},"h2")
            section(c,doc2,"body","本活動已結束。")
            update_index(c)
            self.assertEqual(search(c,"回饋上限"),[])
            c.close()
class DatedDepositSourceTests(unittest.TestCase):
    def test_decoding_and_diagnostics(self):
        from core.deposit_source import parse,inspect,dated_url
        from datetime import date
        page="<html><head><title>臺灣銀行牌告利率</title></head><body><p>掛牌日期：2026/12/15</p><table><tr><th>活期存款利率</th><td>0.705</td></tr></table></body></html>"
        self.assertEqual(parse(page.encode("utf-8"))[0]["annual_rate"],"141/20000")
        self.assertEqual(parse(page.encode("cp950"))[0]["quoted_date"],"2026-12-15")
        self.assertTrue(inspect(page.encode("utf-8"))["has_quote_label"])
        self.assertEqual(dated_url(date(2026,12,15)),"https://rate.bot.com.tw/twd/2026-12-15?Lang=zh-TW")
class CurrentActionTests(unittest.TestCase):
    def test_current_action_rejects_stale_source(self):
        from core.action_store import init,action_is_current,load
        from core.domain_actions import save
        from core.db import source,document,section,evidence
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"current.sqlite");init(c)
            source(c,"fixture","https://example.org","test")
            doc,_=document(c,"fixture","a",{"v":1},"h")
            sec=section(c,doc,"body","sample")
            ev=evidence(c,doc,"body","sample",sec)
            aid=save(c,ev,"test",{"domain":"test","inputs":{"a":"1"},"outputs":{"b":"1"},"minimum":"1","maximum":"1","limit":{"id":"test","max_uses":1,"max_volume":"1"},"opens":0,"closes":0})
            action=load(c,[aid])[0]
            self.assertTrue(action_is_current(c,action))
            source(c,"fixture","https://example.org","test","FAILED")
            self.assertFalse(action_is_current(c,action))
            c.close()
class CrossDomainSearchTests(unittest.TestCase):
    def test_selected_actions_must_span_groups(self):
        from core.planner import Action,Limit,plan
        from core.verify import maximize_cents
        a=Action("a","d1",("fixture",),{"cash":F(1)},{"asset":F(2)},F(1),F(1),Limit("a",1,F(1)),lot=F(1),closes=0)
        b=Action("b","d2",("fixture",),{"asset":F(2)},{"cash":F(2)},F(1),F(1),Limit("b",1,F(1)),lot=F(1),closes=0)
        source_groups={"a":["host1","host2"],"b":["host3"]}
        r=plan([a,b],{"cash":10},"cash",2,0,strict=False,min_domains=2,min_sources=3,source_groups=source_groups)
        self.assertEqual(r["status"],"SAT")
        self.assertEqual(r["selected_domains"],["d1","d2"])
        self.assertEqual(r["selected_source_hosts"],["host1","host2","host3"])
        self.assertEqual(plan([a,b],{"cash":10},"cash",2,0,strict=False,min_domains=3)["status"],"NO_MODEL")
        x=maximize_cents([a,b],{"cash":10},"cash",2,0,strict=False,min_domains=2,min_sources=3,source_groups=source_groups)
        self.assertEqual(x["lower_gain"],"1")
        self.assertTrue(x["cent_optimal"])
class OfficialDataAdaptersTests(unittest.TestCase):
    def test_central_bank_standard_deposit_only(self):
        from core.official_finance import parse
        t="0資料日期,1金融機構代號,2金融機構名稱,4牌告利率名稱,8額度代碼,10生效日期,12固定利率(2位整數/3位小數),13機動利率(2位整數/3位小數)\n1151215,004,臺灣銀行,活期存款,00,1151201,,0.705\n1151215,004,臺灣銀行,活期存款,03,1151201,,0.900\n"
        r=parse(t.encode("utf-8-sig"))
        self.assertEqual(len(r),1)
        self.assertEqual(r[0]["annual_rate"],"141/20000")
        self.assertEqual(r[0]["quoted_date"],"2026-12-15")
    def test_official_tender_dates_and_budget(self):
        from core.official_procurement import rows_from
        rows=rows_from([{"案號":"x","計畫名稱":"測試","公告日期-起":"2026-12-14","公告日期-迄":"2026-12-20","本年度預計金額":"100,000"}])
        self.assertEqual(rows[0]["planned_amount_twd"],100000)
        with self.assertRaises(ValueError):rows_from([{"案號":"x","金額":100}])
class CommerceAdapterTests(unittest.TestCase):
    def test_same_product_instock_and_date(self):
        from core.commerce import ids_from_list,product_rows
        from datetime import date
        uid="20000000-0000-4000-8000-000000000001"
        url="https://bijia.tw/p/"+uid
        self.assertEqual(ids_from_list({"currency":"TWD","items":[{"id":uid,"productUrl":url}]}),[uid])
        a={"id":uid,"productUrl":url,"currency":"TWD","title":"fixture","stores":[
          {"store":"a","storeUrl":"https://a.example/item","price":100,"inStock":True,"dataDate":"2026-12-15"},
          {"store":"b","storeUrl":"https://b.example/item","price":150,"inStock":False,"dataDate":"2026-12-15"},
          {"store":"c","storeUrl":"https://c.example/item","price":200,"inStock":True,"dataDate":"2026-11-15"}]}
        r=product_rows(a,uid,date(2026,12,15))
        self.assertEqual(len(r),1)
        self.assertEqual(r[0]["price_twd"],100)
        self.assertEqual(product_rows({**a,"warning":"異常價格"},uid,date(2026,12,15)),[])
class WitnessDiagnosticsTests(unittest.TestCase):
    def test_policy_exception_counterexample(self):
        from core.robustness import guard_counterexample
        from core.planner import Action,Limit
        a=Action("a","d",("fixture",),{"cash":F(1)},{"cash":F(2)},F(1),F(1),Limit("a",1,F(1)),closes=0,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True)
        p={"id":"p","applies_to":["a"],"effect":"deny","when":{"op":"fact","name":"restricted"},"exceptions":[{"op":"fact","name":"exception"}],"reviewed":True,"evidence":["fixture"]}
        trace=[{"id":"a","time":0,"qty":"1"}]
        r=guard_counterexample([a],trace,{},[p])
        self.assertEqual(r["status"],"SAT")
        self.assertEqual(r["counterexample"]["rejected_actions"],["a"])
        self.assertEqual(guard_counterexample([a],trace,{},[p],{"exception":True})["status"],"UNSAT")
    def test_repeat_respects_policy_and_cycle_boundary(self):
        from core.verify import repeat
        from core.planner import Action,Limit
        a=Action("a","d",("fixture",),{"cash":F(1)},{"cash":F(2)},F(1),F(1),Limit("a",1,F(1),1),duration=1,closes=4,reviewed=True,costs_known=True,validity_known=True,exceptions_resolved=True)
        trace=[{"id":"a","time":1,"qty":"1"}]
        self.assertEqual(repeat([a],{"cash":F(10)},"cash",trace,{},2,1)["status"],"INVALID_CYCLE_WINDOW")
        p={"id":"p","applies_to":["a"],"effect":"deny","when":{"op":"fact","name":"restricted"},"reviewed":True,"evidence":["fixture"]}
        self.assertEqual(repeat([a],{"cash":F(10)},"cash",trace,{},2,2,[p],{"restricted":True})["completed"],0)
class RelaxationTests(unittest.TestCase):
    def test_negative_cycle_proved_by_relaxation(self):
        import z3
        from core.planner import Action,Limit,plan
        a=Action("a","d",("fixture",),{"cash":F(2)},{"asset":F(1)},F(1),F(10),Limit("a",1,F(10)),closes=0)
        b=Action("b","d",("fixture",),{"asset":F(1)},{"cash":F(1)},F(1),F(10),Limit("b",1,F(10)),closes=0)
        r=plan([a,b],{"cash":F(20)},"cash",6,0,strict=False)
        self.assertEqual(r["status"],"UNSAT")
        self.assertEqual(r["proof_method"],"AGGREGATE_LINEAR_RELAXATION")
        s=z3.Solver();s.from_string(r["model"]);self.assertEqual(s.check(),z3.unsat)
    def test_relaxation_never_claims_sat(self):
        from core.relaxation import prove_infeasible
        from core.planner import Action,Limit
        a=Action("a","d",("fixture",),{"cash":F(1)},{"cash":F(2)},F(1),F(1),Limit("a",1,F(1)),closes=0)
        self.assertIsNone(prove_infeasible([a],{"cash":F(10)},"cash",1,0,F(1,100)))
class SemanticInboxTests(unittest.TestCase):
    def test_idempotent_completed_batch(self):
        from core.semantic_batch import setup,ingest,write
        from core.db import digest
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"db.sqlite");setup(c)
            p=Path(d)/"batch";key="123-1"
            payload={"run":key,"slot":0,"items":[]}
            write(p/"input-0.json",{"payload":payload,"sha256":digest(payload)})
            result={"run":key,"slot":0,"input_hash":digest(payload),"extractor":"EMPTY_BATCH","rows":[]}
            write(p/"output-0.json",{"payload":result,"sha256":digest(result)})
            self.assertEqual(ingest(c,p,key,1)["status"],"BATCH_COMPLETE")
            self.assertTrue(ingest(c,p,key,1)["already_imported"])
            self.assertEqual(c.execute("SELECT count(*) FROM semantic_batch_imports").fetchone()[0],1)
            c.close()
class DailyResearchTraceTests(unittest.TestCase):
    def test_daily_provenance_tracks_input_versions_and_this_run_only(self):
        import json
        from unittest.mock import patch
        from core.daily_report import trace,write
        from core.action_store import init
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"db.sqlite")
            self.addCleanup(c.close)
            init(c)
            source(c,"official","https://example.org","test")
            before=trace(c,"r2",{})["data_version"]
            document(c,"official","r",{"x":1},"hash-1")
            active=trace(c,"r2",{})["data_version"]
            self.assertNotEqual(active,before)
            document(c,"official","r",{"x":2},"hash-2")
            c.executemany("INSERT INTO solver_results VALUES (?,?,?,?,?)",[
                ("prior","r1","SAT","","{}"),("now","r2","UNSAT","","{}")])
            report={"temporal_planner":{"action_count":2,"horizon":6},"bank":{"status":"FAILED","error":"ConnectTimeout"},
                    "bad":{"status":"FAILED","error":"https://example.org/?secret=hidden"}}
            c.execute("INSERT INTO opportunities VALUES (?,?,?,?,?,?)",("bounded","r2","VERIFIED_BOUNDED_MODEL","100","1","{}"))
            with patch.dict("os.environ",{"GITHUB_SHA":"tested-sha"}):
                emitted=write(c,"r2",report,d)
            from core.opportunity_verifier import summary
            self.assertEqual(summary(c,"r2")["confirmed_profit_count"],0)
            result=json.loads((Path(d)/"daily_research.json").read_text())
            data=result["provenance"]
            self.assertEqual(emitted["provenance"],data)
            self.assertEqual(result["verified_bounded_models"],1)
            self.assertEqual(result["confirmed_real_profit"],0)
            self.assertNotEqual(active,data["data_version"])
            self.assertEqual(trace(c,"r3",{})["data_version"],data["data_version"])
            self.assertEqual(data["active_source_documents"],1)
            self.assertEqual(data["current_run_solver_outcomes"],{"UNSAT":1})
            self.assertEqual(data["planner_scope"],{"action_count":2,"horizon":6})
            self.assertEqual(data["failed_sources"],{"bad":"FAILED","bank":"ConnectTimeout"})
            md=(Path(d)/"daily_research.md").read_text()
            for expected in ("tested-sha",data["data_version"],"ConnectTimeout",'"UNSAT":1'):
                self.assertIn(expected,md)
            self.assertNotIn("secret=hidden",md)
class LiteralAndRateTests(unittest.TestCase):
    def test_cbc_fixed_width_official_example(self):
        from core.official_finance import parse
        t="0資料日期,1金融機構代號,2金融機構名稱,4牌告利率名稱,8額度代碼,10生效日期,12固定利率(2位整數/3位小數),13機動利率(2位整數/3位小數)\n1151214,0040000,臺灣銀行,活期存款,00000,1130325,00000,00705\n"
        r=parse(t.encode("utf-8-sig"))
        self.assertEqual(len(r),1)
        self.assertEqual(r[0]["annual_rate"],"141/20000")
        self.assertEqual(r[0]["quoted_date"],"2026-12-14")
    def test_literal_proposals_not_permissions(self):
        from core.literal_rules import enumerate_candidates
        from core.semantic_queue import validate
        t="申請人不得轉讓點數。申請人應提出證明。申請人不得不繳費。"
        out=enumerate_candidates(t)
        self.assertEqual([x["effect"] for x in out],["deny","require"])
        self.assertTrue(all(validate(x,t)["status"]=="UNKNOWN" for x in out))
class LiteralBackfillTests(unittest.TestCase):
    def test_exchange_requires_literal_resources(self):
        from core.action_proposals import enumerate_exchanges
        out=list(enumerate_exchanges("甲點數100點可兌換乙點數50點。"))
        self.assertEqual(len(out),1)
        self.assertEqual(out[0]["output"]["amount"],"50")
        self.assertEqual(list(enumerate_exchanges("甲點數100點不得兌換乙點數50點。")),[])
        self.assertEqual(list(enumerate_exchanges("點數可兌換現金。")),[])
    def test_model_independent_backfill_is_incremental(self):
        from core.semantic_batch import setup
        from core.semantic_queue import enqueue,refresh_literal_scan
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"literal.sqlite");setup(c)
            source(c,"public:fixture","https://example.org","bank")
            doc,_=document(c,"public:fixture","a",{"v":1},"h")
            section(c,doc,"body","申請人不得轉讓點數。甲點數100點可兌換乙點數50點。")
            enqueue(c)
            r=refresh_literal_scan(c)
            self.assertEqual(r["new_rule_candidates"],1)
            self.assertEqual(r["new_exchange_candidates"],1)
            self.assertEqual(refresh_literal_scan(c)["scanned_sections"],0)
            c.close()
class OfficialProcurementCoverageTests(unittest.TestCase):
    def test_empty_window_not_reported_as_source_failure(self):
        from core.official_procurement import evaluate
        from core.usability import latest
        from core.pipeline import index
        from core.db import digest
        import json
        key="procurement_sme"
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"lab.sqlite");self.addCleanup(c.close)
            observed={key:{"status":"OBSERVED"}}
            self.assertEqual(evaluate(c,"r",observed,latest)["status"],"FAILED")
            source(c,key,"https://example.org","test")
            def item(code,start,end,budget):
                return {"案號":code,"計畫名稱":code,"公告日期-起":start,"公告日期-迄":end,"本年度預計金額":budget}
            rows=[item("expired","2000-01-01","2000-02-01","100"),item("future","2099-01-01","2099-02-01","200")]
            def reindex():
                raw=json.dumps(rows).encode()
                return {key:index(c,key,raw,digest(raw))}
            report=evaluate(c,"r",reindex(),latest,as_of="2026-12-16")
            self.assertEqual((report["status"],report["notices"],report["active_notices"],report["checks"]),("INVENTORY_ONLY",2,0,[]))
            self.assertEqual(evaluate(c,"r",{key:{"status":"FAILED"}},latest)["status"],"FAILED")
            rows.append(item("today",report["coverage_date"],report["coverage_date"],"300"))
            active=evaluate(c,"r",reindex(),latest,as_of="2026-12-16")
            self.assertEqual((active["status"],active["notices"],active["active_notices"]),("PARTIAL_Z3",3,1))
            self.assertTrue(active["checks"])
class ProcurementHistoryTests(unittest.TestCase):
    def test_exact_identity_date_and_no_ambiguous_join(self):
        import json
        from core.procurement_history import parse,exact_join
        base={"機關名稱":"測試機關","標案案號":"A1","標案名稱":"設備"}
        t=parse(json.dumps([{**base,"截標日期":"115/01/02"}]).encode(),"procurement_gpa_tender")
        a=parse(json.dumps([{**base,"決標日期":"115/01/05","總決標金額(元)":"1,000"}]).encode(),"procurement_gpa_award")
        self.assertEqual(len(exact_join(t,a)[0]),1)
        self.assertEqual(exact_join(t,a+a),([],1))
        self.assertEqual(exact_join(t,[{**a[0],"agency":"另一機關"}])[0],[])
        self.assertEqual(a[0]["award_twd"],1000)
    def test_unknown_money(self):
        from core.procurement_history import money,day
        self.assertIsNone(money("未公開"))
        self.assertEqual(day("115/01/05"),"2026-01-05")
class SourceBoundModelSelectionTests(unittest.TestCase):
    def test_exchange_selector_cannot_invent_payload(self):
        from core.local_semantic_model import Extractor
        from core.action_proposals import enumerate_exchanges
        model=Extractor.__new__(Extractor)
        model._choose_ab=lambda system,prompt:"A"
        text="甲點數100點可兌換乙點數50點。"
        self.assertEqual(model.extract_actions(text),list(enumerate_exchanges(text)))
        self.assertEqual(model.extract_actions("點數可兌換現金。"),[])
        model._choose_ab=lambda system,prompt:"B"
        self.assertEqual(model.extract_actions(text),[])
class CorpusReconciliationTests(unittest.TestCase):
    def test_snapshot_and_missing_article_detection(self):
        from core.pipeline import laws
        from core.corpus_reconciliation import reconcile,history
        from core.db import digest
        import json
        fixture=[{"LawName":"測試法","LawPCode":"T1","LawURL":"https://example.org/law","LawArticles":[{"ArticleNo":"第 1 條","ArticleContent":"第一條文字"},{"ArticleNo":"第 2 條","ArticleContent":"第二條文字"}]}]
        raw=json.dumps(fixture,ensure_ascii=False).encode()
        with tempfile.TemporaryDirectory() as d:
            c=connect(Path(d)/"laws.sqlite");source(c,"law","https://example.org","law")
            laws(c,"law",raw,digest(raw))
            r=reconcile(c,"run1","law",raw,digest(raw))
            self.assertEqual(r["status"],"MATCH")
            self.assertEqual(r["matched_articles"],2)
            lid=digest(["law","T1"])
            self.assertEqual(len(history(c,lid)),1)
            c.execute("DELETE FROM law_articles WHERE article_no='第 2 條'")
            r=reconcile(c,"run2","law",raw,digest(raw))
            self.assertEqual(r["status"],"MISMATCH")
            self.assertEqual(r["matched_articles"],1)
            self.assertEqual(r["issues"]["article_content_or_count_mismatch"],1)
            c.close()
class OperationsAuditTests(unittest.TestCase):
    def test_daily_sla_does_not_count_push_or_manual(self):
        from core.operations import compute
        from datetime import datetime,timezone,timedelta
        at=datetime(2026,12,15,12,tzinfo=timezone.utc)
        latest=datetime(2026,12,13,22,tzinfo=timezone.utc)
        def run(i,event="schedule",status="success"):
            return {"id":i+100,"event":event,"created_at":(latest-timedelta(days=i)+timedelta(minutes=5)).isoformat(),"status":"completed","conclusion":status}
        r=compute([run(i) for i in range(29)]+[run(29,"push")],at)
        self.assertEqual(r["successful_slots"],29)
        self.assertEqual(r["slots_with_actual_runs"],29)
        self.assertEqual(r["status"],"INCOMPLETE")
        self.assertEqual(compute([run(i) for i in range(30)],at)["status"],"PASS")
        self.assertEqual(compute([run(i,status="failure" if i<2 else "success") for i in range(30)],at)["status"],"INCOMPLETE")
if __name__=="__main__":unittest.main()
