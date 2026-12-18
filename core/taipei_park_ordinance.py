"""A bounded cross-check of one Taipei ordinance version and its later gazette evidence."""
from datetime import date,datetime
from io import BytesIO
import json,re
from zoneinfo import ZoneInfo

from pypdf import PdfReader
import z3

from core.db import canonical,digest,document,section

TEXT="taipei_park_ordinance"
GAZETTE="taipei_park_effect_notice"
URLS={TEXT:"https://laws.gov.taipei/law/LawSearch/LawExport/FL004002?type=0",
      GAZETTE:"https://laws.gov.taipei/law/DraftPreview/DownloadFile/646"}
TITLE="臺北市公園管理自治條例"
ORDER="府法綜字第1133001468號"
NOTICE="府授工水字第1136013588號"
SCOPE=("The archived version and the city's subsequently published statement of effective date. "
       "Not a claim about current law, the prior version or applicability to a particular case.")
ROC=r"([0-9]{1,3})年([0-9]{1,2})月([0-9]{1,2})日"


def compact(text):return re.sub(r"\s+","",text)


def roc(y,m,d):return date(int(y)+1911,int(m),int(d)).isoformat()


def statute_rows(pdf):
    pages=[page.extract_text(extraction_mode="layout") for page in pdf.pages]
    body="\n\f\n".join(pages)
    identifier=re.search(r"法規名稱："+TITLE+r"修正日期：民國"+ROC+r"當次沿革：中華民國"+ROC+
                         r"臺北市政府"+ORDER+r"令修正公布全文19條；並自公布日施行",compact(pages[0]))
    if not identifier or roc(*identifier.groups()[:3])!=roc(*identifier.groups()[3:]):
        raise ValueError("unverified Taipei amendment identity")
    sections=list(re.finditer(r"(?m)^[ \t]*第[ \t]*([0-9]{1,2})[ \t]*條[ \t]*$",body))
    if [int(hit[1]) for hit in sections]!=list(range(1,20)):
        raise ValueError("missing or duplicate Taipei article")
    rows=[{"role":"header","locator":"pdf:page:1:header","title":TITLE,
           "published":roc(*identifier.groups()[:3]),"order":ORDER}]
    for i,heading in enumerate(sections):
        stop=sections[i+1].start() if i+1<len(sections) else len(body)
        text=body[heading.end():stop].strip().replace("\f","\n")
        if not text:raise ValueError("empty Taipei article")
        first=1+body[:heading.start()].count("\f");last=1+body[:stop].rstrip().count("\f")
        rows.append({"role":"article","article":i+1,"text":text,"locator":f"pdf:pages:{first}-{last}:article:{i+1}"})
    return rows


def gazette_rows(pdf):
    if len(pdf.pages)<40:raise ValueError("missing Taipei gazette pages")
    front=compact(pdf.pages[0].extract_text())
    page=compact(pdf.pages[39].extract_text())
    dates=re.findall(r"中華民國"+ROC+r"[（(]星期[一二三四五六日][）)]出版",front)
    notice=re.search("發文日期：中華民國"+ROC+"發文字號："+NOTICE,page)
    raw_match=re.findall(r"臺北市政府於"+ROC+r"[（(]([0-9]{1,3})[）)]"+ORDER+
                         r"令公布修正"+TITLE+r"，並於同年月([0-9]{1,2})日生效在案。",page)
    if "第40期" not in front or "113年第40期" not in page or len(dates)!=1 or not notice or len(raw_match)!=1:
        raise ValueError("unverified official effective date statement")
    y,m,d,order_year,effective=raw_match[0]
    issued,printed,published,starts=roc(*notice.groups()),roc(*dates[0]),roc(y,m,d),roc(y,m,effective)
    if y!=order_year or not published<=starts<=issued<=printed:
        raise ValueError("unverified Taipei date order")
    return [{"role":"cover","locator":"pdf:page:1:publication","published_issue":printed},
            {"role":"notice","locator":"pdf:page:40:effective-date","title":TITLE,"order":ORDER,"notice":NOTICE,
             "notice_date":issued,"promulgated":published,"stated_effective_date":starts}]


def version(key,sha,rows):return ["taipei_park_v1",key,sha,rows]


def store(c,key,raw,sha):
    if key not in URLS or len(raw)>15_000_000 or digest(raw)!=sha or not raw.startswith(b"%PDF-"):
        raise ValueError("Taipei PDF raw identity")
    reader=PdfReader(BytesIO(raw))
    if not 1<=len(reader.pages)<=200:raise ValueError("unverified Taipei PDF size")
    rows=(statute_rows if key==TEXT else gazette_rows)(reader)
    doc,new=document(c,key,"snapshot",version(key,sha,rows),sha,{"source_url":URLS[key],"rows":len(rows)})
    if new:
        for row in rows:section(c,doc,row["locator"],canonical(row))
    return {"status":"OBSERVED","raw_sha256":sha,"document_id":doc,"rows":len(rows)}


