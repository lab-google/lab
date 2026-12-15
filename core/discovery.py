"""Bounded public source discovery. Never follow arbitrary hosts from imported data."""
from urllib.parse import urlsplit
import json,re
from bs4 import BeautifulSoup
from core.db import canonical,digest,now,source,document,section,task
from collections import Counter

TOPICS={"law":r"法規|法律|自治條例|函釋","market":r"成交|行情|報價|交易量","benefit":r"補助|津貼|給付","finance":r"利率|費率|金融|銀行","procurement":r"標案|招標|決標"}
def official(url):
    try:
        p=urlsplit(url);host=p.hostname or ""
        return p.scheme=="https" and p.username is None and p.password is None and (p.port in (None,443)) and host.endswith(".gov.tw")
    except ValueError:return False

def discover(c,run):
    # Full indexed catalog is screened. Candidates are not equivalent to full datasets.
    candidates=[];counts=Counter()
    for url,title in c.execute("SELECT url,title FROM source_links WHERE source_id='government'"):
        if not title or not official(url):continue
        topics=[k for k,p in TOPICS.items() if re.search(p,title)]
        if not topics:continue
        counts.update(topics);candidates.append((url,title,topics))
    # Source registration is distinct from successful extraction.
    for url,title,topics in candidates:
        sid="discovered:"+digest(url)
        c.execute("INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?)",(sid,url,"discovered:"+topics[0],None,now(),"DISCOVERED"))
    result={"status":"INDEXED","official_candidates":len(candidates),"topic_counts":dict(counts),"scope":"catalog registration; not downloaded or Z3-ready"}
    task(c,run,"source_discovery",result["status"],result)
    return result

def coverage(c,run):
    # Include actual usable inputs and all failed/missing source statuses separately.
    rows=c.execute("""SELECT s.id,s.url,s.domain,s.status,s.updated_at,
    (SELECT count(*) FROM documents d WHERE d.source_id=s.id AND d.system_to IS NULL),
    (SELECT count(*) FROM rules r WHERE r.source_id=s.id AND r.system_to IS NULL)
    FROM sources s WHERE s.status!='DISCOVERED' ORDER BY s.id""").fetchall()
    out=[{"id":sid,"url":url,"domain":domain,"status":status,"updated_at":stamp,"current_documents":docs,"active_rule_records":rules}
        for sid,url,domain,status,stamp,docs,rules in rows]
    return {"sources":out,"status_counts":dict(Counter(x["status"] for x in out)),
            "scope":"source status is not proof of legal or economic applicability"}
