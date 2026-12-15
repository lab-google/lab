from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from core.db import connect, digest, source
from core.usability import record
from core.vat_threshold import COPY, LAW, ORDER, URLS, evaluate, store

BODY = ("二、買賣業等業別之起徵點為每月銷售額新臺幣十萬元。"
        "三、裝潢業等業別之起徵點為每月銷售額新臺幣五萬元。"
        "四、營業人如兼營前二點所列業別之營業，其百分比合計數達百分之一百者，應予課徵。"
        "第二點所列業別之起徵點及前點所列業別之起徵點。五、本令自中華民國一百十四年一月一日生效。")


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
