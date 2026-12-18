"""Publication and explicitly listed comment dates. Not effective-law dates."""
from collections import Counter
from datetime import date, datetime, timedelta
import gzip
import json
from pathlib import Path
import re
import zlib
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import z3
from bs4 import BeautifulSoup

from core.db import canonical, digest, document, evidence, section

KEY = "gazette_daily"
URL = "https://gazette.nat.gov.tw/egFront/OpenData/downloadXML.jsp"
CATALOG = "https://data.gov.tw/dataset/5959"
FIELDS = ("MetaId", "Doc_Style_LName", "Doc_Style_SName", "GazetteId", "Title",
          "PubGovName", "Date_Created", "Date_Published", "Comment_Deadline",
          "Comment_Days", "GazetteHTML")
BODY = "HTMLContent"
ORIGINAL = "OriginalCommentWindow"
RAW_LIMIT = 50_000_000
SCOPE = ("Taipei calendar-date evidence from a daily gazette snapshot; the listed "
         "deadline day and signed calendar distance do not imply a cutoff time, business days, an effective law, or complete public coverage")
ZH_DIGITS = "一二三四五六七八九"
NEXT_DAY = r"本公告刊登公報(?:之)?(?:隔日|次日)起"
COMMENT_WINDOW = re.compile(r"請於("+NEXT_DAY+r")([0-9]{1,3}|["+ZH_DIGITS+r"]?十["+ZH_DIGITS+r"]?|["+ZH_DIGITS+r"])日內(?:陳述|提出)意見(?:或洽詢)?(?=[:：。]|$)")


def duration(value):
    if re.fullmatch(r"[0-9]{1,3}",value):
        count=int(value)
    elif "十" in value:
        a,b=value.split("十")
        count=(ZH_DIGITS.index(a)+1 if a else 1)*10+(ZH_DIGITS.index(b)+1 if b else 0)
    else:
        count=ZH_DIGITS.index(value)+1
    if not 1<=count<=366:raise ValueError("unsupported gazette clause duration")
    return count


def original_comment_window(html):
    """Project only the explicit comment sentence, not attached files or contact details."""
    if not html or len(html)>1_000_000:return {"state":"MISSING_OR_UNSUPPORTED"}
    soup=BeautifulSoup(html,"html.parser")
    for node in soup.select("script,style,template,noscript"):
        node.decompose()
    candidates=[]
    # Preserve XML's embedded HTML paragraph numbering, not DOM after
    # filtering contact/attachment paragraphs. More than one candidate
    # sentence, even if similar, cannot establish a unique clause.
    for i,p in enumerate(soup.find_all("p"),1):
        text=re.sub(r"\s+","",p.get_text())
        for sentence in re.split(r"[。；;]",text):
            if "刊登" not in sentence or not ("意見" in sentence or "建議" in sentence):
                continue
            hits=list(COMMENT_WINDOW.finditer(sentence))
            candidates.append((i,hits))
    if len(candidates)!=1 or len(candidates[0][1])!=1:
        return {"state":"MISSING_OR_UNSUPPORTED"}
    i,hits=candidates[0]; match=hits[0]
    if re.search(r"(?:不|無須|毋須)請於|另行|延長|縮短|提前|例外|工作日",match.string):
        return {"state":"MISSING_OR_UNSUPPORTED"}
    try:days=duration(match[2])
    except ValueError:return {"state":"MISSING_OR_UNSUPPORTED"}
    return {"state":"EXPLICIT_NEXT_DAY","paragraph":i,"quote":match[0],"days":days}


class OriginalWindowUnknown(ValueError):
    """An archive whose body does not support the listed date projection."""


def source_projection(raw):
    try:
        if len(raw)>RAW_LIMIT:raise ValueError("invalid gazette XML")
        text = raw.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
            raise ValueError("invalid gazette XML")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as exc:
        raise ValueError("invalid gazette XML") from exc
    if root.tag != "Gazette" or not len(root) or len(root) > 5000:
        raise ValueError("unknown gazette schema")
    version=3 if any(any(field.tag.rsplit("}",1)[-1]==BODY for field in node) for node in root) else 2
    rows = []
    for node in root:
        if node.tag != "Record" or any(len(node.findall(f)) != 1 for f in ("MetaId", "Date_Published", "Title")) or any(
                len(node.findall(f)) > 1 for f in (*FIELDS,BODY)):
            raise ValueError("unknown gazette schema")
        # findtext() reads only the direct text prefix. A structured or
        # qualified evidence value must not become a different scalar or blank.
        for field in node:
            if field.tag.rsplit("}", 1)[-1] in (*FIELDS,BODY) and (
                    field.tag not in (*FIELDS,BODY) or len(field) or field.attrib):
                raise ValueError("unknown gazette schema")
        row={k:(node.findtext(k) or "").strip() for k in FIELDS}
        if version==3:row[ORIGINAL]=original_comment_window(node.findtext(BODY))
        rows.append(row)
    return version,rows


