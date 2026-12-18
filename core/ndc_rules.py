"""Official administrative-rule inventory for two NDC exports; not current legal advice."""
from collections import Counter
from datetime import date,datetime
import json
import re
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import z3

from core.db import canonical,digest,document,evidence,section

URLS={
 "ndc_rules_159_1":"https://ws.ndc.gov.tw/Download.ashx?icon=..xml&n=MTU5SUkxLnhtbA%3D%3D&u=LzAwMS9hZG1pbmlzdHJhdG9yLzEwL3JlbGZpbGUvNTc4MS8yNjE5Mi9lZjliMDc3Yi04YzI2LTRlYzctYTE5My1mOTFkNDU2NjRiNmIueG1s",
 "ndc_rules_159_2":"https://ws.ndc.gov.tw/001/administrator/10/relfile/5781/26192/18370f9e-4372-4b12-8224-3a2f4c54921e.xml",
}
CATALOG="https://data.gov.tw/dataset/39506"
LEVELS=dict(zip(URLS,("05:行政規則§159,II,1","06:行政規則§159,II,2")))
FIELDS=("法規位階","法規名稱","法規網址","法規類別","法規異動日期","生效日期","廢止註記","法規內容")
CLASSES=("INLINE_TEXT","ATTACHMENT_LISTED_NO_INLINE_TEXT","NO_INLINE_TEXT_OR_ATTACHMENTS")
SCOPE=("Coverage of inline text in two exact NDC exports, not attachment contents or completeness of all administrative rules. "
       "Export, capture, source flags and legal effect are different.")
RULE_URL=r"https://theme\.ndc\.gov\.tw/lawout/LawContent\.aspx\?id=([A-Z]{2}[0-9]{6})"


def stored_payload(key,sha,exported,rows):
    return ["ndc_rules_v1",key,sha,exported,rows]


def store(c,key,raw,sha):
    if key not in URLS or len(raw)>8_000_000 or digest(raw)!=sha:raise ValueError("NDC raw identity mismatch")
    xml=raw.decode("utf-8-sig")
    if re.search(r"<!\s*(DOCTYPE|ENTITY)",xml,re.I):raise ValueError("unsupported NDC markup")
    try:root=ET.fromstring(xml)
    except ET.ParseError as exc:raise ValueError("invalid NDC XML") from exc
    exported=root.get("匯出時間","")
    if root.tag!="LAWS" or not 1<=len(root)<=500 or not re.fullmatch(r"[0-9]{8}_[0-9]{9}",exported):
        raise ValueError("invalid NDC export")
    export_day=datetime.strptime(exported,"%Y%m%d_%H%M%S%f").date().isoformat()
    rows=[];seen=set()
    for node in root:
        vals={}
        if node.tag!="法規":raise ValueError("invalid NDC record")
        for tag in FIELDS:
            found=[child for child in node if child.tag.rsplit("}",1)[-1]==tag]
            if len(found)!=1 or found[0].tag!=tag or len(found[0]) or found[0].attrib:
                raise ValueError("non-scalar or duplicate NDC field")
            vals[tag]=(found[0].text or "").strip()
        match=re.fullmatch(RULE_URL,vals["法規網址"])
        if not match or match.group(1) in seen or vals["法規位階"]!=LEVELS[key] or not vals["法規名稱"]:
            raise ValueError("invalid NDC document identity")
        seen.add(match.group(1))
        rows.append({"id":match.group(1),"title":vals["法規名稱"],"url":vals["法規網址"],"category":vals["法規類別"],
                     "source_change_date":vals["法規異動日期"],"source_effective_date":vals["生效日期"],
                     "source_repeal_note":vals["廢止註記"],"inline_text":vals["法規內容"],"attachment_count":len(node.findall("附件"))})
    payload=stored_payload(key,sha,export_day,rows)
    doc,new=document(c,key,"snapshot",payload,sha,{"rows":len(rows),"source_url":URLS[key],"export_date":export_day})
    if new:
        for i,row in enumerate(rows):section(c,doc,f"LAWS/法規[{i+1}]:{row['id']}",canonical(row))
    return {"status":"OBSERVED","raw_sha256":sha,"document_id":doc,"rows":len(rows),"export_date":export_day}