def archive(c,key,sha):
    header=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s ON s.id=d.source_id
       WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=? AND s.url=?
       ORDER BY d.fetched_at DESC,d.id LIMIT 1""",(key,sha,URLS[key])).fetchone()
    if not header:return None
    doc,h,meta,stamp=header
    try:
        meta=json.loads(meta);stamp=datetime.fromisoformat(stamp)
        if stamp.utcoffset() is None or meta.get("source_url")!=URLS[key] or meta.get("rows")!=(20 if key==TEXT else 2):return None
        rows=[(json.loads(raw),sid,loc) for sid,loc,raw in c.execute(
                "SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,))]
        positions=[row for row,sid,loc in rows if sid==digest([doc,loc]) and row["locator"]==loc]
        if len(rows)!=meta["rows"] or len(positions)!=len(rows):return None
        rows.sort(key=lambda x:x[0].get("article",0) if key==TEXT else x[0]["role"])
        if h!=digest(version(key,sha,[r for r,*_ in rows])):return None
        return doc,stamp.astimezone(ZoneInfo("Asia/Taipei")).date(),rows
    except (AttributeError,ValueError,TypeError,KeyError,OverflowError):
        return None


def date_model(promulgated,effective,printed,as_of,evidence_by,reported):
    order,start,issue,when,known,stage=z3.Ints("city_order_date stated_effect_date gazette_publication as_of evidence_by stage")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(order==promulgated.toordinal(),start==effective.toordinal(),issue==printed.toordinal(),
               when==as_of.toordinal(),known==evidence_by.toordinal(),order<=start,start<=issue,
               stage==z3.If(when<order,0,z3.If(known<issue,1,z3.If(when<start,2,3))))
    return solver,stage!=reported


def iso(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value):raise ValueError("dates must be YYYY-MM-DD")
    return date.fromisoformat(value)


def lookup(c,text_sha,gazette_sha,article,as_of,*,evidence_by=None):
    if any(not isinstance(h,str) or not re.fullmatch(r"[0-9a-f]{64}",h) for h in (text_sha,gazette_sha)):
        raise ValueError("two exact Taipei source SHA-256 digests required")
    if type(article) is not int or not 1<=article<=19:raise ValueError("article must be 1 through 19")
    day=iso(as_of)
    known=iso(evidence_by) if evidence_by is not None else None
    statute=archive(c,TEXT,text_sha);gazette=archive(c,GAZETTE,gazette_sha)
    if statute is None or gazette is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    capture=min(statute[1],gazette[1]);known=known or capture
    cover,note=gazette[2]
    header=statute[2][0]
    published,effective,printed=map(iso,(header[0]["published"],note[0]["stated_effective_date"],cover[0]["published_issue"]))
    if (header[0]["title"],header[0]["order"],header[0]["published"])!=(note[0]["title"],note[0]["order"],note[0]["promulgated"]):
        return {"status":"SOURCE_IDENTITY_MISMATCH"}
    if max(day,known)>capture:return {"status":"CUTOFF_AFTER_CAPTURE"}
    if published>statute[1] or printed>gazette[1]:return {"status":"UNVERIFIED_CHRONOLOGY"}
    stage=0 if day<published else 1 if known<printed else 2 if day<effective else 3
    solver,wrong=date_model(published,effective,printed,day,known,stage)
    if solver.check()!=z3.sat or solver.check(wrong)!=z3.unsat:return {"status":"UNVERIFIED_CHRONOLOGY"}
    if stage==0:return {"status":"BEFORE_PROMULGATION"}
    if stage==1:return {"status":"CORROBORATION_NOT_YET_PUBLISHED"}
    def provenance(key,sha,snapshot,item):
        return {"url":URLS[key],"raw_sha256":sha,"document_id":snapshot[0],"section_id":item[1],"locator":item[2]}
    article_row=statute[2][article]
    return {"status":"PROMULGATED_BEFORE_STATED_EFFECT" if stage==2 else "REPORTED_EFFECT_DATE_REACHED",
            "title":TITLE,"order":ORDER,"article":article,"text":article_row[0]["text"],
            "as_of":as_of,"evidence_by":known.isoformat(),"promulgated":published.isoformat(),
            "stated_effective_date":effective.isoformat(),"corroborating_issue_published":printed.isoformat(),
            "notice_date":note[0]["notice_date"],"scope":SCOPE,
            "provenance":{"article":provenance(TEXT,text_sha,statute,article_row),
                          "notice":provenance(GAZETTE,gazette_sha,gazette,note),
                          "issue_date":provenance(GAZETTE,gazette_sha,gazette,cover)}}