def store(c, raw, sha):
    if digest(raw)!=sha:raise ValueError("gazette archive raw identity mismatch")
    version,rows=source_projection(raw)
    meta={"catalog":CATALOG,"source_url":URL,"rows":len(rows)}
    if version==3:meta["archive_version"]=version
    doc, new = document(c, KEY, "snapshot", [version, sha, rows], sha, meta)
    if new:
        for i, row in enumerate(rows):
            section(c, doc, f"Record[{i+1}]:{row['MetaId']}", canonical(row))
    return {"status": "OBSERVED", "rows": len(rows), "raw_sha256": sha, "document_id": doc, "semantic_rules": 0}


def roc(value):
    match = re.fullmatch(r"中華民國\s*([0-9]{1,3})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日", value)
    if not match:
        raise ValueError("invalid ROC date")
    year, month, day = map(int, match.groups())
    if year < 1:
        raise ValueError("invalid ROC year")
    return date(year+1911, month, day)


def publication_coverage(c, run, rows, cutoff, record):
    """Prove counts and the date boundary for every accepted archived row."""
    checks = []
    for offset in range(0, len(rows), 128):
        batch = rows[offset:offset+128]
        ordinal, checked_on = z3.Ints("gazette_publication_day gazette_checked_on")
        row_index = z3.Int("gazette_archive_row_index")
        accepted_days = [publication.toordinal() for publication, *_ in batch]
        archive_dates = [z3.Int(f"gazette_archive_date_{i}") for i in range(len(batch))]
        known = [d <= cutoff.toordinal() for d in archive_dates]
        constraints = [checked_on == cutoff.toordinal(),
                       *[d == value for d, value in zip(archive_dates, accepted_days)],
                       z3.Or(*[z3.And(row_index == i, ordinal == d) for i, d in enumerate(archive_dates)])]
        refs = [evidence(c, sec_doc, loc, text, sec) for _, sec_doc, loc, text, sec in batch]
        date_counts = Counter(accepted_days)
        wrong = z3.Or(z3.Sum([z3.If(ok, 1, 0) for ok in known]) != len(batch),
                      *[z3.Sum([z3.If(z3.And(ok, d == day), 1, 0)
                               for d, ok in zip(archive_dates, known)]) != count for day, count in date_counts.items()])
        for label, condition, expected in (("witness", ordinal <= checked_on, "SAT"),
                                          ("miscount", z3.Or(ordinal > checked_on, wrong), "UNSAT")):
            solver = z3.Solver()
            solver.set(timeout=10000)
            solver.add(*constraints, condition)
            checks.append(record(c, run, KEY, f"publication:{cutoff}:{offset}:{label}", solver, expected, refs,
                          "Accepted archived publication dates only; no implication about deadlines or completeness"))
    return checks


def archived_snapshot(c,source):
    if source.get("status")!="OBSERVED":raise LookupError("gazette source unavailable")
    result=c.execute("""SELECT id,metadata,sha256 FROM documents
        WHERE source_id=? AND external_id='snapshot' AND id=? AND raw_sha256=?""",
        (KEY,source.get("document_id"),source.get("raw_sha256"))).fetchone()
    if not result:raise LookupError("gazette source unavailable")
    doc,metadata,archive_digest=result
    try:
        meta=json.loads(metadata)
        expected=meta["rows"]
        version=meta.get("archive_version",2)
        if version not in (2,3) or meta.get("catalog")!=CATALOG or meta.get("source_url")!=URL:
            raise ValueError("unverified archive header")
        if ("rows" in source and (type(source["rows"]) is not int or source["rows"]!=expected)):
            raise ValueError("mismatched archive receipt count")
        stored=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
        if type(expected) is not int or not 1<=expected<=5000 or len(stored)!=expected:
            raise ValueError("incomplete archive")
        indexed={}
        for sec,loc,text in stored:
            row=json.loads(text)
            hit=re.fullmatch(r"Record\[([1-9][0-9]*)\]:(.*)",loc)
            expected_fields=set(FIELDS)|({ORIGINAL} if version==3 else set())
            if (not hit or set(row)!=expected_fields or any(not isinstance(row[f],str) for f in FIELDS)
                    or sec!=digest([doc,loc])
                    or hit[2]!=row["MetaId"] or int(hit[1]) in indexed):
                raise ValueError("invalid archive locator")
            indexed[int(hit[1])]=(sec,loc,text,row)
        if set(indexed)!=set(range(1,expected+1)):
            raise ValueError("incomplete archive positions")
        ordered=list(indexed[i] for i in range(1,expected+1))
        if digest([version,source["raw_sha256"],[x[3] for x in ordered]])!=archive_digest:
            raise ValueError("gazette archive content mismatch")
        return doc,ordered
    except (KeyError,TypeError,ValueError) as exc:
        raise ValueError("unverified gazette archive") from exc


