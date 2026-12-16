from datetime import date
from unittest import TestCase
from core.campaign import parse_richart
from core.campaign_ir import build, conditional_inputs, evaluate, inspect
from core.db import connect, document, source, section, digest
from core.decision import compile_ir, O, V
from core.decision_replay import audit
from core.typed_rules import research_requirements, literal
from core.usability import partial_rule

TEXT = (
    "本活動限18歲至26歲用戶尚未申辦Richart數位存款帳戶始符合活動資格。"
    "使用Richart Mastercard簽帳金融卡於LINE Pay綁定消費始符合活動資格。"
    "加碼權益4.5%，每人每期加碼回饋上限300元。"
    "活動期間最高每人享最高600元現金回饋，每期回饋人數限量3,000名。"
    "消費日於2026年11月1日至2027年1月15日，且商店請款入帳日於2027年1月31日前。"
    "當期符合條件之消費金額合併後，以消費金額乘以回饋比率，四捨五入計算至整數位。"
    "本活動各符合回饋資格名單依照台新銀行審核或公告為準。"
    "參加者於活動獎項發放前，需持台新銀行有效RichartMastercard簽帳金融卡。"
    "參加者應保證所有填寫或提出之資料均為真實且正確。"
)


class CampaignTests(TestCase):
    def setUp(self):
        self.terms = parse_richart(TEXT, date(2026, 12, 16))
        self.ir = build(self.terms, "fixture")

    def test_aggregate_rounding_and_both_caps(self):
        for prior, spend, paid, expected in [
            (0, 10, 0, 0), (10, 10, 0, 1), (0, 100, 0, 5),
            (0, 6655, 0, 299), (0, 6656, 0, 300), (6656, 200, 0, 0),
            (0, 6656, 590, 10), (0, 1000, 600, 0)
        ]:
            self.assertEqual(evaluate(self.ir, conditional_inputs(prior, spend, paid)), expected)
        for args in [(-1, 10, 0), (0, 10, 601), (0, 10.0, 0)]:
            with self.assertRaises(ValueError):
                evaluate(self.ir, conditional_inputs(*args))

    def test_ambiguous_or_missing(self):
        for text in [TEXT + TEXT, TEXT.replace("合併後", "逐筆計算")]:
            with self.assertRaises(ValueError):
                build(parse_richart(text, date(2026, 12, 16)), "fixture")

    def test_typed_ast(self):
        for invalid in [literal(1, "TWD_CENT"), O("add", V("eligible"), V("spend")),
                        O("if", V("prior"), V("spend"), V("spend")),
                        O("min", V("spend"), literal(1, "day"))]:
            with self.assertRaises(ValueError):
                compile_ir(dict(self.ir, objective=invalid))

    def test_known_exclusion_cannot_be_relaxed(self):
        fixed = dict(prior=0, spend=1000, previous_periods_paid=0)
        for key, value in (("excluded", True), ("approved", False)):
            denied = research_requirements(self.ir, {**fixed, key: value})
            self.assertEqual(denied["status"], "NO_POSITIVE_MODEL")
        self.assertEqual(research_requirements(self.ir, fixed, budget=0)["status"], "UNKNOWN")
        self.assertEqual(evaluate(self.ir, dict(conditional_inputs(0, 100, 0), excluded=True)), 0)

    def test_minimum_alternative_not_all_facts(self):
        condition = O("or", V("approved"), O("and", V("eligible"), V("card_active")))
        ir = dict(self.ir, objective=O("if", condition, V("spend"), literal(0, "TWD")))
        facts = dict(prior=0, spend=1, previous_periods_paid=0)
        self.assertEqual(research_requirements(ir, facts)["assumptions"], {"approved": True})
        facts["approved"] = False
        self.assertEqual(research_requirements(ir, facts)["assumptions"],
                         {"eligible": True, "card_active": True})

    def test_reextract_and_replay(self):
        c = connect(":memory:")
        self.addCleanup(c.close)
        source(c, "bank_richart", "https://example.org", "bank")
        doc, _ = document(c, "bank_richart", "x", {}, digest(TEXT))
        sec = section(c, doc, "body", TEXT)
        ev = partial_rule(c, doc, sec, "body", "bank_consumption_bonus", self.terms, [])
        report = inspect(c, "run", self.terms, ev)
        self.assertEqual(report["threshold_twd"], 6656)
        self.assertEqual(report["classification"], "INDETERMINATE")
        self.assertEqual(len(report["research"]["assumptions"]), 9)
        self.assertEqual(audit(c, "run")["status"], "PASS")
        c.execute("UPDATE document_sections SET text=replace(text,'4.5%', '9%')")
        self.assertEqual(audit(c, "run")["status"], "FAILED")
