"""Discover relevant official public datasets, not assumed profitable opportunities."""
import csv
import gzip
import hashlib
import io
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests

URL = "https://data.gov.tw/datasets/export/csv"
LIMIT = 256 * 1024 * 1024
OUT = Path("out")
TOPICS = {
    "law": r"法規|法令|法律|行政規則|解釋令|法規命令",
    "procurement": r"招標|決標|標案|政府採購|採購預告",
    "benefits": r"補助|獎勵|津貼|退稅|減免|租稅優惠",
    "invoice": r"統一發票|電子發票|發票中獎",
    "lottery": r"公益彩券|運動彩券|大樂透|威力彩",
    "finance": r"信用卡|銀行利率|外匯|證券|股票|交易所|虛擬資產|基金|ETF",
    "commerce": r"商品價格|市場行情|批發價格|零售價格|公開標售|拍賣",
}

def analyze(raw):
    csv.field_size_limit(8 * 1024 * 1024)
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    required = {"資料集識別碼", "資料集名稱", "資料集描述", "資料下載網址"}
    if not required.issubset(reader.fieldnames or []):
        raise ValueError("official CSV schema differs from expected columns")
    found = {}
    total = 0
    for row in reader:
        total += 1
        ident = (row.get("資料集識別碼") or "").strip()
        title = (row.get("資料集名稱") or "").strip()
        if not ident.isdecimal() or not title:
            continue
        desc = row.get("資料集描述") or ""
        tags = []
        evidence = {}
        for topic, pattern in TOPICS.items():
            match = re.search(pattern, title + "\n" + desc, re.I)
            if match:
                tags.append(topic)
                evidence[topic] = match.group(0)
        if not tags:
            continue
        item = {
            "id": ident, "title": title,
            "official_page": "https://data.gov.tw/dataset/" + ident,
            "provider": row.get("提供機關") or "",
            "format": row.get("檔案格式") or "",
            "resource_url": row.get("資料下載網址") or "",
            "updated": row.get("詮釋資料更新時間") or "",
            "billing": row.get("計費方式") or "",
            "license": row.get("授權方式") or "",
            "topics": tags, "matched_text": evidence,
            "status": "SOURCE_CANDIDATE_ONLY",
        }
        found.setdefault(ident, []).append(item)
    counts = Counter(topic for rows in found.values()
                     for topic in set(t for row in rows for t in row["topics"]))
    if not total:
        raise ValueError("empty official catalog")
    return {"rows_scanned": total, "unique_candidates": len(found),
            "topic_counts": dict(counts), "candidates": found,
            "confirmed_profit": None,
            "limitations": ["keyword classification of official metadata only",
                            "no underlying resources fetched or verified",
                            "no profitability or legal eligibility conclusion"]}

def run():
    OUT.mkdir(exist_ok=True)
    meta = {"source": URL, "collected_at": datetime.now(timezone.utc).isoformat()}
    try:
        with requests.get(URL, timeout=(10, 90), stream=True,
                          headers={"User-Agent":"LAB public data research/0.3"}) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > LIMIT:
                    raise ValueError("catalog exceeds download limit")
        raw = bytes(data)
        digest = hashlib.sha256(raw).hexdigest()
        path = OUT / "raw" / (digest + ".gz")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(raw, mtime=0))
        meta.update(sha256=digest, snapshot="raw/"+path.name, bytes=len(raw))
        result = dict(meta, status="PARSED", **analyze(raw))
    except Exception as exc:
        result = dict(meta, status="FAILED", error=str(exc)[:240])
    (OUT/"government_discovery.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {k:result[k] for k in ("status", "rows_scanned", "unique_candidates", "topic_counts") if k in result}
    print("GOVERNMENT_DISCOVERY " + json.dumps(summary, ensure_ascii=False))
    return 0 if result["status"] == "PARSED" else 1

def self_test():
    raw = ("資料集識別碼,資料集名稱,資料集描述,資料下載網址\n"
           "1,政府招標資料,公告,https://example.org/a\n"
           "1,政府招標資料,公告,https://example.org/b\n"
           "2,電子發票,中獎,https://example.org/c\n"
           "3,天氣,氣溫,https://example.org/d\n").encode()
    result = analyze(raw)
    assert result["rows_scanned"] == 4
    assert result["unique_candidates"] == 2
    assert result["topic_counts"] == {"procurement":1, "invoice":1}
    assert result["confirmed_profit"] is None
    try:
        analyze(b"wrong,header\n1,2\n")
    except ValueError:
        pass
    else:
        raise AssertionError("schema drift must fail closed")
    print("Discovery self-test passed")

if __name__ == "__main__":
    if "--self-test" in sys.argv:
        self_test()
    else:
        raise SystemExit(run())
