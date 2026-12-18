"""Four-source evidence for the published Article 18 change, not an eligibility check."""
from datetime import date, datetime
import gzip
from pathlib import Path
import re
import zlib

from bs4 import BeautifulSoup
import z3

from core.db import canonical, digest, document, evidence, section

NEW = "employment_article18_published"
OLD = "employment_article18_predecessor"
BUREAU = "employment_article18_bureau"
ORDER = "employment_article18_presidential_order"
URLS = {
    NEW: "https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=N0050021",
    OLD: "https://law.moj.gov.tw/LawClass/LawOldVer.aspx?pcode=N0050021",
    BUREAU: "https://www.bli.gov.tw/0102476.html",
    ORDER: "https://www.president.gov.tw/Page/294/50467",
}
ARTICLE = "article:18"
ACTIVATION = "table:#VaildState"
PUBLICATION = "html:#announcement:order"
ORDER_PDF = "/File/Doc/0e93b212-52ff-4202-ba19-0970c18708a2"
VERSION = "employment_article18_v1"
MAX_BYTES = 2_000_000
SCOPE = ("Only the archived December 2026 amendment notice and the corroborated predecessor clause. "
         "No current-law determination, implementation-date prediction, individual eligibility or payment.")
STATUS = "AMENDMENT_PUBLISHED_EFFECTIVE_DATE_UNSET"


def _one(items, label):
    if len(items) != 1:
        raise ValueError("missing or ambiguous " + label)
    return items[0]


def _compact(value):
    return re.sub(r"\s+", "", value)


def _text(node):
    return _compact(node.get_text("", strip=True))


def _article(text):
    p = re.fullmatch(
        r"符合失業給付請領條件，於失業給付請領(?:期間|期限)屆滿前受僱工作，"
        r"並依規定參加本保險為被保險人滿三個月以上者，得向保險人申請，"
        r"按其尚未請領之失業給付金額之百分之([五六])十，一次發給提早就業獎助津貼。", text
    )
    if not p:
        raise ValueError("unsupported archived Article 18 clause")
    return {"locator": ARTICLE, "text": text, "rate_pct": {"五": 50, "六": 60}[p[1]]}


def _roc_date(text):
    m = re.fullmatch(r"(?:修正日期：)?民國([0-9]{2,3})年([0-9]{1,2})月([0-9]{1,2})日", text)
    if not m:
        raise ValueError("invalid amendment date")
    return date(int(m[1]) + 1911, int(m[2]), int(m[3])).isoformat()


