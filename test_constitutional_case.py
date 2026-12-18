import unittest
from core.db import connect,digest,source
from core.pipeline import index

def page(case,parts=()):
    changed=dict(parts)
    sections={4:("主文",5),6:("理由",72)}
    statements={17:"個資法第6條第1項但書第4款規定為確定終局判決所適用，決議受理。",
                18:"審查核心範圍醫療、衛生目的相關者為限。",
                19:"健保法第79條及第80條規定納入審查範圍。雖然未經確定終局判決所適用，本庭爰將系爭規定二納入審查範圍。",
                22:"個資法第6條第1項但書第2款及第5款。均應不受理。"}
    def block(n,title,value):
        return f'<ul id="ContentPlaceHolder_innerMain_ctl00_ul_col_2_{n}"><li>{title}</li><li>{value}</li></ul>'
    bits=[block(1,"判決字號",case),block(2,"判決日期","111年08月12日")]
    for n,(title,count) in sections.items():
        rows=[]
        for i in range(1,count+1):
            s=("其餘聲請部分，不受理。" if i==5 else "判決主文") if n==4 else statements.get(i,"理由")
            s=changed.get((n,i),s)
            text=s+(f"【{i}】" if n==6 else "")
            rows.append(f"<li><label>{i}</label><pre>{text}</pre></li>")
        bits.append(block(n,title,'<ul class="paragraphs">'+''.join(rows)+'</ul>'))
    return ('<div class="article-lawPage">'+''.join(bits)+'</div>').encode()

class ConstitutionalCase(unittest.TestCase):
    def test_court_relationships_require_canonical_paragraphs_and_readonly_date_scope(self):
        from core import constitutional_case as case
        with connect(":memory:") as c:
            raw=page(case.CASE)
            source(c,case.KEY,case.URL,case.KEY)
            receipt=index(c,case.KEY,raw,digest(raw))
            sha=receipt["raw_sha256"]
            before=c.total_changes
            got=case.lookup(c,sha,"2022-08-12",block="reasons",paragraph=19)
            self.assertEqual(got["status"],"VERIFIED_ARCHIVED_REVIEW_SCOPE")
            self.assertEqual(got["paragraph"]["loc"],"official:reasons:19")
            self.assertEqual([x["relation"] for x in got["references"]],
                             ["REVIEWED_APPLIED_IN_FINAL_JUDGMENT","REVIEWED_AS_RELATED_NOT_APPLIED_IN_FINAL_JUDGMENT","CLAIM_NOT_ADMITTED"])
            self.assertEqual(case.lookup(c,sha,"2022-08-11"),{"status":"BEFORE_DECISION_DATE"})
            self.assertEqual(c.total_changes,before)
            wrong=page("憲法法庭111年憲判字第13號判決摘要")
            with self.assertRaises(ValueError):index(c,case.KEY,wrong,digest(wrong))
            changed=page(case.CASE,[((6,19),"原詞出現：健保法第79條及第80條，未驗證關係")])
            with self.assertRaises(ValueError):index(c,case.KEY,changed,digest(changed))
            c.execute("UPDATE document_sections SET text='{}' WHERE document_id=? AND locator='official:reasons:25'",(receipt["document_id"],))
            self.assertEqual(case.lookup(c,sha,"2022-08-12"),{"status":"SNAPSHOT_UNAVAILABLE"})
