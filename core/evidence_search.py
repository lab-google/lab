"""Incremental CJK substring index for source-grounded evidence and missing-input research.
Search hits are candidates, never legal applicability, permission or price evidence.
"""
import json,re
from collections import Counter
from core.db import canonical,digest,now,task
from core.provenance_audit import is_http_url

DDL="""
CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts USING fts5(section_id UNINDEXED,body,tokenize='trigram');
CREATE TABLE IF NOT EXISTS evidence_fts_state(section_id TEXT PRIMARY KEY REFERENCES document_sections(id),content_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS research_gaps(id TEXT PRIMARY KEY,domain TEXT NOT NULL,description TEXT NOT NULL,status TEXT NOT NULL,first_seen TEXT NOT NULL,last_seen TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gap_candidates(gap_id TEXT NOT NULL REFERENCES research_gaps(id),section_id TEXT NOT NULL REFERENCES document_sections(id),query TEXT NOT NULL,found_at TEXT NOT NULL,PRIMARY KEY(gap_id,section_id,query));
"""
# These are research vocabulary, not asserted legal requirements or proposed trades.
TERMS={
 "bank_deposit":["存款利率","計息方式","利息所得","扣繳稅款","存款約定"],
 "bank":["活動資格","回饋上限","適用期間","排除項目","入帳日期"],
 "credit_card":["信用卡約定","回饋上限","排除項目","信用卡年費"],
 "points":["點數兌換","點數轉讓","使用期限","點數規則"],
 "payment":["電子支付","儲值款項","提領手續費","使用者資格"],
 "procurement":["招標資格","履約期限","履約保證金","決標公告","付款條件"],
 "government_benefits":["補助資格","申請期限","補助金額","不得重複","繳回補助"],
 "invoice":["統一發票","領獎期間","給獎辦法","不適用"],
 "invoice_schedule":["統一發票","給獎辦法","領獎期間"],
 "lottery_eligibility":["公益彩券","兌獎期限","領獎資格"],
 "lottery_draws":["公益彩券","獎金分配","遊戲規則"],
 "sports":["運動彩券","遊戲規則","兌獎期限","投注規範"],
 "stock":["交易手續費","證券交易稅","交割款項","交易單位"],
 "stock_tax_join":["證券交易稅","交易手續費","交割款項"],
 "futures":["契約規格","原始保證金","結算價格","交易手續費"],
 "fx":["外匯交易","現鈔匯率","兌換手續費"],
 "commodity":["交易行情","運輸費用","產品規格","交易數量"],
 "commerce":["商品規格","運輸費用","網路交易","交易手續費","商品標示"],
 "market_max":["虛擬資產","提領手續費","交易手續費"],
 "market_bitopro":["虛擬資產","提領手續費","交易手續費"],
 "legal_numeric":["適用範圍","施行日期","除外規定","準用規定"],
}
ACTIVE="""d.system_to IS NULL AND x.status='FETCHED' AND
(d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'))"""

def init(c):
    for sql in DDL.strip().split(";"):
        if sql.strip():c.execute(sql)

def update_index(c,limit=250000):
    init(c)
    # Immutable sections only; stale documents stay indexed for history but never
    # enter current search results. Incremental state makes indexing resumable.
    rows=c.execute("""SELECT s.id,s.text FROM document_sections s
      LEFT JOIN evidence_fts_state f ON f.section_id=s.id
      WHERE f.section_id IS NULL ORDER BY s.id LIMIT ?""",(limit,)).fetchall()
    for sid,body in rows:
        c.execute("INSERT INTO evidence_fts(section_id,body) VALUES(?,?)",(sid,body))
        c.execute("INSERT INTO evidence_fts_state VALUES(?,?)",(sid,digest(body)))
    remaining=c.execute("""SELECT count(*) FROM document_sections s
        LEFT JOIN evidence_fts_state f ON f.section_id=s.id WHERE f.section_id IS NULL""").fetchone()[0]
    return {"indexed_this_run":len(rows),"indexed_total":c.execute("SELECT count(*) FROM evidence_fts_state").fetchone()[0],"remaining":remaining}

def search(c,query,limit=10):
    if not isinstance(query,str) or not 3<=len(query.strip())<=100 or not 1<=limit<=100:raise ValueError("search bounds")
    phrase='"'+query.strip().replace('"','""')+'"'
    sql="""SELECT f.section_id,d.id,x.id,x.url,s.locator,d.metadata,
       d.sha256,d.raw_sha256,d.fetched_at,
       snippet(evidence_fts,1,'[',']','…',24),bm25(evidence_fts)
       FROM evidence_fts f JOIN document_sections s ON s.id=f.section_id
       JOIN documents d ON d.id=s.document_id JOIN sources x ON x.id=d.source_id
       WHERE evidence_fts MATCH ? AND f.body=s.text AND """+ACTIVE+""" ORDER BY bm25(evidence_fts),f.section_id LIMIT ?"""
    hits=[]
    for sid,doc,source,catalogue,locator,metadata,doc_hash,raw_hash,fetched,text,_ in c.execute(sql,(phrase,limit)):
        try:
            meta=json.loads(metadata)
        except (TypeError,ValueError):
            meta={}
        url=meta.get("source_url") if isinstance(meta,dict) else None
        if is_http_url(url) and url != catalogue:
            url_scope="document"
        elif is_http_url(catalogue):
            url,url_scope=catalogue,"catalogue"
        else:
            url,url_scope=None,"unavailable"
        hits.append({"section_id":sid,"document_id":doc,"source_id":source,"url":url,
                     "url_scope":url_scope,"locator":locator,"excerpt":text,
                     "document_sha256":doc_hash,"raw_sha256":raw_hash,"fetched_at":fetched,
                     "scope":"retrieval_candidate"})
    return hits