def archive(c,key,sha,*,doc=None):
    head=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s ON s.id=d.source_id
       WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=? AND s.url=? AND (? IS NULL OR d.id=?)
       ORDER BY d.fetched_at DESC,d.id LIMIT 1""",(key,sha,URLS[key],doc,doc)).fetchone()
    if not head:return None
    doc,version,meta,stamp=head
    try:
        metadata=json.loads(meta); count=metadata["rows"]; exported=metadata["export_date"]
        time=datetime.fromisoformat(stamp)
        if (metadata.get("source_url")!=URLS[key] or type(count) is not int or not 1<=count<=500
                or time.utcoffset() is None):
            return None
        captured=time.astimezone(ZoneInfo("Asia/Taipei")).date()
        if date.fromisoformat(exported)>captured:return None
        found=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
        if len(found)!=count:return None
        indexed={}
        for sec,loc,txt in found:
            row=json.loads(txt)
            hit=re.fullmatch(r"LAWS/法規\[([1-9][0-9]*)\]:([A-Z]{2}[0-9]{6})",loc)
            if not hit or hit[2]!=row["id"] or sec!=digest([doc,loc]) or int(hit[1]) in indexed:return None
            indexed[int(hit[1])]=(row,sec,loc,txt)
        rows=[indexed[i] for i in range(1,count+1)]
        if digest(stored_payload(key,sha,exported,[r for r,*_ in rows]))!=version:return None
        return doc,date.fromisoformat(exported),captured,rows
    except (AttributeError,KeyError,TypeError,ValueError,OverflowError):
        return None


def classification(row):
    if row["inline_text"]:return CLASSES[0]
    return CLASSES[1] if row["attachment_count"] else CLASSES[2]


def coverage_model(rows,counts,exported,cutoff):
    solver=z3.Solver();solver.set(timeout=5000)
    classes=[z3.Int(f"body_status_{i}") for i in range(len(rows))]
    solver.add(*(v==CLASSES.index(classification(row)) for v,row in zip(classes,rows)))
    exported_on=z3.Int("ndc_export_day")
    cutoff_day=z3.Int("ndc_reference_day")
    solver.add(exported_on==exported.toordinal(),cutoff_day==cutoff.toordinal())
    mismatch=[z3.Sum([z3.If(v==i,1,0) for v in classes])!=counts.get(name,0) for i,name in enumerate(CLASSES)]
    return solver,z3.Or(exported_on>cutoff_day,*mismatch)


def report_archives(c,receipts,as_of,*,rule_id=None,record=None,run=None):
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):
        raise ValueError("as-of must be YYYY-MM-DD")
    cutoff=date.fromisoformat(as_of)
    if rule_id is not None and (not isinstance(rule_id,str) or not re.fullmatch(r"[A-Z]{2}[0-9]{6}",rule_id)):
        raise ValueError("exact NDC rule id required")
    snapshots={};seen=set();summaries={};checks=[];requested=None
    for key in URLS:
        receipt=receipts.get(key,{})
        sha=receipt.get("raw_sha256")
        if not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{64}",sha):
            return {"status":"SNAPSHOT_UNAVAILABLE","source":key}
        snap=archive(c,key,sha,doc=receipt.get("document_id"))
        if snap is None:return {"status":"SNAPSHOT_UNAVAILABLE","source":key}
        doc,export,captured,rows=snap
        if cutoff<export:return {"status":"NOT_EXPORTED_BY_CUTOFF","source":key}
        if cutoff>captured:return {"status":"CUTOFF_AFTER_CAPTURE","source":key}
        ids={row["id"] for row,*_ in rows}
        if len(ids)!=len(rows) or ids&seen:return {"status":"AMBIGUOUS_RULE_ID"}
        seen|=ids
        snapshots[key]=(doc,export,captured,rows,sha)
    for key,(doc,export,captured,rows,sha) in snapshots.items():
        counts=Counter(classification(row) for row,*_ in rows)
        solver,bad=coverage_model([r for r,*_ in rows],counts,export,cutoff)
        if solver.check()!=z3.sat or solver.check(bad)!=z3.unsat:
            return {"status":"UNVERIFIED_COVERAGE","source":key}
        if record is not None:
            ev=[evidence(c,doc,loc,raw,sec) for _,sec,loc,raw in rows]
            for name,term,expected in (("source_witness",z3.BoolVal(True),"SAT"),("incorrect_partition",bad,"UNSAT")):
                solver.push();solver.add(term)
                checks.append(record(c,run,key,name,solver,expected,ev,SCOPE))
                solver.pop()
        provenance={"url":URLS[key],"raw_sha256":sha,"document_id":doc}
        for row,sec,loc,_ in rows:
            if row["id"]==rule_id:
                requested={**row,"body_status":classification(row),"provenance":{**provenance,"section_id":sec,"locator":loc}}
        summaries[key]={"source_level":LEVELS[key],"records":len(rows),"body_counts":dict(counts),
                        "inline_text_coverage":{"numerator":counts[CLASSES[0]],"denominator":len(rows)},
                        "source_repeal_notes":sum(bool(r["source_repeal_note"]) for r,*_ in rows),
                        "export_date":export.isoformat(),"snapshot_capture_date_taipei":captured.isoformat(),
                        "export_age_days_at_cutoff":(cutoff-export).days,"provenance":provenance}
    if any(not x["matched"] for x in checks):return {"status":"UNVERIFIED_COVERAGE","checks":checks}
    if rule_id is not None and requested is None:return {"status":"NO_RULE_IN_ARCHIVE"}
    result={"status":"VERIFIED_ARCHIVED_NDC_RULE_COVERAGE","as_of":as_of,"catalog":CATALOG,
            "sources":summaries,"scope":SCOPE}
    if record is not None:result["checks"]=checks
    if requested is not None:result["rule"]=requested
    return result


def lookup(c,first,second,as_of,rule_id=None):
    return report_archives(c,{k:{"raw_sha256":sha} for k,sha in zip(URLS,(first,second))},as_of,rule_id=rule_id)


def evaluate(c,run,report,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):
        return {"status":"SOURCE_UNAVAILABLE","checks":[]}
    now=datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
    data=report_archives(c,report,now,record=record,run=run)
    if data["status"]=="VERIFIED_ARCHIVED_NDC_RULE_COVERAGE":data["status"]="DIAGNOSTIC_Z3"
    return data
