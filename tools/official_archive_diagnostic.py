"""Check backup MOJ public archive age/coverage without ingesting it."""
from datetime import date, datetime
import hashlib
import io
import re
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo
from zipfile import ZipFile


MAX_XML = 160_000_000
FILES = {"law": "FalV.xml", "order": "MingLing.xml"}


def snapshot_date(value):
    m = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})(?:\s+.+)?", value or "")
    if not m:
        raise ValueError("missing or invalid official update date")
    return date(*(int(i) for i in m.groups()))


def inspect(raw, kind, as_of=None, *, consume_row=None):
    """Counts and provider update date are evidence, not freshness/coverage approval."""
    as_of = as_of or datetime.now(ZoneInfo("Asia/Taipei")).date()
    ids = set()
    articles = empty = 0
    with ZipFile(io.BytesIO(raw)) as archive:
        matches = [x for x in archive.infolist() if x.filename == FILES[kind]]
        if len(matches) != 1 or not 0 < matches[0].file_size <= MAX_XML:
            raise ValueError("bad official archive member")
        with archive.open(matches[0]) as f:
            # The known official files have a normal XML header followed by LAWS.
            header = f.peek(4096)[:4096]
            if not re.match(rb"(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>\s*)?<LAWS(?:\s|>)", header):
                raise ValueError("unexpected official XML header")
            tree = ET.iterparse(f, events=("start", "end"))
            _, root = next(tree)
            if root.tag != "LAWS":
                raise ValueError("wrong official XML root")
            updated = snapshot_date(root.get("UpdateDate"))
            age = (as_of - updated).days
            if age < 0:
                raise ValueError("official update date in the future")
            for event, row in tree:
                if event != "end" or row.tag != "法規":
                    continue
                parsed = urlsplit((row.findtext("法規網址") or "").strip())
                code = parse_qs(parsed.query).get("pcode", [])
                if parsed.scheme not in ("http", "https") or parsed.hostname != "law.moj.gov.tw" or len(code) != 1 or not re.fullmatch(r"[A-Za-z0-9]+", code[0]):
                    raise ValueError("invalid official law identifier")
                if code[0] in ids:
                    raise ValueError("duplicate official law identifier")
                ids.add(code[0])
                count = sum(bool((x.text or "").strip()) for x in row.iter("條文內容"))
                articles += count
                empty += not count
                if consume_row is not None:
                    consume_row(row, code[0])
                root.remove(row)
    if not ids or not articles:
        raise ValueError("empty official statute snapshot")
    return {
        "status": "ARCHIVE_PROBE_ONLY",
        "provider_update_date": updated.isoformat(),
        "as_of_taipei": as_of.isoformat(),
        "age_days": age,
        "laws": len(ids),
        "nonempty_articles": articles,
        "laws_without_articles": empty,
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "scope": "official archival backup; never promoted as a current snapshot",
    }