def deadline(row,published):
    original=row.get(ORIGINAL)
    explicit=isinstance(original,dict) and original.get("state")=="EXPLICIT_NEXT_DAY"
    if not row["Comment_Deadline"]:
        if explicit:raise OriginalWindowUnknown("original_clause_conflicts_with_index")
        if row["Comment_Days"]:
            raise ValueError("deadline missing from notice with listed duration")
        return None
    end=roc(row["Comment_Deadline"])
    raw_days=row["Comment_Days"]
    if end<=published or (raw_days and (not re.fullmatch(r"[0-9]{1,4}",raw_days)
                        or int(raw_days)!=(end-published).days)):
        raise ValueError("conflicting dates")
    if original is not None and not explicit:
        raise OriginalWindowUnknown("original_clause_unverified")
    if explicit and original["days"]!=(end-published).days:
        raise OriginalWindowUnknown("original_clause_conflicts_with_index")
    return end


def deadline_calendar(published,end,cutoff,original=None):
    """Shared model for scheduled checks and historical lookup."""
    p,d,query,remaining=z3.Ints("official_publication_day listed_deadline_day query_calendar_day signed_days_until_deadline")
    window,elapsed=z3.Ints("listed_window_days elapsed_since_publication_days")
    days_until=(end-cutoff).days
    window_days,elapsed_days=(end-published).days,(cutoff-published).days
    label="before_deadline_day" if cutoff<end else ("deadline_day" if cutoff==end else "after_deadline_day")
    categories={"before_deadline_day":remaining>0,"deadline_day":remaining==0,"after_deadline_day":remaining<0}
    claim=z3.And(categories[label],remaining==days_until,window==window_days,
                 elapsed==elapsed_days,window==elapsed+remaining)
    terms=(p==published.toordinal(),d==end.toordinal(),query==cutoff.toordinal(),
           p<=query,d>p,remaining==d-query,window==d-p,elapsed==query-p)
    original_evidence={}
    if original is not None:
        opens,listed_duration=z3.Ints("original_clause_first_day original_clause_duration")
        first_day=published+timedelta(days=1)
        terms+= (opens==p+1,listed_duration==original["days"],d==opens+listed_duration-1)
        claim=z3.And(claim,opens==first_day.toordinal(),window==listed_duration)
        original_evidence={"original_first_calendar_day":str(first_day),"original_comment_days":original["days"]}
    return {"published":str(published),"listed_deadline":str(end),"as_of_relation":label,**original_evidence,
            "signed_calendar_days_until_deadline":days_until,
            "calendar_days_from_publication_to_deadline":window_days,
            "calendar_days_since_publication":elapsed_days},terms,claim


def exact_archive(c,snapshot):
    if not isinstance(snapshot,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot):
        raise ValueError("snapshot must be a SHA-256")
    found=c.execute("""SELECT id FROM documents WHERE source_id=? AND external_id='snapshot'
        AND raw_sha256=? ORDER BY fetched_at DESC,id LIMIT 1""",(KEY,snapshot)).fetchone()
    if found:
        try:return archived_snapshot(c,{"status":"OBSERVED","document_id":found[0],"raw_sha256":snapshot})
        except (LookupError,ValueError):pass
    return None


def iso_day(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value):
        raise ValueError("calendar dates must be YYYY-MM-DD")
    return date.fromisoformat(value)


