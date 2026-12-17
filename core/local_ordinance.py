"""Bounded Taoyuan official-source coverage and one published article proof."""
import csv
from datetime import date
from io import BytesIO, StringIO
import json
import re

from pypdf import PdfReader
import z3

from core.db import canonical, digest, document, evidence, section
from core.gazette_calendar import roc

CATALOG = "https://data.gov.tw/dataset/150232"
BASE = "https://opendata.tycg.gov.tw/api/dataset/820cd683-a110-4616-9571-7496122f21d0/resource/"
ORD, RULE, GAZ = "taoyuan_urban_ordinances", "taoyuan_urban_rules", "taoyuan_gazette_11309"
URLS = {ORD: BASE+"4629a285-bb07-46ec-8bdc-37385a64a52d/download",
        RULE: BASE+"a9de10a3-8f4a-4ab3-8b24-1f9d315bf90c/download",
        GAZ: "https://gazette.tycg.gov.tw/TYBulletin/Doc/11309.pdf"}
TITLE = "桃園市建築管理自治條例"
ORDER = "府法制字第1130100429號"
ISSUE_SHA = "5f56dd39738288a760cfb3efe8c82f07445cb714b134d232898313ebcfecf6e5"
GAZETTE_ARCHIVE = "local-ordinance-v3"
INVENTORY_ARCHIVE = "local-ordinance-inventory-v4"

def archive_version(key):
    return GAZETTE_ARCHIVE if key==GAZ else INVENTORY_ARCHIVE
# Verified against the city's issue list row which identifies both issue 507
# and the exact /Doc/11309.pdf edition. The order itself was signed earlier.
ISSUE_INDEX_EVIDENCE = {
    "url":"https://gazette.tycg.gov.tw/TYBulletin/Home/BulletinDownload?page=13",
    "raw_sha256":"dad2533bf4e23f72448e43201dcc60ca3b4bb26715ba2147fe88572920cb4d98",
    "detail_url":"https://gazette.tycg.gov.tw/TYBulletin/Home/ViewMain/507",
    "locator":"tr with a[href='/TYBulletin/Home/ViewMain/507'] and /Doc/11309.pdf",
    "publication_date":"2024-05-14",
}
SCOPE = "Historical publication and exact article wording only; no current applicability, clock or expiry inference"


def inventory(raw, key):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp950")
    header = ["序", "日期", "標題", "法規類別"]
    reader = csv.reader(StringIO(text,newline=""), strict=True)
    out, serials = [], set()
    try:
        if next(reader,None)!=header:
            raise ValueError("unknown local ordinance inventory")
        parsed=[]
        while True:
            start=reader.line_num+1
            cells=next(reader,None)
            if cells is None:break
            if not cells:continue
            if len(cells)!=len(header):
                raise ValueError("unknown local ordinance inventory")
            parsed.append((start,reader.line_num,dict(zip(header,cells))))
    except csv.Error as exc:
        raise ValueError("unknown local ordinance inventory") from exc
    for first,last,row in parsed:
        serial = row["序"].strip()
        if not re.fullmatch(r"[1-9][0-9]{0,8}", serial) or serial in serials or not row["標題"].strip():
            raise ValueError("unknown local ordinance inventory")
        serials.add(serial)
        if row["法規類別"] != {ORD:"自治條例", RULE:"自治規則"}[key]:
            raise ValueError("unknown local ordinance inventory")
        if not (m := re.fullmatch(r"([0-9]{2,3})\.([0-9]{2})\.([0-9]{2})", row["日期"])):
            raise ValueError("unknown local ordinance inventory")
        if int(m[1]) == 0:
            raise ValueError("unknown local ordinance inventory")
        day = date(int(m[1])+1911, int(m[2]), int(m[3]))
        out.append((f"csv-lines:{first}-{last}", {**row, "listed_date": str(day)}))
    if not out:
        raise ValueError("unknown local ordinance inventory")
    return out


