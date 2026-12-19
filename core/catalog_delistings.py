"""Date-bounded consultation of the official government dataset delistings."""
import csv
from datetime import date,datetime
import gzip
import io
import json
import re
import zlib
from pathlib import Path
from core.corpus_reconciliation import _instant
from zoneinfo import ZoneInfo

import z3

from core.db import canonical,digest,document,section

KEY="government_delistings"
URL="https://data.gov.tw/datasets_unpublished/export/csv"
CATALOG="https://data.gov.tw/dataset/57817"
FIELDS=("id","資料集名稱","提供機關","發布日期","下架日期")
SCOPE=("The dates printed in the official delisting archive; not evidence of continuous availability, "
       "current hosting elsewhere, a reason for delisting or subsequent relisting.")


def csv_day(value):
    form=re.fullmatch(r"[0-9]{8}",value)
    if not form:return None
    try:return date(int(value[:4]),int(value[4:6]),int(value[6:])).isoformat()
    except ValueError:return None


def payload(sha,rows):return ["government_delistings_v1",sha,rows]


LIMIT=92_000_000


def parse_rows(raw,sha):
    if digest(raw)!=sha or len(raw)>LIMIT:raise ValueError("delisting source bytes")
    reader=csv.reader(io.StringIO(raw.decode("utf-8-sig").lstrip("\ufeff"),newline=""),strict=True)
    names=next(reader,[])
    if len(names)!=len(set(names)) or not set(FIELDS)<=set(names):raise ValueError("unknown delisting CSV")
    rows=[]
    while True:
        first=reader.line_num+1
        row=next(reader,None)
        if row is None:break
        if not row:continue
        if len(row)!=len(names):raise ValueError("delisting CSV row width")
        r=dict(zip(names,row))
        code,title,agency,published,delisted=(r[k].strip() for k in FIELDS)
        if not re.fullmatch(r"[1-9][0-9]{0,12}",code) or not title:
            raise ValueError("delisting identity unavailable")
        rows.append({"dataset_id":code,"title":title,"agency":agency or None,"listed_date":csv_day(published),
              "delisted_date":csv_day(delisted),"locator":f"csv:lines:{first}-{reader.line_num}"})
    if not 1<=len(rows)<=250000:raise ValueError("delisting source inventory bounds")
    return rows


def store(c,raw,sha):
    rows=parse_rows(raw,sha)
    doc,fresh=document(c,KEY,"snapshot",payload(sha,rows),sha,{"rows":len(rows),"source_url":URL})
    if fresh:
        for r in rows:section(c,doc,r["locator"],canonical(r))
    return {"status":"OBSERVED","rows":len(rows),"raw_sha256":sha,"document_id":doc}


