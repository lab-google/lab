from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from core.db import connect, digest, source
from core.usability import record
from core.vat_threshold import COPY, LAW, ORDER, URLS, evaluate, store

BODY = ("二、買賣業等業別之起徵點為每月銷售額新臺幣十萬元。"
        "三、裝潢業等業別之起徵點為每月銷售額新臺幣五萬元。"
        "四、營業人如兼營前二點所列業別之營業，其各點所列業別銷售額占各該點起徵點之"
        "百分比合計數達百分之一百者，應予課徵，其計算公式如下："
        "第二點所列業別之銷售額前點所列業別之銷售額100──＋──≧──"
        "第二點所列業別之起徵點前點所列業別之起徵點100"
        "五、本令自中華民國一百十四年一月一日生效。")


class VatThresholdTest(TestCase):
    def test_no_old_rule_or_unbound_document(self):
        raw = ("<p>中華民國113年12月12日"+ORDER+"令"+BODY+"</p>").encode()
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            source(c,COPY,URLS[COPY],COPY)
            original = store(c,COPY,raw,digest(raw))
            stale = raw.replace("五萬元".encode(),"四萬元".encode())
            with self.assertRaisesRegex(ValueError,"unverified VAT order"):
                store(c,COPY,stale,digest(stale))
            self.assertEqual(evaluate(c,"test",{COPY:original},record)["status"],"SOURCE_UNAVAILABLE")
            self.assertEqual(evaluate(c,"test",{LAW:original,COPY:original},record)["status"],"SOURCE_UNAVAILABLE")

    def test_distinct_industry_lists_cannot_cross_validate(self):
        from core.vat_threshold import parse
        law = ("<table class='tab-edit'>"
               "<tr><th>法規名稱：</th><td>小規模營業人營業稅起徵點</td></tr>"
               "<tr><th>修正日期：</th><td>民國113年12月12日</td></tr>"
               "<tr><th>發文字號：</th><td>"+ORDER+"令</td></tr></table>"
               "<div class='law-content-render'>"+BODY.replace("裝潢業等","裝潢業及廣告業等")+"</div>").encode()
        copy = ("<p>中華民國113年12月12日"+ORDER+"令"+BODY.replace("裝潢業等","裝潢業及告業等")+"</p>").encode()
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            for key in (LAW,COPY):
                source(c,key,URLS[key],key)
            report={LAW:store(c,LAW,law,digest(law)),COPY:store(c,COPY,copy,digest(copy))}
            result=evaluate(c,"conflict",report,record,as_of="2025-01-01")
            self.assertEqual(result["status"],"SOURCE_CONFLICT")
            self.assertEqual(result["conflicting_fields"],["group_3_industries"])
            self.assertEqual(result["checks"],[])
            self.assertEqual(len(result["evidence"]),2)
            self.assertEqual(parse(law,LAW)["group_3_industries"],["裝潢業","廣告業"])
            aligned=copy.replace("及告業".encode(),"及廣告業".encode())
            report[COPY]=store(c,COPY,aligned,digest(aligned))
            result=evaluate(c,"aligned",report,record,as_of="2025-01-01")
            self.assertEqual(result["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(len(result["checks"]),5)

    def test_overlap_or_archive_drift_does_not_form_a_model(self):
        import json
        from core.db import canonical
        from core.vat_threshold import parse
        overlap = ("<p>中華民國113年12月12日"+ORDER+"令"+BODY.replace("裝潢業等","裝潢業及買賣業等")+"</p>").encode()
        with self.assertRaisesRegex(ValueError,"industry overlap"):
            parse(overlap,COPY)
        clean = ("<p>中華民國113年12月12日"+ORDER+"令"+BODY+"</p>").encode()
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            source(c,COPY,URLS[COPY],COPY)
            with self.assertRaisesRegex(ValueError,"raw checksum"):
                store(c,COPY,clean,"0"*64)
            report={COPY:store(c,COPY,clean,digest(clean))}
            sec,text=c.execute("SELECT id,text FROM document_sections").fetchone()
            changed=json.loads(text)
            changed["group_2_ntd"]=123456
            c.execute("UPDATE document_sections SET text=? WHERE id=?",(canonical(changed),sec))
            self.assertEqual(evaluate(c,"modified",report,record),{"status":"SOURCE_UNAVAILABLE","checks":[]})
            # Resolve the first source to reach the tampered copy and fail before Z3.
            law=("<table class='tab-edit'><tr><th>法規名稱：</th><td>小規模營業人營業稅起徵點</td></tr>"
                 "<tr><th>修正日期：</th><td>民國113年12月12日</td></tr>"
                 "<tr><th>發文字號：</th><td>"+ORDER+"令</td></tr></table>"
                 "<div class='law-content-render'>"+BODY+"</div>").encode()
            source(c,LAW,URLS[LAW],LAW)
            report[LAW]=store(c,LAW,law,digest(law))
            self.assertEqual(evaluate(c,"modified",report,record),{"status":"SOURCE_INCOMPLETE","checks":[]})

    def test_promulgated_gazette_must_match_primary_and_copy_disagreement_is_retained(self):
        from unittest.mock import patch
        from core.vat_threshold import GAZETTE
        body=BODY.replace("裝潢業等","裝潢業及廣告業等")
        law=("<table class='tab-edit'><tr><th>法規名稱：</th><td>小規模營業人營業稅起徵點</td></tr>"
             "<tr><th>修正日期：</th><td>民國113年12月12日</td></tr>"
             "<tr><th>發文字號：</th><td>"+ORDER+"令</td></tr></table>"
             "<div class='law-content-render'>"+body+"</div>").encode()
        copy=("<p>中華民國113年12月12日"+ORDER+"令"+body.replace("廣告業","告業")+"</p>").encode()
        gaz="行政院公報第030卷第233期20241212財政經濟篇財政部令中華民國113年12月12日"+ORDER+"小規模營業人營業稅起徵點修正規定"+body+"≧"
        with TemporaryDirectory() as tmp, connect(Path(tmp)/"test.sqlite") as c:
            for key in (LAW,COPY,GAZETTE):
                source(c,key,URLS[key],key)
            report={LAW:store(c,LAW,law,digest(law)),COPY:store(c,COPY,copy,digest(copy))}
            raw=b"%PDF-placeholder"
            with patch("core.vat_threshold._gazette_text",return_value=gaz):
                report[GAZETTE]=store(c,GAZETTE,raw,digest(raw))
            answer=evaluate(c,"gaz-valid",report,record,as_of="2025-01-01")
            self.assertEqual(answer["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(answer["secondary_copy_conflicting_fields"],["group_3_industries"])
            self.assertEqual(len(answer["comparison_evidence"]),3)
            self.assertEqual(len(answer["checks"]),5)
            no_copy=evaluate(c,"no-copy",{LAW:report[LAW],GAZETTE:report[GAZETTE]},record,as_of="2025-01-01")
            self.assertEqual(no_copy["status"],"DIAGNOSTIC_Z3")
            self.assertEqual(no_copy["secondary_copy_status"],"UNAVAILABLE")
            self.assertEqual(len(no_copy["comparison_evidence"]),2)
            self.assertTrue(all(check["evidence"]==no_copy["comparison_evidence"] for check in no_copy["checks"]))
            wrong=b"%PDF-distinct"
            with patch("core.vat_threshold._gazette_text",return_value=gaz.replace("廣告業","告業")):
                report[GAZETTE]=store(c,GAZETTE,wrong,digest(wrong))
            answer=evaluate(c,"gaz-wrong",report,record,as_of="2025-01-01")
            self.assertEqual(answer["status"],"SOURCE_CONFLICT")
            self.assertEqual(answer["checks"],[])

    def test_crossed_denominators_wrong_operator_and_duplicate_title_fail_before_model(self):
        from core.vat_threshold import parse
        def copy(body):
            return ("<p>中華民國113年12月12日"+ORDER+"令"+body+"</p>").encode()
        variants=(BODY.replace("第二點所列業別之起徵點前點所列業別之起徵點","前點所列業別之起徵點第二點所列業別之起徵點"),
                  BODY.replace("≧","≤"),BODY.replace("之銷售額100","之銷售額99"))
        for bad in variants:
            with self.assertRaisesRegex(ValueError,"mixed formula"):
                parse(copy(bad),COPY)
        header=("<table class='tab-edit'><tr><th>法規名稱：</th><td>其他法規</td></tr>"
            "<tr><th>法規名稱：</th><td>小規模營業人營業稅起徵點</td></tr>"
            "<tr><th>修正日期：</th><td>民國113年12月12日</td></tr>"
            "<tr><th>發文字號：</th><td>"+ORDER+"令</td></tr></table>")
        with self.assertRaisesRegex(ValueError,"duplicate header"):
            parse((header+"<div class='law-content-render'>"+BODY+"</div>").encode(),LAW)