def lookup(c,snapshot,meta_id,as_of,*,raw_dir=None):
    if not isinstance(meta_id,str) or not re.fullmatch(r"[1-9][0-9]{0,12}",meta_id):
        raise ValueError("invalid gazette MetaId")
    cutoff=iso_day(as_of)
    archive=exact_archive(c,snapshot)
    if archive is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,items=archive
    if raw_dir is not None:
        try:
            with gzip.open(Path(raw_dir)/(snapshot+".gz"),"rb") as stream:
                raw=stream.read(RAW_LIMIT+1)
            if len(raw)>RAW_LIMIT or digest(raw)!=snapshot:raise ValueError("mismatched raw archive")
            _,projected=source_projection(raw)
            if (ORIGINAL not in items[0][3] and ORIGINAL in projected[0] and
                    [{k:row[k] for k in FIELDS} for row in projected]==[item[3] for item in items]):
                return {"status":"RAW_ORIGINAL_NOT_INDEXED"}
            if projected!=[item[3] for item in items]:raise ValueError("mismatched indexed projection")
        except (OSError,EOFError,ValueError,zlib.error):
            return {"status":"RAW_ARCHIVE_UNAVAILABLE"}
    matches=[item for item in items if item[3]["MetaId"]==meta_id]
    if len(matches)!=1:return {"status":"AMBIGUOUS_NOTICE" if matches else "NO_NOTICE"}
    sec,loc,_,row=matches[0]
    if not row["Title"]:return {"status":"UNVERIFIED_NOTICE"}
    try:published=roc(row["Date_Published"])
    except ValueError:return {"status":"UNVERIFIED_NOTICE"}
    if cutoff<published:return {"status":"NOT_PUBLISHED_AT_CUTOFF"}
    result={"meta_id":meta_id,"title":row["Title"],"published":str(published),"as_of_date":as_of,
            "provenance":{"document_id":doc,"section_id":sec,"locator":loc,"url":URL,"raw_sha256":snapshot},"scope":SCOPE}
    try:end=deadline(row,published)
    except OriginalWindowUnknown as exc:return {**result,"status":"UNVERIFIED_DEADLINE","reason":str(exc)}
    except ValueError:return {**result,"status":"UNVERIFIED_DEADLINE"}
    if end is None:return {**result,"status":"NO_DEADLINE_LISTED"}
    original=row.get(ORIGINAL)
    if original is not None:
        result["original_clause"]={"text":original["quote"],"locator":f"{loc}/HTMLContent/p[{original['paragraph']}]"}
    result["validation_basis"]="index_and_original_clause" if original is not None else "legacy_index_fields_only"
    result["raw_verified"]=raw_dir is not None
    calendar=verify_calendar(published,end,cutoff,original)
    if calendar is None:return {**result,"status":"UNVERIFIED_DEADLINE"}
    return {**result,**calendar,"status":"VERIFIED_ARCHIVED_DEADLINE"}


def verify_calendar(published,end,cutoff,original=None):
    calendar,terms,claim=deadline_calendar(published,end,cutoff,original)
    solver=z3.Solver();solver.set(timeout=5000);solver.add(*terms)
    if solver.check(claim)==z3.sat and solver.check(z3.Not(claim))==z3.unsat:
        return calendar
    return None


def exact_agency_name(agency):
    if not isinstance(agency,str) or not 1<=len(agency.strip())<=120 or re.search(r"[;；\x00-\x1f]",agency):
        raise ValueError("exact issuing agency name required")
    return agency.strip()


def issuing_agencies(row):
    return list(dict.fromkeys(x.strip() for x in re.split(r"[;；]",row["PubGovName"]) if x.strip()))


def deadline_selection_model(rows, notices, cutoff, start_day, end_day):
    """Membership in a deadline window is distinct from publication by the cutoff."""
    known_by,first,last=z3.Ints("deadline_window_as_of deadline_window_from deadline_window_through")
    solver=z3.Solver()
    solver.set(timeout=5000)
    solver.add(known_by==cutoff.toordinal(),first==start_day.toordinal(),last==end_day.toordinal(),first<=last)
    selected=[entry["meta_id"] for entry in notices]
    ids=set(selected)
    candidates={meta for meta,*_ in rows}
    if len(ids)!=len(selected) or not ids<=candidates:
        return None
    mismatch=[z3.And(z3.BoolVal(belongs),published<=known_by,first<=end,end<=last)!=
              z3.BoolVal(meta in ids) for meta,belongs,published,end in rows]
    return solver,z3.Or(*mismatch)