def archive(c,sha,known_at=None):
    candidates=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s ON s.id=d.source_id
       WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=? AND s.url=?""",(KEY,sha,URL))
    # Compare actual instants, not lexical ISO strings (offsets differ). A
    # recovered SHA may have several observations after A -> B -> A.
    try:
        eligible=[(_instant(row[3]),row) for row in candidates]
    except ValueError:return None
    source=max((item for item in eligible if known_at is None or item[0]<=known_at),
               key=lambda item:(item[0],item[1][0]),default=(None,None))[1]
    if not source:return None
    doc,version,meta,stamp=source
    try:
        header=json.loads(meta);count=header["rows"];stamp=datetime.fromisoformat(stamp)
        if header.get("source_url")!=URL or type(count) is not int or not 1<=count<=250000 or stamp.utcoffset() is None:return None
        stored=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
        if len(stored)!=count:return None
        indexed={}
        for sec,loc,text in stored:
            match=re.fullmatch(r"csv:lines:([1-9][0-9]*)-([1-9][0-9]*)",loc)
            row=json.loads(text)
            if not match or int(match[1])>int(match[2]) or int(match[1]) in indexed or row.get("locator")!=loc or sec!=digest([doc,loc]):return None
            indexed[int(match[1])]=(sec,loc,row)
        rows=[indexed[i] for i in sorted(indexed)]
        if digest(payload(sha,[r for _,_,r in rows]))!=version:return None
        return doc,stamp,rows
    except (AttributeError,TypeError,KeyError,ValueError,OverflowError):
        return None


def lifecycle_model(listed,removed,cutoff,reported):
    p,d,cut,status=z3.Ints("published_date delisted_date as_of_date observed_lifecycle_stage")
    s=z3.Solver();s.set(timeout=5000)
    s.add(p==listed.toordinal(),d==removed.toordinal(),cut==cutoff.toordinal(),p<=d,
          status==z3.If(cut<p,0,z3.If(cut<d,1,2)))
    return s,status!=reported


def lookup(c,sha,code,as_of,*,known_at=None,raw_dir=None):
    if not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{64}",sha):raise ValueError("snapshot must be SHA-256")
    if not isinstance(code,str) or not re.fullmatch(r"[1-9][0-9]{0,12}",code):raise ValueError("exact dataset id required")
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):raise ValueError("as-of must be YYYY-MM-DD")
    cutoff=date.fromisoformat(as_of)
    if (known_at is None)!=(raw_dir is None):
        raise ValueError("strict replay requires both --known-at and --raw-dir")
    instant=_instant(known_at) if known_at is not None else None
    src=archive(c,sha,instant)
    if not src:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,stamp,rows=src
    captured=stamp.astimezone(ZoneInfo("Asia/Taipei")).date()
    if instant is not None:
        try:
            path=Path(raw_dir)/(sha+".gz")
            if path.is_symlink() or not path.is_file():return {"status":"SNAPSHOT_UNAVAILABLE"}
            with gzip.open(path,"rb") as f:raw=f.read(LIMIT+1)
            if parse_rows(raw,sha)!=[row for _,_,row in rows]:
                return {"status":"SNAPSHOT_UNAVAILABLE"}
        except (OSError,EOFError,ValueError,csv.Error,zlib.error):
            return {"status":"SNAPSHOT_UNAVAILABLE"}
    if cutoff>captured:return {"status":"CUTOFF_AFTER_CAPTURE"}
    matches=[(sec,loc,r) for sec,loc,r in rows if r["dataset_id"]==code]
    if not matches:return {"status":"NO_OFFICIAL_DELISTING_RECORD"}
    versions={(r["title"],r["agency"],r["listed_date"],r["delisted_date"]) for _,_,r in matches}
    if len(versions)!=1:return {"status":"AMBIGUOUS_DELISTING_RECORD"}
    title,agency,listed,removed=next(iter(versions))
    if listed is None or removed is None:return {"status":"UNVERIFIED_DELISTING_DATES"}
    published,delisted=map(date.fromisoformat,(listed,removed))
    if published>delisted or delisted>captured:return {"status":"UNVERIFIED_DELISTING_DATES"}
    stage=0 if cutoff<published else 1 if cutoff<delisted else 2
    s,wrong=lifecycle_model(published,delisted,cutoff,stage)
    if s.check()!=z3.sat or s.check(wrong)!=z3.unsat:return {"status":"UNVERIFIED_DELISTING_DATES"}
    if not stage:return {"status":"BEFORE_RECORDED_PUBLICATION"}
    return {"status":"BETWEEN_RECORDED_DATES" if stage==1 else "OFFICIAL_DELIST_DATE_REACHED",
            "dataset_id":code,"title":title,"agency":agency,"as_of":as_of,"published_date":listed,
            **({"delisted_date":removed} if stage==2 else {}),
            "provenance":{"url":URL,"catalog":CATALOG,"document_id":doc,"raw_sha256":sha,
                          "capture_date_taipei":captured.isoformat(),
                          **({"observed_at":stamp.isoformat(),"known_at":instant.isoformat(),
                              "original_csv_replayed":True} if instant is not None else {}),"rows":[{"section_id":sec,"locator":loc} for sec,loc,_ in matches]},
            "scope":SCOPE}
