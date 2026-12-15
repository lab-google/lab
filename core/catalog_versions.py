"""Version government data catalogue entries without copying contact fields."""
from collections import Counter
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

def update(c,rows,raw_hash):
    # Duplicate catalogue rows can represent different download formats/URLs.
    # Preserve the distinct public field sets under their stable dataset ID.
    grouped={}
    for row in rows:
        key=(row.get("資料集識別碼") or "").strip()
        if not key or not key.isdigit():raise ValueError("missing dataset identifier")
        public={k:(row.get(k) or "").strip() for k in FIELDS}
        grouped.setdefault(key,{})[digest(public)]=public
    if not grouped:raise ValueError("empty dataset catalog")
    for sql in DDL.strip().split(";"):
        if sql.strip():c.execute(sql)
    previous={k:(h,t) for k,h,t in c.execute("SELECT dataset_id,version_hash,first_seen FROM catalog_dataset_versions WHERE system_to IS NULL")}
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
            "scope":"observed catalogue changes; not_seen is not proof of dataset deletion"}