def pdf_articles(raw):
    if not raw.startswith(b"%PDF-"):
        raise ValueError("unknown Taoyuan gazette PDF")
    pdf = PdfReader(BytesIO(raw), strict=False)
    if len(pdf.pages) < 40:
        raise ValueError("unknown Taoyuan gazette PDF")
    first, second = (pdf.pages[i].extract_text() for i in (38,39))
    compact = re.sub(r"\s+", "", first)
    if ORDER not in compact or "附修正「"+TITLE+"」第十五條、第四十七條" not in compact:
        raise ValueError("unknown Taoyuan gazette PDF")
    header = TITLE+"第十五條、第四十七條修正條文"
    _, sep, page39 = first.partition(header)
    n, _, page40 = second.partition("\n32 \n")
    if not sep or not page40 or "113年第9" not in n:
        raise ValueError("unknown Taoyuan gazette PDF")
    joined = re.sub(r"\n31\s*$", "", page39).strip()+"\n"+re.sub(r"\n32\s*$", "", page40).strip()
    a = re.fullmatch(r"第十五條\s+(.*?)\n第四十七條\s+(.+)", joined, re.S)
    dm = re.search(r"發文日期：(中華民國\s*[0-9]+年[0-9]+月[0-9]+日)", first)
    if not a or not dm or not all(len(v)>100 for v in a.groups()):
        raise ValueError("unknown Taoyuan gazette PDF")
    return [(f"pdf-pages:{pages}:article:{article}", {"title":TITLE,"order":ORDER,
             "order_date":str(roc(dm[1])), "article":article, "printed_body":body.strip()})
            for article,pages,body in ((15,"39-40",a[1]),(47,"40",a[2]))]