def parse(key, raw):
    if key not in URLS or len(raw) > MAX_BYTES:
        raise ValueError("invalid Article 18 archive")
    dom = BeautifulSoup(raw.decode("utf-8-sig"), "html.parser")
    title = _text(_one(dom.select("title"), "Article 18 source title"))
    if key == NEW:
        name = _one(dom.select("#hlLawName"), "Ministry statute identity")
        if (title != "就業保險法-全國法規資料庫" or _text(name) != "就業保險法"
                or name.get("href") != "LawAll.aspx?pcode=N0050021"):
            raise ValueError("unexpected amended statute identity")
        heading = _one(dom.select('#pnLawFla a[name="18"]'), "amended Article 18")
        if heading.get("href") != "LawSingle.aspx?pcode=N0050021&flno=18":
            raise ValueError("unexpected amended article link")
        rows = _article(_text(_one(heading.parent.parent.select(".col-data"), "amended clause")))
        date_row = _one(dom.select("#trLNNDate td"), "amended date")
        amended_on = _roc_date(_text(date_row))
        state = _one(dom.select("#VaildState td"), "Ministry activation status")
        marker = _one(state.select("p"), "activation marker")
        marker_text = _text(marker)
        link = _one(marker.select("#hyLawCon"), "Ministry predecessor link")
        memo = _text(_one(state.select(".law-vaildMemo"), "activation memorandum"))
        if (marker_text != "※本法規部分或全部條文尚未生效，最後生效日期：未定連結舊法規內容"
                or link.get("href") != "/LawClass/LawOldVer.aspx?pcode=N0050021"):
            raise ValueError("undated Article 18 activation not supported by official marker")
        m = re.fullmatch(r"一百十五年十二月二日修正之第([0-9、～-]+)條條文；增訂第"
                         r"[0-9、～-]+條條文，施行日期，由行政院定之。", memo)
        if not m or "18" not in m[1].split("、") or amended_on != "2026-12-02":
            raise ValueError("no explicit undated implementation evidence for this Article 18 amendment")
        return [rows, {"locator": ACTIVATION, "text": marker_text, "memo": memo,
                       "amended_on": amended_on, "effective_on": None, "linked_predecessor": URLS[OLD]}]
    if key == OLD:
        if title != "就業保險法歷史法規所有條文-全國法規資料庫":
            raise ValueError("unexpected Ministry predecessor title")
        header = _one(dom.select(".table-title"), "Ministry predecessor metadata")
        if not _text(header).startswith("法規名稱：就業保險法修正日期："):
            raise ValueError("unexpected Ministry predecessor title metadata")
        amended_on = _roc_date(_text(header).removeprefix("法規名稱：就業保險法"))
        row = _one([n for n in dom.select(".law-content .col-no") if _text(n) == "第18條"],
                   "predecessor Article 18")
        return [{**_article(_text(_one(row.parent.select(".col-data"), "predecessor clause"))),
                 "amended_on": amended_on}]
    if key == ORDER:
        if title != "增訂並修正就業保險法條文-公報內容-公報查詢-總統府公報｜中華民國總統府":
            raise ValueError("unexpected Presidential Gazette title")
        announcement = _one(dom.select("#announcement .article1"), "gazette order")
        date_issue = _text(_one(announcement.select("h4"), "gazette date and issue"))
        m = re.fullmatch(r"公布日期：([0-9]{2,3}年[0-9]{1,2}月[0-9]{1,2}日)號次：第([0-9]+)號", date_issue)
        if not m or m[2] != "7896":
            raise ValueError("unexpected Presidential Gazette issue or date")
        paragraphs = announcement.select("p")
        number = _one([_text(p) for p in paragraphs if _text(p) == "華總一義字第11500119071號"], "order number")
        clause = _one([p for p in paragraphs if _text(p).startswith("茲增訂就業保險法")], "order scope")
        pdf = _one(clause.select("a"), "published text PDF")
        text = _text(clause)
        if not re.fullmatch(r"茲增訂就業保險法[^；]+；並修正[^。]*、第十八條、[^。]+，公布之。", text):
            raise ValueError("Gazette order does not explicitly publish this Article 18")
        if pdf.get("href") != ORDER_PDF:
            raise ValueError("unexpected Presidential Gazette primary PDF")
        return [{"locator": PUBLICATION, "text": text, "published_on": _roc_date("民國"+m[1]),
                 "issue": int(m[2]), "order": number, "pdf_url": "https://www.president.gov.tw"+ORDER_PDF}]
    if title != "勞動部勞工保險局全球資訊網-法令規章-就業保險-就業保險法":
        raise ValueError("unexpected Labor Insurance Bureau title")
    heading = _one([n for n in dom.select(".main .text-area strong") if _text(n) == "第十八條"],
                   "Bureau Article 18")
    lines = []
    for sibling in heading.next_siblings:
        if getattr(sibling, "name", None) == "strong":
            if _text(sibling) != "第十九條":
                raise ValueError("unexpected next Bureau article")
            break
        if getattr(sibling, "name", None) is None:
            lines.append(str(sibling))
        elif sibling.name != "br":
            raise ValueError("unexpected Bureau clause structure")
    else:
        raise ValueError("missing next Bureau article boundary")
    return [_article(_compact("".join(lines)))]


def _version(key, sha, rows):
    return [VERSION, key, sha, rows]


def _metadata(key, rows):
    return {"source_url": URLS[key], "rows": len(rows), "parser": VERSION}


def store(c, key, raw, sha):
    if digest(raw) != sha:
        raise ValueError("Article 18 archive digest mismatch")
    rows = parse(key, raw)
    doc, new = document(c, key, "snapshot", _version(key, sha, rows), sha, _metadata(key, rows))
    if new:
        for row in rows:
            section(c, doc, row["locator"], canonical(row))
    return {"status": "OBSERVED", "document_id": doc, "raw_sha256": sha, "rows": len(rows)}


