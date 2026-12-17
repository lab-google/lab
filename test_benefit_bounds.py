import unittest
from datetime import date

from core.db import connect, digest, source
from core.rehydrate import reload_solver_models
from core.usability import record
from lab import SOURCES

TIPS=("經費用罄將提前截止。發票日期：112/01/01～115/12/31"
      "申請期間：112/02/01～116/01/31。能源效率分級標示：1級。補助項目：冷氣、冰箱。"
      "每台補助金額：NT$3,000（冷氣機以室外機台數為依據）")
NOTICE=("補助購買期間：自112年1月1日起至115年12月31日止。"
        "受理申請期間：自112年2月1日起至116年1月31日止。補助經費即將用罄得公告提前截止。")


class BenefitBoundsTest(unittest.TestCase):
    def test_real_scope_never_adds_unverified_tax_or_accepts_disagreement(self):
        from core.benefit_bounds import subsidy_window,benefit_text_archive
        with connect(":memory:") as c:
            texts={"s05":TIPS,"s07":NOTICE}
            docs={}
            for k,text in texts.items():
                src="bank:"+k; url=SOURCES[k][1]
                source(c,src,url,"government")
                raw=('<meta charset="UTF-8"><p>'+text+'</p>').encode()
                doc,normalized=benefit_text_archive(c,k,raw,digest(raw))
                docs[k]=doc
                texts[k]=normalized
            out=subsidy_window(c,"energy",texts,docs,record,date(2026,12,17))
            self.assertEqual(out["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(out["published_per_device_ceiling_twd"],3000)
            self.assertEqual(out["published_purchase_window"],["2023-01-01","2026-12-31"])
            self.assertEqual(out["published_application_window"],["2023-02-01","2027-01-31"])
            self.assertFalse(out["tax_refund_included"])
            self.assertEqual(reload_solver_models(c,"energy")["reloaded"],3)
            for bad in (TIPS.replace("115/12/31","115/11/30"),TIPS.replace("3,000","3,00"),TIPS+"每台補助金額：4000。",TIPS.replace("3,000","6,000")):
                doc=docs["s05"];c.execute("UPDATE document_sections SET text=? WHERE document_id=?",(bad,doc))
                other=subsidy_window(c,"reject",{**texts,"s05":bad},docs,record,date(2026,12,17))
                self.assertEqual(other["status"],"SOURCE_UNAVAILABLE")
            self.assertEqual(subsidy_window(c,"bad-link",texts,{**docs,"s05":docs["s07"]},record,date(2026,12,17))["status"],
                             "SOURCE_UNAVAILABLE")
            c.execute("UPDATE document_sections SET text=? WHERE document_id=?",(texts["s05"],docs["s05"]))
            self.assertEqual(subsidy_window(c,"before",texts,docs,record,date(2023,1,30))["status"],"INVENTORY_ONLY")

            source(c,"bank:s05",SOURCES["s05"][1],"government","FETCH_FAILED")
            self.assertEqual(subsidy_window(c,"offline",texts,docs,record,date(2026,12,17))["status"],"SOURCE_UNAVAILABLE")
