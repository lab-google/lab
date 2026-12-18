"""Version government data catalogue entries without copying contact fields."""
from collections import Counter
import csv,io,re
from core.db import canonical,digest,now

DDL="""CREATE TABLE IF NOT EXISTS catalog_dataset_versions(
 dataset_id TEXT NOT NULL, version_hash TEXT NOT NULL, fields TEXT NOT NULL,
 first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,system_to TEXT,
 PRIMARY KEY(dataset_id,version_hash,first_seen));
CREATE INDEX IF NOT EXISTS catalog_active ON catalog_dataset_versions(dataset_id,system_to);
CREATE TABLE IF NOT EXISTS catalog_observations(
 raw_sha256 TEXT PRIMARY KEY, observed_at TEXT NOT NULL, rows INTEGER NOT NULL);
"""
FIELDS=("資料集識別碼","資料集名稱","資料提供屬性","服務分類","品質檢測","檔案格式",
        "資料下載網址","編碼格式","資資料集上架方式","資料集描述","主要欄位說明",
        "提供機關","更新頻率","授權方式","相關網址","計費方式","上架日期","詮釋資料更新時間","備註","資料量")

# A small fixture/bootstrapping catalogue may legitimately move by large
# percentages. Once this nationwide feed has a substantial accepted base,
# require retention from that actual ID set, not just a superficially large file.
MIN_PROTECTED_CATALOG=1000

class CatalogRejected(ValueError):
    def __init__(self,reason,coverage=None):
        super().__init__(reason)
        self.coverage=coverage


def read_csv(raw,raw_hash):
    if digest(raw)!=raw_hash:raise CatalogRejected("catalog raw digest mismatch")
    try:
        reader=csv.reader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
        names=next(reader,[])
        if len(names)!=len(set(names)) or not {"資料集識別碼","資料集名稱","資料下載網址","提供機關"}<=set(names):
            raise CatalogRejected("unknown catalog columns")
        rows=[]
        for row in reader:
            if not row:continue
            if len(row)!=len(names):raise CatalogRejected("invalid catalog row width")
            rows.append(dict(zip(names,row)))
        if not rows or not any(re.search(r"https?://",r.get("資料下載網址","")) for r in rows):
            raise CatalogRejected("empty or unlinked catalog")
        return rows
    except (csv.Error,UnicodeError) as exc:
        raise CatalogRejected("invalid catalog CSV") from exc


def catalogue_coverage(previous,incoming):
    prior,new=len(previous),len(incoming);overlap=len(previous&incoming)
    required=(9*prior+9)//10 if prior>=MIN_PROTECTED_CATALOG else 0
    return {"previous_unique_ids":prior,"incoming_unique_ids":new,"retained_unique_ids":overlap,
            "required_retained_unique_ids":required}


def update(c,rows,raw_hash):
    # Duplicate catalogue rows can represent different download formats/URLs.
    # Preserve the distinct public field sets under their stable dataset ID.
    grouped={}
    for row in rows:
        key=(row.get("資料集識別碼") or "").strip()
        if not re.fullmatch(r"[0-9]+",key):raise CatalogRejected("missing dataset identifier")
        public={k:(row.get(k) or "").strip() for k in FIELDS}
        grouped.setdefault(key,{})[digest(public)]=public
    if not grouped:raise ValueError("empty dataset catalog")
    for sql in DDL.strip().split(";"):
        if sql.strip():c.execute(sql)
    previous={k:(h,t) for k,h,t in c.execute("SELECT dataset_id,version_hash,first_seen FROM catalog_dataset_versions WHERE system_to IS NULL")}
    coverage=catalogue_coverage(set(previous),set(grouped))
    observed=c.execute("SELECT raw_sha256 FROM catalog_observations ORDER BY observed_at DESC,rowid DESC LIMIT 1").fetchone()
    if (observed and observed[0]!=raw_hash and
            c.execute("SELECT 1 FROM catalog_observations WHERE raw_sha256=?",(raw_hash,)).fetchone()):
        raise CatalogRejected("catalog older snapshot replay",coverage)
    if coverage["retained_unique_ids"]<coverage["required_retained_unique_ids"]:
        raise CatalogRejected("catalog identifier coverage dropped sharply",coverage)
    # All state transitions are after structural, temporal, and coverage checks.
    stamp=now();changes=Counter()
    for key,versions in grouped.items():
        fields=[versions[h] for h in sorted(versions)]
        h=digest(fields)
        old=previous.get(key)
        if old and old[0]==h:
            c.execute("UPDATE catalog_dataset_versions SET last_seen=? WHERE dataset_id=? AND version_hash=? AND first_seen=?",(stamp,key,h,old[1]))
            changes["unchanged"]+=1
            continue
        if old:
            c.execute("UPDATE catalog_dataset_versions SET system_to=? WHERE dataset_id=? AND system_to IS NULL",(stamp,key))
            changes["changed"]+=1
        else:changes["new_or_returned"]+=1
        c.execute("INSERT INTO catalog_dataset_versions VALUES(?,?,?,?,?,NULL)",(key,h,canonical(fields),stamp,stamp))
    for key in previous.keys()-grouped.keys():
        c.execute("UPDATE catalog_dataset_versions SET system_to=? WHERE dataset_id=? AND system_to IS NULL",(stamp,key))
        changes["not_seen"]+=1
    c.execute("INSERT OR IGNORE INTO catalog_observations VALUES(?,?,?)",(raw_hash,stamp,len(rows)))
    return {"datasets":len(grouped),"previous_datasets":len(previous),"changes":dict(changes),
            "distinct_snapshots":c.execute("SELECT count(*) FROM catalog_observations").fetchone()[0],
            "coverage":coverage,
            "scope":"observed catalogue changes; not_seen is not proof of dataset deletion"}