def _verified(c, raw_dir, key, sha):
    with gzip.open(Path(raw_dir) / (sha + ".gz"), "rb") as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or digest(raw) != sha:
        raise ValueError("unverified Article 18 archive digest")
    rows = parse(key, raw)
    head = c.execute("""
        SELECT d.id,d.fetched_at,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
        WHERE d.source_id=? AND s.url=? AND d.external_id='snapshot' AND d.raw_sha256=?
        ORDER BY d.fetched_at DESC,d.id LIMIT 1
    """, (key, URLS[key], sha)).fetchone()
    if head is None:
        raise ValueError("archive is not in SQLite")
    doc, fetched, fingerprint, metadata = head
    when = datetime.fromisoformat(fetched)
    expected = sorted((digest([doc, r["locator"]]), r["locator"], canonical(r)) for r in rows)
    actual = c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id", (doc,)).fetchall()
    if (when.utcoffset() is None or digest(_version(key, sha, rows)) != fingerprint
            or canonical(_metadata(key, rows)) != metadata or expected != actual):
        raise ValueError("archived Article 18 SQLite evidence differs")
    return rows, {"source_url": URLS[key], "raw_sha256": sha, "document_id": doc,
                  "fetched_at": when.isoformat(),
                  "sections": {r["locator"]: digest([doc, r["locator"]]) for r in rows}}


def _branch(previous, bureau, revised):
    previous_pct, bureau_pct, revised_pct, archived_pct = z3.Ints(
        "moj_predecessor_percent bureau_predecessor_percent published_amended_percent archive_branch_percent")
    dated_effective = z3.Bool("archive_has_dated_implementation")
    solver = z3.Solver()
    solver.set(timeout=5000)
    solver.add(previous_pct == previous, bureau_pct == bureau, revised_pct == revised,
               previous_pct == bureau_pct, previous_pct != revised_pct,
               z3.Not(dated_effective), archived_pct == z3.If(dated_effective, revised_pct, previous_pct))
    return solver, (archived_pct == previous, archived_pct == revised, dated_effective)


def lookup(c, raw_dir, new_sha, old_sha, bureau_sha, order_sha):
    shas = dict(zip(URLS, (new_sha, old_sha, bureau_sha, order_sha), strict=True))
    if any(not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha) for sha in shas.values()):
        raise ValueError("four exact lowercase archive SHA-256 values required")
    try:
        verified = {k: _verified(c, raw_dir, k, sha) for k, sha in shas.items()}
    except (OSError, EOFError, ValueError, zlib.error):
        return {"status": "ARCHIVE_UNAVAILABLE"}
    amended, activation = verified[NEW][0]
    old, = verified[OLD][0]
    bureau, = verified[BUREAU][0]
    order, = verified[ORDER][0]
    if (order["published_on"] != activation["amended_on"] or old["text"] != bureau["text"] or old["rate_pct"] == amended["rate_pct"]
            or old["amended_on"] >= activation["amended_on"]):
        return {"status": "SOURCE_DISAGREEMENT"}
    solver, claims = _branch(old["rate_pct"], bureau["rate_pct"], amended["rate_pct"])
    if tuple(solver.check(claim) for claim in claims) != (z3.sat, z3.unsat, z3.unsat):
        return {"status": "PROOF_FAILED"}
    return {"status": STATUS, "pcode": "N0050021", "article": 18,
            "amended_on": activation["amended_on"], "published_on": order["published_on"], "effective_on": None,
            "documented_predecessor_rate_pct": old["rate_pct"],
            "bureau_corroborated_rate_pct": bureau["rate_pct"],
            "published_amendment_rate_pct": amended["rate_pct"],
            "scope": SCOPE, "provenance": {k: {**v[1], "excerpts": v[0]} for k, v in verified.items()}}


def audit(c, run, report, raw_dir, record):
    if not all(report.get(k, {}).get("status") == "OBSERVED" for k in URLS):
        return {"status": "SOURCE_UNAVAILABLE", "missing": [k for k in URLS if report.get(k, {}).get("status") != "OBSERVED"]}
    result = lookup(c, raw_dir, *(report[k]["raw_sha256"] for k in URLS))
    if result["status"] != STATUS:
        return result
    refs = [evidence(c, p["document_id"], r["locator"], canonical(r), p["sections"][r["locator"]])
            for p in result["provenance"].values() for r in p["excerpts"]]
    # All branches carry the exact same articles, status row, Presidential Order and Bureau corroboration.
    previous = result["documented_predecessor_rate_pct"]
    solver, claims = _branch(previous, result["bureau_corroborated_rate_pct"], result["published_amendment_rate_pct"])
    checks = []
    for (name, expected), claim in zip(
        (("corroborated_predecessor", "SAT"), ("use_pending_amendment", "UNSAT"),
         ("assume_dated_activation", "UNSAT")), claims, strict=True
    ):
        solver.push()
        solver.add(claim)
        checks.append(record(c, run, "employment_amendment_diagnostic", name, solver, expected, refs, SCOPE))
        solver.pop()
    return {**result, "checks": checks}
