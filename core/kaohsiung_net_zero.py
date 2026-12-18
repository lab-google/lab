"""Trace one official Kaohsiung ordinance through its reported legislative stages."""
from datetime import date,datetime
from io import BytesIO
import json,re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from pypdf import PdfReader
import z3

from core.db import canonical,digest,document,section

LAW="kaohsiung_net_zero_ordinance"
PROCESS="kaohsiung_net_zero_process"
URLS={
 LAW:"https://outlaw.kcg.gov.tw/Download.ashx?FileID=13672&id=10891&type=HLAW",
 PROCESS:"https://khsclimatechange.kcg.gov.tw/cp.aspx?n=A05DF40848E1DA2B",
}
TITLE="高雄市淨零城市發展自治條例"
ORDER="高市府環氣字第11302418200號"
SCOPE=("The council passage, Executive Yuan confirmation and municipal promulgation documented for this archive. "
       "Promulgation does not determine legal effect or practical application; no claim about future amendments.")
ROC=r"([0-9]{1,3})年([0-9]{1,2})月([0-9]{1,2})日"
HAN="一二三四五六七八九十"
NUMERALS=[*HAN,*["十"+x for x in HAN[:9]],"二十",*["二十"+x for x in HAN[:6]]]


def strip_space(s):return re.sub(r"\s+","",s)


def roc(parts):
    y,m,d=map(int,parts)
    return date(y+1911,m,d).isoformat()


def law_rows(raw):
    if not raw.startswith(b"%PDF-"):raise ValueError("official Kaohsiung PDF required")
    reader=PdfReader(BytesIO(raw))
    if not 1<=len(reader.pages)<=60:raise ValueError("unexpected Kaohsiung document length")
    pages=[page.extract_text(extraction_mode="layout") for page in reader.pages]
    lead=re.search(TITLE+r"中華民國"+ROC+ORDER+r"令制定",strip_space(pages[0]))
    if not lead:raise ValueError("wrong Kaohsiung ordinance identity")
    joined="\n\f\n".join(pages)
    numbered=list(re.finditer(r"(?m)^[ \t]*第[ \t]*(["+HAN+r"][ \t]*(?:["+HAN+r"][ \t]*){0,2})條[ \t]{2,}",joined))
    if [strip_space(n[1]) for n in numbered]!=NUMERALS:raise ValueError("missing or duplicate Kaohsiung articles")
    rows=[{"loc":"pdf:page:1:promulgation","title":TITLE,"order":ORDER,"promulgation":roc(lead.groups())}]
    for i,n in enumerate(numbered):
        end=numbered[i+1].start() if i+1<len(numbered) else len(joined)
        text=joined[n.end():end].strip().replace("\f","\n")
        first=1+joined[:n.start()].count("\f");last=1+joined[:end].rstrip().count("\f")
        if not text:raise ValueError("empty official article")
        rows.append({"loc":f"pdf:pages:{first}-{last}:article:{i+1}","article":i+1,"text":text})
    return rows


def process_rows(raw):
    dom=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    roots=dom.select("#ContentPlaceHolder1_data_midlle_cp")
    if len(roots)!=1 or dom.title is None or not dom.title.get_text(strip=True).endswith(TITLE):
        raise ValueError("wrong Kaohsiung process source")
    pattern=re.compile(r"制定本自治條例，於"+ROC+r"經議會通過，"+ROC+r"經行政院准予核定。")
    matches=[]
    for i,p in enumerate(roots[0].find_all("p"),1):
        for m in pattern.finditer(strip_space(p.get_text("",strip=True))):
            matches.append((i,m))
    if len(matches)!=1:raise ValueError("unverified Kaohsiung ruling stages")
    i,m=matches[0]
    return [{"loc":f"html:content:paragraph:{i}","title":TITLE,
             "passed":roc(m.groups()[:3]),"confirmed":roc(m.groups()[3:])}]


def version(key,sha,rows):return ["kaohsiung_net_zero_v1",key,sha,rows]


def store(c,key,raw,sha):
    if key not in URLS or len(raw)>15_000_000 or digest(raw)!=sha:raise ValueError("Kaohsiung archive bytes")
    rows=(law_rows if key==LAW else process_rows)(raw)
    doc,new=document(c,key,"snapshot",version(key,sha,rows),sha,{"source_url":URLS[key],"rows":len(rows)})
    if new:
        for r in rows:section(c,doc,r["loc"],canonical(r))
    return {"status":"OBSERVED","raw_sha256":sha,"document_id":doc,"rows":len(rows)}


