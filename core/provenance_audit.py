"""Check provenance fields without exposing source record values in reports."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import re
from urllib.parse import urlsplit


_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
_QUERY = """
    WITH located AS (
        SELECT document_id FROM document_sections WHERE trim(locator)<>'' GROUP BY document_id
        UNION
        SELECT e.document_id FROM evidence e
        LEFT JOIN document_sections s ON s.id=e.section_id AND s.document_id=e.document_id
        WHERE trim(e.locator)<>'' AND (e.section_id IS NULL OR s.id IS NOT NULL)
        GROUP BY e.document_id
    )
    SELECT d.source_id, s.url, d.sha256, d.raw_sha256, d.fetched_at, d.metadata,
           l.document_id IS NOT NULL, d.system_to IS NULL
    FROM documents d
    LEFT JOIN sources s ON s.id=d.source_id
    LEFT JOIN located l ON l.document_id=d.id
"""


def is_http_url(value):
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme in ("http", "https") and bool(url.hostname) and not url.username and not url.password
    except ValueError:
        return False


def is_dated(value):
    try:
        time = datetime.fromisoformat(value)
        return time.utcoffset() is not None
    except (ValueError, TypeError):
        return False


def audit(c):
    """A catalogue URL is not proof of the exact document or archived bytes."""
    historical = Counter()
    current = Counter()
    by_source = defaultdict(Counter)
    for sid, catalog_url, normalized_hash, raw_hash, fetched_at, metadata, located, active in c.execute(_QUERY):
        try:
            meta = json.loads(metadata)
        except (ValueError, TypeError):
            meta = {}
        exact = isinstance(meta, dict) and is_http_url(meta.get("source_url"))
        catalog = is_http_url(catalog_url)
        fields = ["documents", "document_url" if exact else "catalog_url_only" if catalog else "missing_url"]
        if not (_SHA256.fullmatch(normalized_hash or "") and _SHA256.fullmatch(raw_hash or "")):
            fields.append("missing_or_invalid_hash")
        if not is_dated(fetched_at):
            fields.append("missing_or_invalid_time")
        if not located:
            fields.append("missing_locator")
        if exact and len(fields) == 2:
            fields.append("complete_metadata")
        historical.update(fields)
        if active:
            current.update(fields)
            by_source[sid].update(fields)
    return {
        "scope": "all_retained_and_current_documents",
        "status": "COMPLETE_METADATA" if historical["documents"] and historical["documents"] == historical["complete_metadata"] else "INCOMPLETE_METADATA",
        "all_versions": dict(historical),
        "current_versions": dict(current),
        "current_by_source": {sid: dict(counts) for sid, counts in sorted(by_source.items())},
        "limitations": ["catalogue URL is not document URL", "hash shape does not prove raw archive read-back"],
    }
