"""Bounded public source discovery. Never follow arbitrary hosts from imported data."""
from urllib.parse import urlsplit
import json,re
from bs4 import BeautifulSoup
from core.db import canonical,digest,now,source,document,section,task
from collections import Counter

DISCOVERY_PARSE_FAILURES = {"HTTP_NOT_200", "SIZE_LIMIT", "NOT_STRUCTURED_DATA",
                            "UNKNOWN_CSV_SCHEMA", "RAGGED_CSV_ROW", "UNKNOWN_SCHEMA"}

TOPICS={"law":r"法規|法律|自治條例|函釋","market":r"成交|行情|報價|交易量","benefit":r"補助|津貼|給付","finance":r"利率|費率|金融|銀行","procurement":r"標案|招標|決標"}
def official(url):
    try:
        p=urlsplit(url);host=p.hostname or ""
        return p.scheme=="https" and p.username is None and p.password is None and (p.port in (None,443)) and host.endswith(".gov.tw") and not re.search(r"(?:token|key|password|signature|secret|auth)=",p.query,re.I)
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

def fetch_discovered(c,run,out,limit=6):
    """Bounded public structured datasets, not unrestricted web crawling.
    New schemas are inventoried and kept out of executable action IR.
    """
    import csv,gzip,io,requests
    from pathlib import Path
    from datetime import datetime,timezone,timedelta
    out=Path(out)/"raw";out.mkdir(parents=True,exist_ok=True)
    # Only explicitly structured URLs. No login, query credentials or arbitrary redirects.
    candidates=[]
    for sid,url,status,updated in c.execute("SELECT id,url,status,updated_at FROM sources WHERE id LIKE 'discovered:%' ORDER BY updated_at,id"):
        if status not in ("DISCOVERED","DISCOVERY_FAILED","DISCOVERY_PARSED"):continue
        if status!="DISCOVERED":
            try:
                if datetime.now(timezone.utc)-datetime.fromisoformat(updated)<timedelta(days=1):continue
            except ValueError:continue
        if not official(url):continue
        p=urlsplit(url)
        if p.query and re.search(r"(?:token|key|password|signature|secret|auth)=",p.query,re.I):continue
        if not re.search(r"(?:\.json|\.csv)$|(?:^|/)api(?:/|$)|openapi",p.path,re.I):continue
        candidates.append((sid,url))
        if len(candidates)>=limit:break
    results=[]
    for sid,url in candidates:
        http_status, raw_sha256 = None, None
        try:
            with requests.get(url,stream=True,timeout=(5,12),allow_redirects=False,headers={"User-Agent":"LAB public data research/1.0"}) as response:
                http_status=response.status_code
                if http_status!=200:raise ValueError("HTTP_NOT_200")
                mime=response.headers.get("Content-Type","").lower()
                raw=bytearray()
                for part in response.iter_content(65536):
                    raw.extend(part)
                    if len(raw)>5_000_000:raise ValueError("SIZE_LIMIT")
            raw=bytes(raw);h=digest(raw);(out/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
            raw_sha256=h
            text=raw.decode("utf-8-sig")
            if text.lstrip().startswith(("[","{")):
                obj=json.loads(text)
                rows=obj if isinstance(obj,list) else next((obj[k] for k in ("data","Data","records","results") if isinstance(obj.get(k),list)),[])
            else:
                if "html" in mime or text.lstrip().startswith("<"):raise ValueError("NOT_STRUCTURED_DATA")
                reader=csv.DictReader(io.StringIO(text),strict=True)
                columns=[h.strip() for h in reader.fieldnames or []]
                if len(columns)<2 or not all(columns) or len(set(columns))!=len(columns):
                    raise ValueError("UNKNOWN_CSV_SCHEMA")
                reader.fieldnames=columns
                rows=list(reader)
                if any(None in row or any(value is None for value in row.values()) for row in rows):
                    raise ValueError("RAGGED_CSV_ROW")
            if not rows or not all(isinstance(x,dict) and x for x in rows):raise ValueError("UNKNOWN_SCHEMA")
            # Complete raw snapshot retained. Index at most 1,000 rows per new schema;
            # coverage is explicitly bounded and not a semantic conversion.
            doc,new=document(c,sid,"discovered_snapshot",h,h,{"rows":len(rows),"indexed_rows":min(len(rows),1000),"source_url":url})
            if new:
                for i,row in enumerate(rows[:1000]):section(c,doc,str(i),canonical(row))
            c.execute("UPDATE sources SET status='DISCOVERY_PARSED',updated_at=? WHERE id=?",(now(),sid))
            results.append({"source":sid,"status":"INVENTORY_ONLY","http_status":http_status,
                            "rows":len(rows),"indexed_rows":min(len(rows),1000),
                            "not_indexed_rows":max(0,len(rows)-1000),"raw_sha256":h})
        except Exception as e:
            c.execute("UPDATE sources SET status='DISCOVERY_FAILED',updated_at=? WHERE id=?",(now(),sid))
            reason = (str(e) if type(e) is ValueError and str(e) in DISCOVERY_PARSE_FAILURES else
                      "INVALID_ENCODING" if isinstance(e, UnicodeError) else
                      "INVALID_JSON" if isinstance(e, json.JSONDecodeError) else
                      "INVALID_CSV" if isinstance(e, csv.Error) else type(e).__name__)
            results.append({"source":sid,"status":"FAILED","http_status":http_status,
                            "error":reason,"raw_sha256":raw_sha256})
    summary={"attempted":len(results),"parsed":sum(x["status"]=="INVENTORY_ONLY" for x in results),"results":results,"scope":"structured public data ingestion; unknown schemas require semantic adapter before Z3"}
    task(c,run,"discovered_fetch","INCOMPLETE",summary)
    return summary
