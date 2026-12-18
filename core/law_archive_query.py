"""Bind exact article labels in one public law edition to official bytes and SQLite."""
from datetime import datetime,timezone
import gzip
from pathlib import Path
import re
import zipfile
import zlib

import z3

from core.corpus_reconciliation import _article_digest,_instant,source_listing_status,source_rows
from core.db import digest

CATALOGUES={kind:f"https://law.moj.gov.tw/api/ch/{kind}/json" for kind in ("law","order")}
ARTICLE_SCOPE=("Exact text in the selected official archive known by the indicated system time; "
               "not legal effect, current law or case applicability.")
RAW_LIMIT=160_000_000


def archive_article_model(eligible_positions,selected,fetched,observed,cutoff):
    """Prove no alternative source position can satisfy the chosen article and time bounds."""
    epoch=datetime(1970,1,1,tzinfo=timezone.utc)
    def micros(stamp):
        d=stamp-epoch
        return (d.days*86400+d.seconds)*1_000_000+d.microseconds
    position,ingested,reconciled,as_of=z3.Ints("article_source_position archive_ingested archive_reconciled archive_known_by")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(ingested==micros(fetched),reconciled==micros(observed),as_of==micros(cutoff))
    eligible=z3.And(ingested<=as_of,reconciled<=as_of,z3.Or(*[position==i for i in eligible_positions]))
    return solver,z3.And(eligible,position==selected),z3.And(eligible,position!=selected)


def lookup_articles(c,raw_dir,kind,snapshot,pcode,articles,*,known_at=None):
    if kind not in CATALOGUES:raise ValueError("exact law or order corpus required")
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("snapshot must be a lowercase SHA-256")
    if not isinstance(pcode,str) or not re.fullmatch(r"[A-Z][0-9]{7}",pcode):
        raise ValueError("exact MOJ P-code required")
    if (not isinstance(articles,(tuple,list)) or not 1<=len(articles)<=12
            or any(not isinstance(a,str) or not a or a!=a.strip() or len(a)>100 for a in articles)
            or len(set(articles))!=len(articles)):
        raise ValueError("1–12 distinct exact source article labels required")
    cutoff=_instant(known_at) if known_at is not None else datetime.now(timezone.utc)
    try:
        with gzip.open(Path(raw_dir)/(snapshot+".gz"),"rb") as f:
            raw=f.read(RAW_LIMIT+1)
        if len(raw)>RAW_LIMIT or digest(raw)!=snapshot:raise ValueError("archive digest mismatch")
        entries=source_rows(raw)
    except (OSError,EOFError,ValueError,AttributeError,RuntimeError,zipfile.BadZipFile,zlib.error):
        return {"status":"ARCHIVE_UNAVAILABLE"}
    official_url="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode="+pcode
    matches=[entry for entry in entries if isinstance(entry,dict) and
             (entry.get("LawURL")==official_url or pcode in (entry.get("LawPCode"),entry.get("PCode")))]
    if not matches:return {"status":"LAW_NOT_IN_ARCHIVE"}
    if (len(matches)!=1 or matches[0].get("LawURL")!=official_url or
            any(matches[0].get(k) not in (None,"",pcode) for k in ("LawPCode","PCode"))):
        return {"status":"UNVERIFIED_LAW_IDENTITY"}
    law=matches[0]
    try:
        listing=source_listing_status(law)
        article_rows=law.get("LawArticles") or []
        if not isinstance(article_rows,list):raise ValueError("invalid article list")
        source_articles=[]
        for i,a in enumerate(article_rows):
            text=a.get("ArticleContent")
            if text is not None and not isinstance(text,str):raise ValueError("invalid article text")
            if text:
                label=str(a.get("ArticleNo") or i)
                source_articles.append((i,label,f"{i}:{label}",text))
    except (AttributeError,ValueError):
        return {"status":"UNVERIFIED_ARTICLE"}
    selected=[]
    for article in articles:
        eligible=[r for r in source_articles if r[1]==article]
        if not eligible:return {"status":"ARTICLE_NOT_IN_ARCHIVE"}
        if len(eligible)!=1:return {"status":"AMBIGUOUS_ARTICLE"}
        selected.append(eligible[0])
    law_id=digest([kind,law.get("LawPCode") or law.get("PCode") or official_url])
    tables={name for name, in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"corpus_observations","corpus_article_receipts"}<=tables:
        return {"status":"NO_RECONCILED_OBSERVATION"}
    book=digest(law)
    versions=c.execute("""
        SELECT d.id,d.fetched_at,o.observed_at,a.article_digest
        FROM corpus_observations o JOIN documents d ON d.id=o.document_id
        JOIN corpus_article_receipts a ON a.document_id=d.id JOIN sources s ON s.id=d.source_id
        WHERE o.law_id=? AND o.raw_sha256=? AND o.listed_status=?
        AND d.external_id=? AND d.sha256=? AND d.source_id=? AND s.url=?
        """,(law_id,snapshot,listing,law_id,book,kind,CATALOGUES[kind])).fetchall()
    if not versions:return {"status":"NO_RECONCILED_OBSERVATION"}
    known=[]
    for doc,fetched,observed,article_digest in versions:
        try:fetched,observed=_instant(fetched),_instant(observed)
        except ValueError:return {"status":"UNVERIFIED_ARTICLE"}
        if max(fetched,observed)<=cutoff:
            known.append((max(fetched,observed),observed,fetched,doc,article_digest))
    if not known:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    _,observed,fetched,doc,article_digest=min(known)
    sqlite_articles=c.execute("""
        SELECT a.article_no,s.locator,s.text,s.id FROM law_articles a
        JOIN document_sections s ON a.section_id=s.id AND a.document_id=s.document_id
        WHERE a.law_id=? AND a.document_id=?
        """,(law_id,doc)).fetchall()
    stored=[r[:3] for r in sqlite_articles]
    if (sorted(stored)!=sorted(r[1:] for r in source_articles) or
            any(digest([doc,loc])!=sec for _,loc,_,sec in sqlite_articles) or
            _article_digest(doc,book,stored)!=article_digest):
        return {"status":"UNVERIFIED_ARTICLE"}
    verified=[]
    for position,article,locator,text in selected:
        solver,claim,wrong=archive_article_model([position],position,fetched,observed,cutoff)
        if solver.check(claim)!=z3.sat or solver.check(wrong)!=z3.unsat:
            return {"status":"UNVERIFIED_ARTICLE"}
        verified.append({"status":"VERIFIED_ARCHIVED_ARTICLE","pcode":pcode,"kind":kind,"name":law.get("LawName"),
            "article":article,"text":text,"source_listing":listing,"document_id":doc,
            "document_sha256":book,"raw_sha256":snapshot,"published_source_url":official_url,
            "archive_source_url":CATALOGUES[kind],"locator":locator,"section_id":digest([doc,locator]),
            "fetched_at":fetched.isoformat(),"reconciled_at":observed.isoformat(),
            "known_at":cutoff.isoformat(),"scope":ARTICLE_SCOPE})
    return {"status":"VERIFIED_ARCHIVED_ARTICLES","articles":verified}


def lookup(c,raw_dir,kind,snapshot,pcode,article,*,known_at=None):
    result=lookup_articles(c,raw_dir,kind,snapshot,pcode,(article,),known_at=known_at)
    return result["articles"][0] if result["status"]=="VERIFIED_ARCHIVED_ARTICLES" else result