def verify_deadline_selection(rows, notices, cutoff, end_day, *, start_day=None):
    """Prove which notice IDs belong to the window, including true zero results."""
    model=deadline_selection_model(rows,notices,cutoff,start_day or cutoff,end_day)
    if model is None:return False
    solver,mismatch=model
    return solver.check()==z3.sat and solver.check(mismatch)==z3.unsat


def deadline_window(c,snapshot,as_of,through,*,agency=None,start=None):
    """Read stated deadlines in an inclusive date window, known by as_of."""
    agency=exact_agency_name(agency) if agency is not None else None
    cutoff,end_day=iso_day(as_of),iso_day(through)
    start_day=cutoff if start is None else iso_day(start)
    if not 0<=(end_day-start_day).days<=366:
        raise ValueError("deadline window must span 0 to 366 days")
    if max(abs((start_day-cutoff).days),abs((end_day-cutoff).days))>366:
        raise ValueError("deadline bounds must be within 366 days of as-of")
    archive=exact_archive(c,snapshot)
    if archive is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,items=archive
    ids=Counter(item[3]["MetaId"] for item in items)
    notices=[];excluded=Counter();guarded=[];original_unresolved=0
    for sec,loc,_,row in items:
        meta_id=row["MetaId"]
        if not re.fullmatch(r"[1-9][0-9]{0,12}",meta_id) or ids[meta_id]!=1 or not row["Title"]:
            excluded["invalid_or_ambiguous_notice"]+=1
            continue
        try:
            published=roc(row["Date_Published"])
            end=deadline(row,published)
        except OriginalWindowUnknown as exc:
            excluded[str(exc)]+=1
            if published<=cutoff and (agency is None or agency in issuing_agencies(row)):
                original_unresolved+=1
            continue
        except ValueError:
            excluded["invalid_publication_or_deadline"]+=1
            continue
        if end is None:continue
        belongs=agency is None or agency in issuing_agencies(row)
        guarded.append((meta_id,belongs,published.toordinal(),end.toordinal()))
        if not belongs or published>cutoff or not start_day<=end<=end_day:continue
        original=row.get(ORIGINAL)
        calendar=verify_calendar(published,end,cutoff,original)
        if calendar is None:
            return {"status":"UNVERIFIED_WINDOW","notices":[]}
        notices.append({"meta_id":meta_id,"title":row["Title"],**calendar,
                        "validation_basis":"index_and_original_clause" if original is not None else "legacy_index_fields_only",
                        "provenance":{"document_id":doc,"section_id":sec,"locator":loc,
                                      "url":URL,"raw_sha256":snapshot}})
    if not verify_deadline_selection(guarded,notices,cutoff,end_day,start_day=start_day):
        return {"status":"UNVERIFIED_WINDOW","notices":[]}
    notices.sort(key=lambda item:(item["listed_deadline"],int(item["meta_id"])))
    return {"status":"PARTIAL_ARCHIVED_DEADLINE_WINDOW" if original_unresolved else "ARCHIVED_DEADLINE_WINDOW",
            "raw_sha256":snapshot,"as_of_date":as_of,"through_date":through,
            **({"unresolved_original_clauses":original_unresolved} if original_unresolved else {}),
            **({"from_date":str(start_day)} if start is not None else {}),
            **({"agency":agency} if agency is not None else {}),
            "archived_rows":len(items),"notices":notices,"excluded":dict(excluded),"scope":SCOPE}


