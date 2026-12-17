"""Offline archive-to-SQLite-to-Z3 diagnostic. Never touches the live database."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from core.corpus_reconciliation import reconcile
from core.db import canonical, check, connect, source
from core.legal_numeric import evaluate_caps, store_caps
from core.pipeline import laws
from core.rehydrate import reload_solver_models
from core.usability import record
from tools.official_archive_diagnostic import inspect

MAX_ZIP = 128 * 1024 * 1024
ARCHIVE_URLS = {
    "law": "https://sendlaw.moj.gov.tw/PublicData/GetFile.ashx?AuData=CF&DType=XML",
    "order": "https://sendlaw.moj.gov.tw/PublicData/GetFile.ashx?AuData=CM&DType=XML",
}


def replay(raw, kind, expected_sha256):
    if kind not in ARCHIVE_URLS:
        raise ValueError("unknown corpus kind")
    if not 0 < len(raw) <= MAX_ZIP:
        raise ValueError("official archive is empty or exceeds size limit")
    raw_sha = hashlib.sha256(raw).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256 or "") or expected_sha256 != raw_sha:
        raise ValueError("official archive digest mismatch")

    rows = []

    def normalize(row, code):
        def field(name):
            return (row.findtext(name) or "").strip()
        rows.append({
            "LawPCode": code, "LawName": field("法規名稱"), "LawURL": field("法規網址"),
            "LawModifiedDate": field("最新異動日期"), "LawAbandonNote": row.findtext("廢止註記"),
            "LawArticles": [{"ArticleNo": (a.findtext("條號") or "").strip(),
                             "ArticleContent": a.findtext("條文內容") or ""}
                            for a in row.findall("法規內容/條文")
                            if (a.findtext("條文內容") or "").strip()],
        })

    archive = inspect(raw, kind, consume_row=normalize)
    normalized = canonical(rows).encode("utf-8")
    normalized_sha = hashlib.sha256(normalized).hexdigest()
    run = "historical-xml-" + raw_sha[:16]
    with closing(connect(":memory:")) as c:
        source(c, kind, ARCHIVE_URLS[kind], "official archival law data")
        laws(c, kind, normalized, raw_sha)
        if c.execute("SELECT count(*) FROM documents WHERE raw_sha256=?", (raw_sha,)).fetchone()[0] != archive["laws"]:
            raise ValueError("archival source hash missing in database documents")
        matched = reconcile(c, run, kind, normalized, normalized_sha)
        if (matched["status"] != "MATCH" or matched["matched_laws"] != archive["laws"] or
                matched["matched_articles"] != archive["nonempty_articles"]):
            raise ValueError("archive counts do not match reconciled versions and articles")
        extracted = store_caps(c, run)
        models = evaluate_caps(c, run, record)
        rebuilt = reload_solver_models(c, run)
        if extracted["facts"] and (models["status"] != "PARTIAL_Z3" or rebuilt["status"] != "PASS"
                or models["guarded_facts_loaded"] != extracted["facts"]
                or rebuilt["reloaded"] != len(models["checks"])):
            raise ValueError("archival numeric models did not round-trip")
        check(c)
    return {
        "status": "HISTORICAL_REPLAY_ONLY", "kind": kind,
        "scope": "offline historical snapshot; no claim of legal applicability, profit, or production acceptance",
        "provider_update_date": archive["provider_update_date"], "archive_sha256": raw_sha,
        "normalized_sha256": normalized_sha, "matched_laws": matched["matched_laws"],
        "matched_articles": matched["matched_articles"], "guarded_facts": extracted["facts"],
        "models_reloaded": rebuilt["reloaded"],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=sorted(ARCHIVE_URLS))
    p.add_argument("archive", type=Path)
    p.add_argument("--sha256", required=True, help="expected SHA-256 of original ZIP bytes")
    args = p.parse_args()
    try:
        with args.archive.open("rb") as f:
            report = replay(f.read(MAX_ZIP + 1), args.kind, args.sha256)
    except (ValueError, OSError, BadZipFile, ParseError) as exc:
        p.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
