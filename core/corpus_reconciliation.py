"""Independent source-to-database reconciliation and version observations.

Compare complete official snapshots against persisted records. Source listing
is not a legal opinion about effective dates. Missing data is not repeal.
"""
import gzip,io,json,zipfile,re,hashlib
from collections import Counter
from datetime import datetime, timezone
from core.db import canonical,digest,now,task

DDL="""
CREATE TABLE IF NOT EXISTS corpus_observations(
 run_id TEXT NOT NULL,law_id TEXT NOT NULL REFERENCES laws(id),
 document_id TEXT NOT NULL REFERENCES documents(id),raw_sha256 TEXT NOT NULL,
 observed_at TEXT NOT NULL,listed_status TEXT NOT NULL,
 PRIMARY KEY(run_id,law_id));
CREATE INDEX IF NOT EXISTS corpus_observation_law ON corpus_observations(law_id,observed_at);
CREATE TABLE IF NOT EXISTS corpus_article_receipts(
 document_id TEXT PRIMARY KEY REFERENCES documents(id),
 article_digest TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS corpus_reconciliation_issues(
 run_id TEXT NOT NULL,kind TEXT NOT NULL,object_id TEXT NOT NULL,reason TEXT NOT NULL,
 PRIMARY KEY(run_id,kind,object_id,reason));
"""
def source_listing_status(row):
    """Only a nonblank textual official note changes source listing status."""
    note=row.get("LawAbandonNote")
    if note is not None and not isinstance(note,str):
        raise ValueError("invalid law abandonment note")
    return "REPEALED_OR_UNKNOWN" if note and note.strip() else "LISTED"


def source_rows(raw):
    if raw.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            files=[n for n in z.infolist() if n.filename.lower().endswith(".json") and n.file_size<=300_000_000]
            if len(files)!=1:raise ValueError("unexpected official archive")
            raw=z.read(files[0])
    data=json.loads(raw.decode("utf-8-sig"))
    rows=data if isinstance(data,list) else data.get("Laws",data.get("laws"))
    if not isinstance(rows,list) or not rows:raise ValueError("missing law records")
    return rows

def setup(c):
    for sql in DDL.strip().split(";"):
        if sql.strip():c.execute(sql)

def _article_digest(document_id,document_sha,rows):
    return digest(["corpus_articles_v1",document_id,document_sha,sorted(rows)])


def reconcile(c,run,kind,raw,expected_sha):
    setup(c)
    if hashlib.sha256(raw).hexdigest()!=expected_sha:raise ValueError("official archive digest mismatch")
    if kind not in ("law","order"):raise ValueError("corpus kind")
    rows=source_rows(raw)
    db_laws={r[0]:r[1:] for r in c.execute("""SELECT l.id,l.name,l.url,l.latest_document_id,l.status,d.sha256,d.system_to,d.source_id,d.external_id
       FROM laws l JOIN documents d ON d.id=l.latest_document_id WHERE l.kind=?""",(kind,))}
    article_map={};detached=set()
    for lid,doc,section_doc,number,locator,txt in c.execute("""
        SELECT l.id,a.document_id,s.document_id,a.article_no,s.locator,s.text
        FROM law_articles a JOIN laws l ON l.id=a.law_id LEFT JOIN document_sections s ON s.id=a.section_id
        WHERE l.kind=? AND a.document_id=l.latest_document_id""",(kind,)):
        if section_doc!=doc:
            detached.add(lid)
            continue
        article_map.setdefault(lid,[]).append((number,locator,txt))
    issues=Counter();seen=set();source_articles=0;matched_articles=0;matched_laws=0
    stamp=now()
    def issue(obj,why):
        issues[why]+=1
        c.execute("INSERT OR IGNORE INTO corpus_reconciliation_issues VALUES(?,?,?,?)",(run,kind,obj,why))
    for r in rows:
        code=r.get("LawPCode") or r.get("PCode") or r.get("LawURL")
        if not code:raise ValueError("missing official identifier")
        lid=digest([kind,code])
        if lid in seen:issue(lid,"duplicate_source_law");continue
        seen.add(lid)
        expected=[(str(a.get("ArticleNo") or i),str(i)+":"+str(a.get("ArticleNo") or i),a.get("ArticleContent")) for i,a in enumerate(r.get("LawArticles") or []) if a.get("ArticleContent")]
        source_articles+=len(expected)
        entry=db_laws.get(lid)
        if entry is None:issue(lid,"missing_law");continue
        name,url,doc,status,h,closed,source,identity=entry
        ok=True
        if name!=r.get("LawName") or (r.get("LawURL") and url!=r["LawURL"]):
            issue(lid,"law_identity_mismatch");ok=False
        if h!=digest(r) or closed is not None:
            issue(lid,"document_version_mismatch");ok=False
        expected_status=source_listing_status(r)
        if status!=expected_status:
            issue(lid,"listing_status_mismatch");ok=False
        owns_document=source==kind and identity==lid
        if not owns_document:
            issue(lid,"document_source_identity_mismatch");ok=False
        if lid in detached:
            issue(lid,"article_section_document_mismatch");ok=False
        actual=article_map.get(lid,[])
        e=Counter(expected);a=Counter(actual)
        if owns_document:
            matched_articles+=sum((e&a).values())
        if e!=a:
            issue(lid,"article_content_or_count_mismatch");ok=False
        if ok:
            matched_laws+=1
            c.execute("INSERT OR REPLACE INTO corpus_observations VALUES(?,?,?,?,?,?)",(run,lid,doc,expected_sha,stamp,status))
            c.execute("INSERT OR IGNORE INTO corpus_article_receipts VALUES(?,?)",
                      (doc,_article_digest(doc,h,expected)))
    missing=sorted(set(db_laws)-seen)
    for lid in missing:
        if db_laws[lid][3]!="NOT_SEEN":issue(lid,"missing_from_snapshot_not_flagged")
    return {"status":"MATCH" if not issues else "MISMATCH","source_laws":len(rows),"matched_laws":matched_laws,
            "source_nonempty_articles":source_articles,"matched_articles":matched_articles,
            "previous_laws_not_seen":len(missing),"issues":dict(issues),"raw_sha256":expected_sha,
            "scope":"complete source snapshot reconciliation, not independent legal effect or all historical versions"}

