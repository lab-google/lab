"""Conservative statutory reference extraction; unresolved targets remain unknown."""
import re
from core.legal_numeric import cnint,NUM

def article_key(value):
    m=re.fullmatch(r"\s*第\s*("+NUM+r")\s*條(?:\s*之\s*("+NUM+r"))?\s*",value)
    if not m:
        m=re.fullmatch(r"\s*第\s*("+NUM+r")\s*[-之]\s*("+NUM+r")\s*條\s*",value)
    if not m:return None
    try:return str(cnint(m.group(1)))+("-"+str(cnint(m.group(2))) if m.group(2) else "")
    except ValueError:return None

def scan(c):
    rows=c.execute("""SELECT l.name,l.id,a.section_id,a.article_no,s.text FROM laws l
    JOIN law_articles a ON a.document_id=l.latest_document_id JOIN document_sections s ON s.id=a.section_id
    WHERE l.status='LISTED'""").fetchall()
    index={};names={}
    for name,lid,sec,no,text in rows:
        k=article_key(no)
        if k:index.setdefault((lid,k),[]).append(sec)
        names.setdefault(name,set()).add(lid)
    # Only explicit 本法/本條例/本辦法 and exact statute names with delimiters.
    pattern=re.compile(r"(本法|本條例|本辦法|本規則|本準則|《[^》]{2,60}》)\s*(第\s*"+NUM+r"\s*條(?:\s*之\s*"+NUM+r")?)")
    resolved=unresolved=0
    for name,lid,sec,no,text in rows:
        for m in pattern.finditer(text):
            target=name if m.group(1).startswith("本") else m.group(1)[1:-1]
            k=article_key(m.group(2))
            if not k:continue
            targets={lid} if m.group(1).startswith("本") else names.get(target,set())
            hits=[x for l in targets for x in index.get((l,k),[])]
            dest=hits[0] if len(hits)==1 else None
            resolved+=dest is not None;unresolved+=dest is None
            c.execute("""INSERT INTO statute_references VALUES(?,?,?,?,?,?) ON CONFLICT(source_section,target_name,target_article,span)
            DO UPDATE SET target_section=excluded.target_section,status=excluded.status""",(sec,target,k,dest,m.group(),"RESOLVED" if dest else "UNKNOWN"))
    return {"resolved":resolved,"unknown":unresolved,"scope":"explicit reference resolution only; no semantic precedence or applicability inferred"}
