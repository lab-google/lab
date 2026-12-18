"""Linked historic statutory text packet, not an actual filing deadline or advice."""
from datetime import datetime,timezone
import re

import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,evidence
from core.law_archive_query import lookup_articles
from core.legal_numeric import cnint

LAW="A0030057"
ORDER="A0030093"
DOCS=(("law",LAW,("第 28 條",)),("order",ORDER,("第 1 條","第 2 條","第 7 條","第 8 條")))
STATUS="VERIFIED_ARCHIVED_PROCUREMENT_CLAUSES"
SCOPE=("Selected wording of the sealed versions only. No legal effect, calculation of deadlines, "
       "determination of a material change, actual threshold/qualification, or procurement action. "
       "Treaties, further exceptions and terms remain outside this packet.")
NUM=r"([一二三四五六七八九十百]+)"


def _compact(value):
    return re.sub(r"\s+","",value)


def _exact(pattern,text):
    m=re.fullmatch(pattern,_compact(text))
    if not m:
        raise ValueError("unrecognized archived procurement clause")
    return tuple(cnint(x) for x in m.groups())


def terms(law,order):
    if (law[0]["name"]!="政府採購法" or any(row["name"]!="招標期限標準" for row in order)
            or any(row["source_listing"]!="LISTED" for row in (*law,*order))):
        raise ValueError("source identity or listing mismatch")
    attribution,main,changed,resumed=[r["text"] for r in order]
    _exact(r"機關辦理招標，其自公告日或邀標日起至截止投標或收件日止之等標期，應訂定合理期限。其期限標準，由主管機關定之。",law[0]["text"])
    _exact(r"本標準依政府採購法（以下簡稱本法）第二十八條規定訂定之。",attribution)
    floors=_exact(r"機關辦理公開招標，其公告自刊登政府採購公報日起至截止投標日止之等標期，應視案件性質與廠商準備及遞送投標文件所需時間合理訂定之。"
        r"前項等標期，除本標準或我國締結之條約或協定另有規定者外，不得少於下列期限："
        r"一、未達公告金額之採購："+NUM+r"日。二、公告金額以上未達查核金額之採購："+NUM+r"日。"
        r"三、查核金額以上未達巨額之採購："+NUM+r"日。四、巨額之採購："+NUM+r"日。"
        r"依本法第四十二條第二項規定辦理後續階段之邀標，其等標期由機關視需要合理訂定之。但不得少於"+NUM+r"日。",main)
    notice,=_exact(r"機關於等標期截止前變更或補充招標文件內容者，應視需要延長等標期。"
        r"前項變更或補充，其非屬重大改變，且於原定截止日前"+NUM+r"日公告或書面通知各廠商者，得免延長等標期。",changed)
    before,b0,b1,after=_exact(r"機關於等標期截止前取消或暫停招標，並於取消或暫停後"+NUM+
        r"個月內重行或續行招標且招標文件內容未經重大改變者，重行或續行招標之等標期，得考量取消或暫停前已公告或邀標之日數，"
        r"依原定期限酌予縮短。但重行或續行招標之等標期，未達公告金額之採購不得少於"+NUM+
        r"日，公告金額以上之採購不得少於"+NUM+r"日。"
        r"機關於等標期截止後流標、廢標、撤銷決標或解除契約，並於其後"+NUM+
        r"個月內重行招標且招標文件內容未經重大改變者，準用前項之規定。",resumed)
    if (any(not 0<x<=100 for x in (*floors,notice,before,b0,b1,after))
            or not all(a<b for a,b in zip(floors[:3],floors[1:4])) or b0>b1):
        raise ValueError("invalid archived procurement dimensions")
    return {"ordinary_floor_days":[{"band":band,"days":n} for band,n in zip(
                    ("below_announcement_amount","announcement_to_audit_range","audit_to_large_range","large_procurement"),
                    floors[:4],strict=True)],
            "later_stage_invitation_floor_days":floors[4],
            "change_notice":{"literal_days_before_original_end":notice,"requires_nonmaterial_change":True,
                             "notice_channels":["public_announcement","written_notice_to_each_vendor"]},
            "resumption":{"pre_close_cancel_or_suspend_window_months":before,
                          "post_close_listed_event_window_months":after,
                          "pre_close_anchor":"cancellation_or_suspension",
                          "post_close_anchors":["failed_tender","invalidated_tender","award_revoked","terminated_contract"],
                          "requires_no_material_change":True,
                          "floor_days_by_band":{"below_announcement_amount":b0,"at_or_above_announcement_amount":b1}}}