def agency_inventory(c,snapshot,agency,as_of):
    """Index exact issuing agencies in one verified archive, not live coverage."""
    agency=exact_agency_name(agency)
    cutoff=iso_day(as_of)
    archive=exact_archive(c,snapshot)
    if archive is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,items=archive
    counts=Counter(item[3]["MetaId"] for item in items)
    notices=[];days=[];matches=[];excluded=Counter()
    for sec,loc,_,row in items:
        meta=row["MetaId"]
        if not re.fullmatch(r"[1-9][0-9]{0,12}",meta) or counts[meta]!=1 or not row["Title"]:
            excluded["invalid_or_ambiguous_notice"]+=1;continue
        try:published=roc(row["Date_Published"])
        except ValueError:
            excluded["invalid_publication_date"]+=1;continue
        agencies=issuing_agencies(row)
        days.append(published.toordinal())
        matches.append(agency in agencies)
        if published>cutoff or not matches[-1]:continue
        original=row["GazetteHTML"]
        if not re.fullmatch(r"https://gazette\.nat\.gov\.tw/EG_FileManager/eguploadpub/[A-Za-z0-9/_-]+/[A-Za-z0-9_-]+\.htm",original):
            original=None
        notices.append({"meta_id":meta,"title":row["Title"],"published":str(published),
                        "issuing_agencies":agencies,"document_kind":row["Doc_Style_SName"] or None,
                        "notice_url":original,
                        "provenance":{"document_id":doc,"section_id":sec,"locator":loc,
                                      "url":URL,"raw_sha256":snapshot}})
    cutoff_z3=z3.Int("agency_inventory_as_of")
    solver=z3.Solver();solver.set(timeout=5000);solver.add(cutoff_z3==cutoff.toordinal())
    known=[z3.If(z3.And(z3.BoolVal(belongs),published<=cutoff_z3),1,0) for published,belongs in zip(days,matches)]
    count=z3.Sum(known) if known else z3.IntVal(0)
    if solver.check()!=z3.sat or solver.check(count!=len(notices))!=z3.unsat:
        return {"status":"UNVERIFIED_INVENTORY","notices":[]}
    notices.sort(key=lambda row:(row["published"],int(row["meta_id"])))
    return {"status":"VERIFIED_AGENCY_INVENTORY","agency":agency,"as_of_date":as_of,
            "archived_rows":len(items),"matching_count":len(notices),"notices":notices,
            "excluded":dict(excluded),"scope":"Exact issuing agency in one archived batch; a link is not verified legal text or complete coverage."}


def evaluate(c,run,report,record,*,as_of=None):
    source=report.get(KEY,{})
    try:doc,snapshots=archived_snapshot(c,source)
    except LookupError:return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    except ValueError:return {"status":"SOURCE_INCOMPLETE","checks":[]}
    cutoff=date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo("Asia/Taipei")).date()
    ids = Counter(row["MetaId"] for _, _, _, row in snapshots)
    counts, excluded, by_day = Counter(), Counter(), Counter()
    checks, notices, publications = [], [], []
    for sec, loc, text, row in snapshots:
        id = row["MetaId"]
        if not re.fullmatch(r"[1-9][0-9]{0,12}", id) or ids[id] != 1 or not row["Title"]:
            excluded["missing_or_nonunique_identity"] += 1
            continue
        try:
            published = roc(row["Date_Published"])
        except ValueError:
            excluded["invalid_publication_date"] += 1
            continue
        if published > cutoff:
            excluded["future_publication"] += 1
            continue
        by_day[published.isoformat()] += 1
        publications.append((published, doc, loc, text, sec))
        try:end=deadline(row,published)
        except OriginalWindowUnknown as exc:
            excluded[str(exc)]+=1
            continue
        except ValueError:
            excluded["invalid_or_inconsistent_deadline"]+=1
            continue
        if end is None:
            counts["no_deadline_listed"]+=1
            continue
        original=row.get(ORIGINAL)
        date_result,terms,claim=deadline_calendar(published,end,cutoff,original)
        ev=evidence(c,doc,loc,text,sec)
        for name,condition,expected in (("stated",claim,"SAT"),("opposite",z3.Not(claim),"UNSAT")):
            solver=z3.Solver();solver.add(*terms,condition)
            checks.append(record(c,run,KEY,f"{id}:{cutoff}:{name}",solver,expected,[ev],SCOPE))
        counts[date_result["as_of_relation"]]+=1
        notices.append({"meta_id":id,**date_result,"evidence":ev})
    coverage = publication_coverage(c, run, publications, cutoff, record)
    coverage_status = "DIAGNOSTIC_Z3" if coverage and all(x["matched"] for x in coverage) else (
        "FAILED" if coverage else "NO_MODEL")
    status = "DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else (
        "FAILED" if checks else ("INVENTORY_ONLY" if by_day else "NO_MODEL"))
    if coverage_status=="FAILED":
        status="FAILED"
    # Keep proof diagnostics and input counts even on failure, but do not
    # publish either unverified family of derived calendar results.
    calendar_verified=status in ("DIAGNOSTIC_Z3","INVENTORY_ONLY") and coverage_status=="DIAGNOSTIC_Z3"
    return {"status": status, "scope": SCOPE, "as_of_date": str(cutoff),
            "raw_sha256": source["raw_sha256"],
            "publication_dates": dict(by_day) if coverage_status=="DIAGNOSTIC_Z3" else {},
            "publication_coverage": {"status": coverage_status, "archived_rows": len(publications),
                                     "checks": coverage},
            "counts": dict(counts) if calendar_verified else {}, "excluded": dict(excluded),
            "notices": notices if calendar_verified else [], "checks": checks}
