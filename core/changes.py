"""Run-scoped change ledger; missing data never implies repeal."""
from collections import Counter
from core.db import canonical,now

DDL="""CREATE TABLE IF NOT EXISTS research_changes(
 run_id TEXT NOT NULL, kind TEXT NOT NULL, object_key TEXT NOT NULL,
 old_value TEXT, new_value TEXT, detected_at TEXT NOT NULL,
 PRIMARY KEY(run_id,kind,object_key))"""

def snapshot(c):
    return {
        "source":dict(c.execute("SELECT id,status FROM sources")),
        "document":{canonical([s,k]):v for s,k,v in c.execute("SELECT source_id,external_id,id FROM documents WHERE system_to IS NULL")},
        "law_status":dict(c.execute("SELECT id,status FROM laws")),
        "rule":dict(c.execute("SELECT id,status FROM rules WHERE system_to IS NULL")),
    }

def finish(c,run,before):
    c.execute(DDL);after=snapshot(c);counts=Counter()
    for kind,old in before.items():
        new=after[kind]
        for key in sorted(old.keys()|new.keys()):
            a,b=old.get(key),new.get(key)
            if a==b:continue
            counts[kind+("_new" if a is None else "_inactive" if b is None else "_changed")]+=1
            c.execute("INSERT OR IGNORE INTO research_changes VALUES(?,?,?,?,?,?)",(run,kind,key,a,b,now()))
    return {"counts":dict(counts),"scope":"observed version and status changes; absence does not prove legal repeal",
            "ledger_rows":c.execute("SELECT count(*) FROM research_changes WHERE run_id=?",(run,)).fetchone()[0]}

def coverage(c):
    active="""d.system_to IS NULL AND x.status='FETCHED' AND
    (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'))"""
    articles=c.execute("SELECT count(*) FROM law_articles a JOIN laws l ON l.id=a.law_id AND l.latest_document_id=a.document_id WHERE l.status='LISTED'").fetchone()[0]
    sections=c.execute("SELECT count(*) FROM document_sections s JOIN documents d ON d.id=s.document_id JOIN sources x ON x.id=d.source_id WHERE "+active).fetchone()[0]
    candidates=c.execute("SELECT count(*) FROM semantic_candidates p JOIN document_sections s ON s.id=p.section_id JOIN documents d ON d.id=s.document_id JOIN sources x ON x.id=d.source_id WHERE "+active).fetchone()[0]
    distinct_sections=c.execute("SELECT count(DISTINCT p.section_id) FROM semantic_candidates p JOIN document_sections s ON s.id=p.section_id JOIN documents d ON d.id=s.document_id JOIN sources x ON x.id=d.source_id WHERE "+active).fetchone()[0]
    return {"listed_law_articles":articles,"current_document_sections":sections,"active_semantic_candidates":candidates,"sections_with_candidates":distinct_sections,
            "scope":"candidate counts are not independently reviewed semantic coverage"}