def verified_sections(c, key, doc, sha):
    receipt = c.execute("""SELECT metadata,sha256 FROM documents
        WHERE id=? AND source_id=? AND raw_sha256=? AND external_id='snapshot'""",
        (doc,key,sha)).fetchone()
    if not receipt:
        return []
    try:
        metadata = json.loads(receipt[0])
        if (not isinstance(metadata, dict) or type(metadata.get("rows")) is not int
            or metadata.get("source_url")!=URLS[key] or (key==GAZ and sha!=ISSUE_SHA)):
            return []
        sections = list(c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY locator", (doc,)))
        encoded=[(loc,text) for _,loc,text in sections]
        if (len(sections) != metadata["rows"] or len({loc for loc,_ in encoded})!=len(encoded)
            or digest(encoded) != metadata.get("section_digest") or digest([archive_version(key),key,sha,encoded])!=receipt[1]):
            return []
        decoded = [(doc,sec,loc,text,json.loads(text)) for sec,loc,text in sections]
        return decoded if all(isinstance(row[-1],dict) and canonical(row[-1])==row[-2] for row in decoded) else []
    except (ValueError, TypeError):
        return []


def cached_issue(c):
    for doc, in c.execute("SELECT id FROM documents WHERE source_id=? AND raw_sha256=? AND system_to IS NULL", (GAZ,ISSUE_SHA)):
        rows = verified_sections(c, GAZ, doc, ISSUE_SHA)
        if len(rows) == 2:
            return {"status":"OBSERVED","rows":2,"document_id":doc,"raw_sha256":ISSUE_SHA,
                    "semantic_rules":0,"retrieval":"ARCHIVED_EXACT"}
    return None


def store(c, key, raw, sha):
    if digest(raw) != sha:
        raise ValueError("local ordinance raw checksum mismatch")
    if key == GAZ and sha != ISSUE_SHA:
        raise ValueError("historical gazette checksum mismatch")
    rows = pdf_articles(raw) if key == GAZ else inventory(raw, key)
    encoded = sorted((loc,canonical(row)) for loc,row in rows)
    doc, new = document(c, key, "snapshot", [archive_version(key),key,sha,encoded], sha,
                        {"catalog": CATALOG if key != GAZ else URLS[GAZ],
                         "source_url":URLS[key],"rows":len(encoded),"section_digest":digest(encoded)})
    if new:
        for loc,text in encoded:
            section(c,doc,loc,text)
    return {"status":"OBSERVED","rows":len(rows),"document_id":doc,"raw_sha256":sha,"semantic_rules":0}


def printed_article47_lists(text):
    """Recognize the two separately numbered lists in the archived issue only."""
    normalized = re.sub(r"\s+", "", text)
    head = "下列事項本府得委任、委託行政機關、建築師公會或專業技術團體辦理："
    second = "本府並得就下列事項委託建築師公會或專業技術團體協助辦理："
    tail = "第一項委任或委託審查、查驗、核發、移交見證及收費標準之規定，由本府定之。"
    if not normalized.startswith(head) or not normalized.endswith(tail) or normalized.count(second)!=1:
        return None
    groups = normalized[len(head):-len(tail)].split(second)
    lists = [re.fullmatch(r"一、([^。]+)。二、([^。]+)。三、([^。]+)。", group) for group in groups]
    if any(not group for group in lists):
        return None
    categories = [list(group.groups()) for group in lists]
    return categories if len(set(sum(categories, [])))==6 else None


def evaluate(c, run, report, record):
    def load(key):
        s = report.get(key,{})
        if s.get("status") != "OBSERVED":
            return []
        doc = s.get("document_id")
        rows = verified_sections(c, key, doc, s.get("raw_sha256"))
        return rows if type(s.get("rows")) is int and s["rows"]==len(rows) else []
    ords, rules, articles = (load(k) for k in (ORD,RULE,GAZ))
    matches = []
    for article in articles:
        a = article[-1]
        same = [r for r in ords if (r[-1]["標題"],r[-1]["listed_date"]) == (a["title"],a["order_date"])]
        if len(same)==1:
            matches.append((same[0],article))
    checks = []; printed_lists = None
    for listing, article in matches:
        a = article[-1]
        wording = re.sub(r"\s+","",a["printed_body"])
        if a["article"] == 47:
            groups = printed_article47_lists(a["printed_body"])
            if groups:
                ids = [evidence(c,doc,loc,text,sec) for doc,sec,loc,text,_ in (listing,article)]
                item, paragraph = z3.Ints("printed_item printed_paragraph")
                terms = z3.Or(*(z3.And(item==j,paragraph==j//3+1) for j in range(6)))
                wrong = z3.Or(*(z3.And(item==j,paragraph!=j//3+1) for j in range(6)))
                extra = []
                for label, clause, expected in (("printed_lists",z3.BoolVal(True),"SAT"),("wrong_paragraph",wrong,"UNSAT")):
                    solver = z3.Solver()
                    solver.add(terms,clause)
                    extra.append(record(c,run,"taoyuan_urban_ordinance_article47",label,solver,expected,ids,SCOPE))
                checks.extend(extra)
                if all(x["matched"] for x in extra):
                    printed_lists = {"first_paragraph":groups[0],"assistance_paragraph":groups[1]}
            continue
        if a["article"] != 15 or wording.count("公開展覽三十日") != 1:
            continue
        ids = [evidence(c,doc,loc,text,sec) for doc,sec,loc,text,_ in (listing,article)]
        day, period = z3.Ints("matched_order_day printed_exhibition_days")
        for label, clause, expected in (("literal",period==30,"SAT"),("different",period!=30,"UNSAT")):
            s = z3.Solver()
            s.add(day==date.fromisoformat(a["order_date"]).toordinal(), period==30, clause)
            checks.append(record(c,run,"taoyuan_urban_ordinance",label,s,expected,ids,SCOPE))
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else
            ("FAILED" if checks else ("INVENTORY_ONLY" if ords or rules else "SOURCE_UNAVAILABLE")),
            "ordinance_inventory":len(ords),"rule_inventory":len(rules),"gazette_articles":len(articles),
            "independently_matched_articles":len(matches),"article47_printed_lists":printed_lists,"checks":checks,"scope":SCOPE}


def article_lookup(c, inventory_sha, issue_sha, article_no, as_of):
    """Read a published article only when the paired catalogue and issue agree."""
    if any(not isinstance(h,str) or not re.fullmatch(r"[0-9a-f]{64}",h) for h in (inventory_sha,issue_sha)):
        raise ValueError("two explicit source SHA256 hashes required")
    if type(article_no) is not int or article_no not in (15,47):
        raise ValueError("this archived issue covers Article 15 or 47")
    cut=date.fromisoformat(as_of)
    if issue_sha!=ISSUE_SHA:
        return {"status":"SOURCE_UNAVAILABLE","scope":SCOPE}
    if cut<date.fromisoformat(ISSUE_INDEX_EVIDENCE["publication_date"]):
        return {"status":"BEFORE_PUBLICATION","scope":SCOPE}
    verified={}
    for key,sha in ((ORD,inventory_sha),(GAZ,issue_sha)):
        for (doc,) in c.execute("""SELECT id FROM documents WHERE source_id=? AND
                               raw_sha256=? AND external_id='snapshot' ORDER BY fetched_at DESC,id""",(key,sha)):
            if rows:=verified_sections(c,key,doc,sha):
                verified[key]=rows
                break
        if key not in verified:
            return {"status":"SOURCE_UNAVAILABLE","source":key,"scope":SCOPE}
    matches=[r for r in verified[GAZ] if r[-1].get("article")==article_no and
             r[-1].get("title")==TITLE and r[-1].get("order")==ORDER and
             r[-1].get("order_date")=="2024-04-18"]
    listings=[r for r in verified[ORD] if (r[-1].get("標題"),r[-1].get("listed_date"))==(TITLE,"2024-04-18")]
    if len(matches)!=1 or len(listings)!=1:
        return {"status":"UNMATCHED_OR_AMBIGUOUS","scope":SCOPE}
    wording=matches[0][-1]["printed_body"]
    s=z3.Solver()
    if article_no==15:
        if re.sub(r"\s+","",wording).count("公開展覽三十日")!=1:return {"status":"UNDETERMINED","scope":SCOPE}
        days=z3.Int("archived_exhibition_days")
        s.add(days==30)
        result={"published_exhibition_days":30}
        wrong=days!=30
    else:
        groups=printed_article47_lists(wording)
        if not groups:return {"status":"UNDETERMINED","scope":SCOPE}
        item,paragraph=z3.Ints("archived_item archived_paragraph")
        s.add(z3.Or(*[z3.And(item==j,paragraph==j//3+1) for j in range(6)]))
        wrong=z3.Or(*[z3.And(item==j,paragraph!=j//3+1) for j in range(6)])
        result={"published_list_lengths":[len(g) for g in groups]}
    if s.check()!=z3.sat:return {"status":"UNDETERMINED","scope":SCOPE}
    s.add(wrong)
    if s.check()!=z3.unsat:return {"status":"UNDETERMINED","scope":SCOPE}
    refs={}
    for key,sha,r in ((ORD,inventory_sha,listings[0]),(GAZ,issue_sha,matches[0])):
        doc,sec,loc,_,_=r
        refs[key]={"url":URLS[key],"raw_sha256":sha,"document_id":doc,"section_id":sec,"locator":loc}
    return {"status":"OBSERVED_PUBLICATION","article":article_no,"order":ORDER,"order_date":"2024-04-18",
            "publication_date":ISSUE_INDEX_EVIDENCE["publication_date"],
            "printed_body":wording,"provenance":{**refs,"publication_index":ISSUE_INDEX_EVIDENCE.copy()},**result,"scope":SCOPE}