def _tests(result):
    floors=[r["days"] for r in result["ordinary_floor_days"]]
    subsequent=result["later_stage_invitation_floor_days"]
    resume=result["resumption"]
    amounts=resume["floor_days_by_band"]
    f0,f1=amounts["below_announcement_amount"],amounts["at_or_above_announcement_amount"]
    later,before_end=z3.Bools("later_invitation changed_before_original_close")
    amount_band,floor=z3.Ints("archived_amount_band archived_waiting_day_floor")
    waiting=z3.Int("abstract_waiting_days")
    unchanged,notice_window,public_notice,write_each,change_packet=z3.Bools(
        "nonmaterial_change meets_literal_notice_window public_notice written_notice_to_each notice_pattern")
    branch,zmonth=z3.Ints("archived_resumption_event_branch archived_window_months")
    inside,big,resume_packet,before_event,after_event=z3.Bools(
        "falls_within_named_window at_or_above_notice_amount resumption_pattern pre_close_listed_event post_close_listed_event")
    resume_floor,resume_days=z3.Ints("archived_resumption_floor_days abstract_resumption_waiting_days")
    s=z3.Solver()
    s.set(timeout=5000)
    s.add(amount_band>=0,amount_band<len(floors),
          floor==z3.If(later,subsequent,z3.Sum([z3.If(amount_band==i,n,0) for i,n in enumerate(floors)])),
          waiting>=floor,change_packet==z3.And(before_end,unchanged,notice_window,z3.Or(public_notice,write_each)),
          branch>=0,branch<=1,
          zmonth==z3.If(branch==0,resume["pre_close_cancel_or_suspend_window_months"],
                                      resume["post_close_listed_event_window_months"]),
          resume_packet==z3.And(unchanged,inside,z3.If(branch==0,before_event,after_event)),resume_floor==z3.If(big,f1,f0),
          z3.Implies(resume_packet,resume_days>=resume_floor))
    return s,[
        ("ordinary_below_own_floor","UNSAT",z3.And(z3.Not(later),waiting<floor),"ordinary"),
        ("later_invitation_floor_witness","SAT",z3.And(later,waiting==subsequent),"ordinary"),
        ("material_change_cannot_match_notice_clause","UNSAT",z3.And(change_packet,z3.Not(unchanged)),"change"),
        ("one_required_notice_channel","UNSAT",z3.And(change_packet,z3.Not(public_notice),z3.Not(write_each)),"change"),
        ("missing_literal_notice_window","UNSAT",z3.And(change_packet,z3.Not(notice_window)),"change"),
        ("distinct_resumption_month_dimensions","UNSAT",z3.Or(
            z3.And(branch==0,zmonth!=resume["pre_close_cancel_or_suspend_window_months"]),
            z3.And(branch==1,zmonth!=resume["post_close_listed_event_window_months"])),"resume"),
        ("resumption_outside_named_window","UNSAT",z3.And(resume_packet,z3.Not(inside)),"resume"),
        ("resumption_without_the_matching_event","UNSAT",z3.And(resume_packet,
            z3.If(branch==0,z3.Not(before_event),z3.Not(after_event))),"resume"),
        ("resumption_below_matching_waiting_floor","UNSAT",z3.And(resume_packet,resume_days<resume_floor),"resume"),
    ]


def lookup(c,raw_dir,law_sha,order_sha,*,known_at=None):
    cutoff=_instant(known_at) if known_at is not None else datetime.now(timezone.utc)
    res={}
    for (kind,pcode,articles),sha in zip(DOCS,(law_sha,order_sha),strict=True):
        packet=lookup_articles(c,raw_dir,kind,sha,pcode,articles,known_at=cutoff.isoformat())
        if packet["status"]!="VERIFIED_ARCHIVED_ARTICLES":
            return {"status":packet["status"],"source_kind":kind}
        res[kind]=packet["articles"]
    try:
        rules=terms(res["law"],res["order"])
    except ValueError:
        return {"status":"SOURCE_CLAUSE_SCOPE_UNVERIFIED"}
    s,queries=_tests(rules)
    if any(str(s.check(q)).upper()!=want for _,want,q,_ in queries):
        return {"status":"PROOF_UNVERIFIED"}
    return {"status":STATUS,"archive_known_at":cutoff.isoformat(),"terms":rules,"provenance":res,"scope":SCOPE}


def audit(c,run,report,raw_dir,record):
    if not all(report.get(k,{}).get("status")=="IMPORTED" for k in ("law","order")):
        return {"status":"SOURCE_UNAVAILABLE"}
    try:
        result=lookup(c,raw_dir,*(report[k]["raw_sha256"] for k in ("law","order")))
    except (KeyError,ValueError):
        return {"status":"SOURCE_UNAVAILABLE"}
    if result["status"]!=STATUS:
        return result
    law=result["provenance"]["law"][0]
    attribution,ordinary,change,resume=result["provenance"]["order"]
    features={"ordinary":ordinary,"change":change,"resume":resume}
    s,queries=_tests(result["terms"])
    checks=[]
    for label,want,predicate,category in queries:
        refs=[evidence(c,p["document_id"],p["locator"],canonical({"article":p["article"],"archive":p["raw_sha256"]}),
                       p["section_id"]) for p in (law,attribution,features[category])]
        s.push()
        s.add(predicate)
        checks.append(record(c,run,"archived_procurement_period_clauses",label,s,want,refs,SCOPE))
        s.pop()
    return {"status":"DIAGNOSTIC_Z3" if all(r["matched"] for r in checks) else "PROOF_UNVERIFIED",
            "checks":checks,"terms":result["terms"],"scope":SCOPE}
