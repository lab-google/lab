"""Persistent source and rule store. All writes are local, one writer."""
import hashlib, json, sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,url TEXT NOT NULL,domain TEXT NOT NULL,license TEXT,updated_at TEXT,status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_links(source_id TEXT REFERENCES sources(id),url TEXT NOT NULL,title TEXT,first_seen TEXT,last_seen TEXT,PRIMARY KEY(source_id,url));
CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(id),external_id TEXT NOT NULL,sha256 TEXT NOT NULL,raw_sha256 TEXT NOT NULL,fetched_at TEXT NOT NULL,system_to TEXT,valid_from TEXT,valid_to TEXT,metadata TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS documents_lookup ON documents(source_id,external_id,system_to);
CREATE TABLE IF NOT EXISTS document_sections(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),locator TEXT NOT NULL,text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS laws(id TEXT PRIMARY KEY,kind TEXT NOT NULL,name TEXT NOT NULL,url TEXT NOT NULL,latest_document_id TEXT NOT NULL REFERENCES documents(id),last_seen TEXT NOT NULL,status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS law_articles(id TEXT PRIMARY KEY,law_id TEXT NOT NULL REFERENCES laws(id),document_id TEXT NOT NULL REFERENCES documents(id),article_no TEXT NOT NULL,section_id TEXT NOT NULL REFERENCES document_sections(id));
CREATE INDEX IF NOT EXISTS article_lookup ON law_articles(law_id,article_no);
CREATE INDEX IF NOT EXISTS laws_latest_doc ON laws(latest_document_id,status);
CREATE INDEX IF NOT EXISTS article_document ON law_articles(document_id);
CREATE TABLE IF NOT EXISTS entities(id TEXT PRIMARY KEY,kind TEXT NOT NULL,name TEXT NOT NULL,metadata TEXT);
CREATE TABLE IF NOT EXISTS resources(id TEXT PRIMARY KEY,entity_id TEXT REFERENCES entities(id),unit TEXT NOT NULL,metadata TEXT);
CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),section_id TEXT REFERENCES document_sections(id),locator TEXT NOT NULL,excerpt TEXT,verified INTEGER NOT NULL CHECK(verified IN (0,1)));
CREATE INDEX IF NOT EXISTS evidence_section ON evidence(section_id);
CREATE TABLE IF NOT EXISTS rules(id TEXT PRIMARY KEY,source_id TEXT NOT NULL REFERENCES sources(id),evidence_id TEXT NOT NULL REFERENCES evidence(id),kind TEXT NOT NULL,ir TEXT NOT NULL,status TEXT NOT NULL,system_from TEXT NOT NULL,system_to TEXT,valid_from TEXT,valid_to TEXT);
CREATE INDEX IF NOT EXISTS rules_evidence ON rules(evidence_id);
CREATE TABLE IF NOT EXISTS rule_conditions(id INTEGER PRIMARY KEY,rule_id TEXT NOT NULL REFERENCES rules(id),predicate TEXT NOT NULL,status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rule_effects(id INTEGER PRIMARY KEY,rule_id TEXT NOT NULL REFERENCES rules(id),resource_id TEXT NOT NULL REFERENCES resources(id),role TEXT NOT NULL,amount TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rule_restrictions(id INTEGER PRIMARY KEY,rule_id TEXT NOT NULL REFERENCES rules(id),kind TEXT NOT NULL,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rule_relations(id INTEGER PRIMARY KEY,rule_id TEXT NOT NULL REFERENCES rules(id),related_rule_id TEXT NOT NULL REFERENCES rules(id),relation TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS market_prices(id TEXT PRIMARY KEY,resource_id TEXT NOT NULL REFERENCES resources(id),evidence_id TEXT NOT NULL REFERENCES evidence(id),observed_at TEXT NOT NULL,price TEXT NOT NULL,side TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS market_depth(id TEXT PRIMARY KEY,price_id TEXT NOT NULL REFERENCES market_prices(id),quantity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS opportunities(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,status TEXT NOT NULL,principal TEXT,net TEXT,details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS opportunity_steps(id INTEGER PRIMARY KEY,opportunity_id TEXT NOT NULL REFERENCES opportunities(id),step INTEGER NOT NULL,rule_id TEXT REFERENCES rules(id),details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS solver_results(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,status TEXT NOT NULL,model TEXT NOT NULL,details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,kind TEXT NOT NULL,status TEXT NOT NULL,details TEXT NOT NULL,created_at TEXT NOT NULL);
"""
TABLES=("sources","source_links","documents","document_sections","laws","law_articles","entities","resources","evidence","rules","rule_conditions","rule_effects","rule_restrictions","rule_relations","market_prices","market_depth","opportunities","opportunity_steps","solver_results","tasks")

def now(): return datetime.now(timezone.utc).isoformat()
def canonical(x): return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),default=str)
def digest(x): return hashlib.sha256(x if isinstance(x,bytes) else canonical(x).encode()).hexdigest()

def connect(path):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path);c.executescript(SCHEMA);return c

def source(c,id,url,domain,status="FETCHED",license=None):
    c.execute("INSERT INTO sources VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET url=excluded.url,updated_at=excluded.updated_at,status=excluded.status",(id,url,domain,license,now(),status))

def document(c,source_id,external_id,payload,raw_sha,meta=None):
    h=digest(payload); id=digest([source_id,external_id,h])
    current=c.execute("SELECT id,sha256 FROM documents WHERE source_id=? AND external_id=? AND system_to IS NULL",(source_id,external_id)).fetchone()
    if current and current[1]==h:return current[0],False
    # A reverted version gets a new system-time ID, retaining prior observations.
    if c.execute("SELECT 1 FROM documents WHERE id=?",(id,)).fetchone():id=digest([id,now()])
    stamp=now()
    c.execute("UPDATE documents SET system_to=? WHERE source_id=? AND external_id=? AND system_to IS NULL",(stamp,source_id,external_id))
    c.execute("INSERT INTO documents VALUES(?,?,?,?,?,?,NULL,NULL,NULL,?)",(id,source_id,external_id,h,raw_sha,stamp,canonical(meta or {})))
    return id,True

def section(c,doc,locator,text):
    id=digest([doc,locator])
    c.execute("INSERT INTO document_sections VALUES(?,?,?,?)",(id,doc,locator,text));return id

def evidence(c,doc,locator,excerpt=None,section_id=None):
    id=digest([doc,locator,excerpt])
    c.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?,1)",(id,doc,section_id,locator,excerpt));return id

def task(c,run,kind,status,details):
    c.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?,?,?,?)",(digest([run,kind]),run,kind,status,canonical(details),now()))

def counts(c):return {t:c.execute("SELECT count(*) FROM "+t).fetchone()[0] for t in TABLES}
def check(c):
    if c.execute("PRAGMA integrity_check").fetchone()[0]!="ok" or c.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("database integrity failure")