def archive(c,key,sha):
    head=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s ON s.id=d.source_id
       WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=? AND s.url=?
       ORDER BY d.fetched_at DESC,d.id LIMIT 1""",(key,sha,URLS[key])).fetchone()
    if head is None:return None
    doc,fingerprint,meta,stamp=head
    try:
        md=json.loads(meta);stamp=datetime.fromisoformat(stamp)
        if md.get("source_url")!=URLS[key] or md.get("rows")!=(27 if key==LAW else 1) or stamp.utcoffset() is None:return None
        rows=[(json.loads(text),sec,loc) for sec,loc,text in c.execute(
            "SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,))]
        if len(rows)!=md["rows"] or any(row["loc"]!=loc or digest([doc,loc])!=sec for row,sec,loc in rows):return None
        rows.sort(key=lambda item:item[0].get("article",0))
        if digest(version(key,sha,[row for row,*_ in rows]))!=fingerprint:return None
        return doc,stamp.astimezone(ZoneInfo("Asia/Taipei")).date(),rows
    except (KeyError,TypeError,ValueError,OverflowError,AttributeError):
        return None


def procedure_model(passed,confirmed,promulgated,as_of,reported):
    council,cabinet,publication,check,stage=z3.Ints("council_passed cabinet_confirmed city_promulgated reference_day procedure_stage")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(council==passed.toordinal(),cabinet==confirmed.toordinal(),publication==promulgated.toordinal(),
               check==as_of.toordinal(),council<=cabinet,cabinet<=publication,
               stage==z3.If(check<council,0,z3.If(check<cabinet,1,z3.If(check<publication,2,3))))
    return solver,stage!=reported


def lookup(c,law_sha,process_sha,article,as_of):
    if any(not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{64}",sha) for sha in (law_sha,process_sha)):
        raise ValueError("two exact Kaohsiung raw archive SHA-256 values required")
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):
        raise ValueError("as-of must be YYYY-MM-DD")
    if type(article) is not int or not 1<=article<=26:raise ValueError("article must be 1–26")
    when=date.fromisoformat(as_of)
    law=archive(c,LAW,law_sha);process=archive(c,PROCESS,process_sha)
    if law is None or process is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    if when>min(law[1],process[1]):return {"status":"CUTOFF_AFTER_CAPTURE"}
    header=law[2][0];stages=process[2][0]
    if header[0]["title"]!=stages[0]["title"]:return {"status":"SOURCE_IDENTITY_MISMATCH"}
    a,b,d=map(date.fromisoformat,(stages[0]["passed"],stages[0]["confirmed"],header[0]["promulgation"]))
    if b>process[1] or d>law[1]:return {"status":"UNVERIFIED_PROCEDURE"}
    phase=0 if when<a else 1 if when<b else 2 if when<d else 3
    solver,wrong=procedure_model(a,b,d,when,phase)
    if solver.check()!=z3.sat or solver.check(wrong)!=z3.unsat:return {"status":"UNVERIFIED_PROCEDURE"}
    if phase==0:return {"status":"BEFORE_REPORTED_COUNCIL_PASSAGE"}
    def prov(key,sha,archive,row):return {"url":URLS[key],"raw_sha256":sha,"document_id":archive[0],"locator":row[2],"section_id":row[1]}
    result={"status":("COUNCIL_PASSED_ONLY","CABINET_CONFIRMED_NOT_PROMULGATED","PROMULGATED_VERSION_PRESENT")[phase-1],
            "title":TITLE,"as_of":as_of,"reported_council_passage":a.isoformat(),"scope":SCOPE,
            "provenance":{"procedure":prov(PROCESS,process_sha,process,stages)}}
    if phase>=2:result["reported_cabinet_confirmation"]=b.isoformat()
    if phase==3:
        row=law[2][article]
        result.update({"promulgated":d.isoformat(),"order":ORDER,"article":article,"text":row[0]["text"]})
        result["provenance"]["article"]=prov(LAW,law_sha,law,row)
        result["provenance"]["order"]=prov(LAW,law_sha,law,header)
    return result