def gap_evidence(c,gap_id,limit=20,include_historical=False):
    """Read exact stored candidate sections, not a newly inferred rule."""
    if not isinstance(gap_id,str) or not re.fullmatch(r"[0-9a-f]{64}",gap_id) or not 1<=limit<=100:
        raise ValueError("gap evidence bounds")
    gap=c.execute("SELECT domain,description,status,first_seen,last_seen FROM research_gaps WHERE id=?",(gap_id,)).fetchone()
    if gap is None:return {"status":"NOT_FOUND","gap_id":gap_id,"candidates":[]}
    # Bind saved candidate links to the immutable text previously indexed.
    c.create_function("lab_section_hash",1,digest,deterministic=True)
    # One row per section even when several search phrases matched it.
    sql="""SELECT s.id,d.id,x.id,x.url,s.locator,d.metadata,d.sha256,
        d.raw_sha256,d.fetched_at,s.text,
        CASE WHEN """+ACTIVE+""" THEN 1 ELSE 0 END
        FROM (SELECT DISTINCT g.section_id FROM gap_candidates g
              JOIN document_sections body ON body.id=g.section_id
              JOIN evidence_fts_state idx ON idx.section_id=body.id
              WHERE g.gap_id=? AND idx.content_hash=lab_section_hash(body.text)
                AND instr(lower(body.text),lower(g.query))>0) g
        JOIN document_sections s ON s.id=g.section_id
        JOIN documents d ON d.id=s.document_id JOIN sources x ON x.id=d.source_id
        """+("" if include_historical else "WHERE "+ACTIVE)+"""
        ORDER BY d.fetched_at DESC,s.id LIMIT ?"""
    hits=[]
    for sid,doc,source,catalogue,locator,metadata,dh,rh,fetched,body,current in c.execute(sql,(gap_id,limit)):
        try:meta=json.loads(metadata)
        except (TypeError,ValueError):meta={}
        url=meta.get("source_url") if isinstance(meta,dict) else None
        if is_http_url(url) and url!=catalogue:scope="document"
        elif is_http_url(catalogue):url,scope=catalogue,"catalogue"
        else:url,scope=None,"unavailable"
        phrases=[r[0] for r in c.execute("""SELECT query FROM gap_candidates WHERE gap_id=? AND section_id=?
            AND instr(lower(?),lower(query))>0 ORDER BY query""",(gap_id,sid,body))]
        hits.append({"section_id":sid,"document_id":doc,"source_id":source,"url":url,
            "url_scope":scope,"locator":locator,"document_sha256":dh,"raw_sha256":rh,
            "fetched_at":fetched,"current_source_observation":bool(current),
            "matched_phrases":phrases,"section_text":body,"scope":"retrieval_candidate"})
    return {"status":"FOUND","gap_id":gap_id,"domain":gap[0],"description":gap[1],
        "gap_status":gap[2],"first_seen":gap[3],"last_seen":gap[4],
        "include_historical":include_historical,"candidates":hits,
        "scope":"stored source text only; not independently reviewed or a legal applicability decision"}

def run(c,run_id,audit):
    coverage=update_index(c)
    counts=Counter()
    # A gap is not closed simply because a phrase matched.
    for domain,v in audit.items():
        if not isinstance(v,dict) or v.get("status") in (None,"FULL_Z3"):continue
        missing=v.get("missing")
        if not missing:continue
        description=canonical(missing) if not isinstance(missing,str) else missing
        gid=digest([domain,description]);stamp=now()
        c.execute("""INSERT INTO research_gaps VALUES(?,?,?,'OPEN',?,?)
            ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen""",(gid,domain,description,stamp,stamp))
        counts["open_gaps_seen"]+=1
        for phrase in TERMS.get(domain,[]):
            for hit in search(c,phrase,5):
                counts["new_candidate_links"]+=c.execute("INSERT OR IGNORE INTO gap_candidates VALUES(?,?,?,?)",(gid,hit["section_id"],phrase,stamp)).rowcount
    result={"index":coverage,**counts,"open_gaps":c.execute("SELECT count(*) FROM research_gaps WHERE status='OPEN'").fetchone()[0],
        "candidate_links":c.execute("SELECT count(*) FROM gap_candidates").fetchone()[0],
        "scope":"retrieval candidates only; independent semantic review required"}
    task(c,run_id,"evidence_gap_research","INCOMPLETE",result)
    return result