def from_archive(c,run,report,raw_directory):
    from pathlib import Path
    results={}
    for kind in ("law","order"):
        info=report.get(kind,{})
        if info.get("status")!="IMPORTED":
            results[kind]={"status":"UNAVAILABLE","reason":"current source not imported"};continue
        h=info["raw_sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}",h):raise ValueError("invalid digest")
        try:
            with gzip.open(Path(raw_directory)/(h+".gz"),"rb") as f:
                raw=f.read(160_000_001)
            if len(raw)>160_000_000:raise ValueError("raw bound")
            results[kind]=reconcile(c,run,kind,raw,h)
        except (OSError,ValueError,KeyError,TypeError) as e:
            results[kind]={"status":"FAILED","error":type(e).__name__}
    result={"status":"MATCH" if all(x["status"]=="MATCH" for x in results.values()) else "INCOMPLETE","corpora":results}
    task(c,run,"corpus_reconciliation",result["status"],result)
    return result

def _instant(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is None:
            raise ValueError
        return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("known-at and observation timestamps require an explicit UTC offset") from exc


def history(c, law_id, *, known_at=None, article=None):
    """Return verified observations known by the chosen system instant.

    Legal effective dates are separate. Later ingestion, verification and
    supersession must not leak into a historical reconstruction.
    """
    cutoff = _instant(known_at) if known_at is not None else None
    if article is not None:
        if not isinstance(article, str) or not article.strip() or len(article) > 100:
            raise ValueError("article requires an exact nonempty source label of at most 100 characters")
        article = article.strip()
    by_document = {}
    receipts_exist = article is not None and c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='corpus_article_receipts'").fetchone() is not None
    result = []
    for run, doc, h, stamp, status, dh, start, end, meta in c.execute("""
        SELECT o.run_id,o.document_id,o.raw_sha256,o.observed_at,o.listed_status,
               d.sha256,d.fetched_at,d.system_to,d.metadata
        FROM corpus_observations o JOIN documents d ON d.id=o.document_id
        WHERE o.law_id=? ORDER BY o.observed_at,o.run_id
        """, (law_id,)):
        if cutoff is not None:
            if max(_instant(stamp), _instant(start)) > cutoff:
                continue
            if end is not None and _instant(end) > cutoff:
                end = None
        row={"run":run,"document_id":doc,"archive_sha256":h,"observed_at":stamp,
                       "listed_status":status,"document_sha256":dh,"system_from":start,
                       "system_to":end,"metadata":json.loads(meta)}
        if article is not None:
            if doc not in by_document:
                receipt = c.execute("SELECT article_digest FROM corpus_article_receipts WHERE document_id=?",
                                    (doc,)).fetchone() if receipts_exist else None
                integrity,sections="MISSING_RECEIPT",[]
                if receipt:
                    stored=c.execute("""
                        SELECT a.article_no,s.locator,s.text,s.id
                        FROM law_articles a
                        JOIN document_sections s ON s.id=a.section_id AND s.document_id=a.document_id
                        WHERE a.law_id=? AND a.document_id=?
                        ORDER BY s.locator,s.id
                        """, (law_id,doc)).fetchall()
                    integrity="UNVERIFIED"
                    if (all(sid==digest([doc,loc]) for _,loc,_,sid in stored)
                            and _article_digest(doc,dh,[item[:3] for item in stored])==receipt[0]):
                        integrity="VERIFIED"
                        sections=[{"section_id":sid,"locator":loc,"text":txt}
                                  for label,loc,txt,sid in stored if label==article]
                by_document[doc]={"label":article,"sections":sections,"integrity":integrity}
            row["article"]=by_document[doc]
        result.append(row)
    if cutoff is not None:
        result.sort(key=lambda r: (_instant(r["observed_at"]), r["run"]))
    return result
