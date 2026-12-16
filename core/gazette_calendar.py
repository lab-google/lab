"""Publication and explicitly listed comment dates. Not effective-law dates."""
from collections import Counter
from datetime import date, datetime
import json
import re
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import z3

from core.db import canonical, digest, document, evidence, section

KEY = "gazette_daily"
URL = "https://gazette.nat.gov.tw/egFront/OpenData/downloadXML.jsp"
CATALOG = "https://data.gov.tw/dataset/5959"
FIELDS = ("MetaId", "Doc_Style_LName", "Doc_Style_SName", "GazetteId", "Title",
          "PubGovName", "Date_Created", "Date_Published", "Comment_Deadline",
          "Comment_Days", "GazetteHTML")
SCOPE = ("Taipei calendar-date evidence from a daily gazette snapshot; the listed "
         "deadline day and signed calendar distance do not imply a cutoff time, business days, an effective law, or complete public coverage")


def store(c, raw, sha):
    try:
        text = raw.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
            raise ValueError("invalid gazette XML")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as exc:
        raise ValueError("invalid gazette XML") from exc
    if root.tag != "Gazette" or not len(root) or len(root) > 5000:
        raise ValueError("unknown gazette schema")
    rows = []
    for node in root:
        if node.tag != "Record" or any(len(node.findall(f)) != 1 for f in ("MetaId", "Date_Published", "Title")) or any(
                len(node.findall(f)) > 1 for f in FIELDS):
            raise ValueError("unknown gazette schema")
        rows.append({k: (node.findtext(k) or "").strip() for k in FIELDS})
    doc, new = document(c, KEY, "snapshot", [2, sha, rows], sha, {"catalog": CATALOG, "source_url": URL, "rows": len(rows)})
    if new:
        for i, row in enumerate(rows):
            section(c, doc, f"Record[{i+1}]:{row['MetaId']}", canonical(row))
    return {"status": "OBSERVED", "rows": len(rows), "raw_sha256": sha, "document_id": doc, "semantic_rules": 0}


def roc(value):
    match = re.fullmatch(r"中華民國\s*([0-9]{1,3})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日", value)
    if not match:
        raise ValueError("invalid ROC date")
    year, month, day = map(int, match.groups())
    if year < 1:
        raise ValueError("invalid ROC year")
    return date(year+1911, month, day)


def evaluate(c, run, report, record, *, as_of=None):
    source = report.get(KEY, {})
    if source.get("status") != "OBSERVED":
        return {"status": "SOURCE_UNAVAILABLE", "checks": []}
    docs = c.execute("SELECT id,metadata,sha256 FROM documents WHERE source_id=? AND id=? AND raw_sha256=?",
                     (KEY, source.get("document_id"), source.get("raw_sha256"))).fetchall()
    if len(docs) != 1:
        return {"status": "SOURCE_UNAVAILABLE", "checks": []}
    doc, metadata, archive_digest = docs[0]
    cutoff = date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo("Asia/Taipei")).date()
    try:
        expected = json.loads(metadata)["rows"]
        snapshots = [(sec, loc, text, json.loads(text)) for sec, loc, text in c.execute(
            "SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY locator", (doc,))]
        if type(expected) is not int or not 1 <= expected <= 5000 or len(snapshots) != expected:
            raise ValueError("incomplete archive")
        indexed = {}
        for _, loc, _, row in snapshots:
            hit = re.fullmatch(r"Record\[([1-9][0-9]*)\]:(.*)", loc)
            if (not hit or set(row) != set(FIELDS) or any(not isinstance(row[f], str) for f in FIELDS)
                    or hit[2] != row["MetaId"]):
                raise ValueError("invalid archive locator")
            indexed[int(hit[1])] = row
        if set(indexed) != set(range(1, expected+1)) or len(indexed) != len(snapshots):
            raise ValueError("incomplete archive positions")
        if digest([2, source["raw_sha256"], [indexed[i] for i in range(1, expected+1)]]) != archive_digest:
            raise ValueError("gazette archive content mismatch")
    except (KeyError, TypeError, ValueError):
        return {"status": "SOURCE_INCOMPLETE", "checks": []}
    ids = Counter(row["MetaId"] for _, _, _, row in snapshots)
    counts, excluded, by_day = Counter(), Counter(), Counter()
    checks, notices = [], []
    for sec, loc, text, row in snapshots:
        id = row["MetaId"]
        if not re.fullmatch(r"[1-9][0-9]{0,12}", id) or ids[id] != 1 or not row["Title"]:
            excluded["missing_or_nonunique_identity"] += 1
            continue
        try:
            published = roc(row["Date_Published"])
        except ValueError:
            excluded["invalid_publication_date"] += 1
            continue
        if published > cutoff:
            excluded["future_publication"] += 1
            continue
        by_day[published.isoformat()] += 1
        if not row["Comment_Deadline"]:
            counts["no_deadline_listed"] += 1
            continue
        try:
            end = roc(row["Comment_Deadline"])
            raw_days = row["Comment_Days"]
            if end <= published or (raw_days and (not re.fullmatch(r"[0-9]{1,4}", raw_days)
                              or int(raw_days) != (end - published).days)):
                raise ValueError("conflicting dates")
        except ValueError:
            excluded["invalid_or_inconsistent_deadline"] += 1
            continue
        p, d, query, remaining = z3.Ints("official_publication_day listed_deadline_day query_calendar_day signed_days_until_deadline")
        window, elapsed = z3.Ints("listed_window_days elapsed_since_publication_days")
        days_until = (end - cutoff).days
        window_days, elapsed_days = (end - published).days, (cutoff - published).days
        label = "before_deadline_day" if cutoff < end else ("deadline_day" if cutoff == end else "after_deadline_day")
        categories = {"before_deadline_day": remaining > 0, "deadline_day": remaining == 0, "after_deadline_day": remaining < 0}
        matches_calendar = z3.And(categories[label], remaining == days_until,
                                  window == window_days, elapsed == elapsed_days,
                                  window == elapsed + remaining)
        ev = evidence(c, doc, loc, text, sec)
        for name, condition, expected in (("stated", matches_calendar, "SAT"),
                                          ("opposite", z3.Not(matches_calendar), "UNSAT")):
            solver = z3.Solver()
            solver.add(p == published.toordinal(), d == end.toordinal(), query == cutoff.toordinal(),
                       p <= query, d > p, remaining == d - query, window == d - p,
                       elapsed == query - p, condition)
            checks.append(record(c, run, KEY, f"{id}:{cutoff}:{name}", solver, expected, [ev], SCOPE))
        counts[label] += 1
        notices.append({"meta_id": id, "published": str(published), "listed_deadline": str(end),
                        "as_of_relation": label, "signed_calendar_days_until_deadline": days_until,
                        "calendar_days_from_publication_to_deadline": window_days,
                        "calendar_days_since_publication": elapsed_days, "evidence": ev})
    status = "DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else (
        "FAILED" if checks else ("INVENTORY_ONLY" if by_day else "NO_MODEL"))
    return {"status": status, "scope": SCOPE, "as_of_date": str(cutoff),
            "raw_sha256": source["raw_sha256"], "publication_dates": dict(by_day),
            "counts": dict(counts), "excluded": dict(excluded), "notices": notices, "checks": checks}
