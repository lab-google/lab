"""Evidence for published regional disaster totals, not damages, compensation or eligibility."""
from fractions import Fraction
from datetime import datetime, timezone
import gzip
from io import BytesIO
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
import zlib

import z3

from core.corpus_reconciliation import _instant
from core.db import canonical, digest, document, evidence, section

Y113, Y114 = "moa_county_loss_113", "moa_county_loss_114"
BASE = "https://agrstat.moa.gov.tw/moasdweb/inquire/AdminStatReport.ashx?id="
URLS = {Y113: BASE+"1574_15_113", Y114: BASE+"1574_15_114"}
YEARS = {Y113: 113, Y114: 114}
FORM = "11260─02─07"
UNIT = "單位：產物損失、設施損失—新臺幣千元"
TITLE = "農業天然災害損失─按縣市別分"
VERSION = "moa_county_disaster_totals_v1"
SCOPE = ("Official displayed annual totals for the same report form and region, in thousands of NTD. "
         "Differences compare published rounded cells only, not exact losses, assistance, forecasts or eligibility.")
REGIONS = ("總計", "新北市", "臺北市", "桃園市", "臺中市", "臺南市", "高雄市", "宜蘭縣", "新竹縣", "苗栗縣",
           "彰化縣", "南投縣", "雲林縣", "嘉義縣", "屏東縣", "臺東縣", "花蓮縣", "澎湖縣", "基隆市", "新竹市",
           "嘉義市", "金門縣", "連江縣")
FIELDS = {"product": "產物損失", "facility": "設施損失"}
T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
P = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}p"
MIME = "application/vnd.oasis.opendocument.spreadsheet"
MAX = 500_000
XML_MAX = 2_000_000


def text(cell):
    return "".join("".join(p.itertext()) for p in cell.findall(P)).strip()


def head(row):
    # ODS pads sheets out to thousands of columns; materialize only A:K.
    cells = []
    for cell in row:
        if cell.tag not in (T+"table-cell", T+"covered-table-cell"):
            raise ValueError("unknown ODS cell type")
        n = int(cell.get(T+"number-columns-repeated", "1"))
        if not 1 <= n <= 16384:
            raise ValueError("unexpected ODS repeat")
        cells.extend([cell] * min(n, 11-len(cells)))
        if len(cells) == 11:
            break
    if len(cells) != 11:
        raise ValueError("unexpected ODS row width")
    return cells


def reported(cell, address):
    raw = text(cell)
    if cell.tag != T+"table-cell" or cell.get(T+"formula") is not None:
        raise ValueError("expected a sourced annual total cell")
    if raw == "-" and cell.get(O+"value") is None:
        return {"cell": address, "display": raw, "thousand_twd": None}
    stored = cell.get(O+"value", "")
    if (cell.get(O+"value-type") != "float"
            or not re.fullmatch(r"(?:0|[1-9][0-9]{0,2}(?:,[0-9]{3})*)", raw)
            or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,24})?", stored)):
        raise ValueError("ambiguous annual total literal")
    visible = int(raw.replace(",", ""))
    # Read displayed precision, but refuse inconsistent underlying ODS values.
    if visible != int(Fraction(stored)+Fraction(1,2)):
        raise ValueError("display and stored total do not agree")
    return {"cell": address, "display": raw, "thousand_twd": visible}


def parse(key, raw):
    if len(raw) > MAX:
        raise ValueError("oversized annual source")
    with ZipFile(BytesIO(raw)) as z:
        if z.namelist().count("content.xml") != 1 or z.namelist().count("mimetype") != 1:
            raise ValueError("ambiguous ODS members")
        if z.getinfo("mimetype").file_size != len(MIME) or z.read("mimetype") != MIME.encode("ascii"):
            raise ValueError("wrong ODS type")
        with z.open("content.xml") as f:
            xml = f.read(XML_MAX+1)
    if len(xml) > XML_MAX or b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
        raise ValueError("unverified ODS content")
    root = ET.fromstring(xml.decode("utf-8"))
    sheet = root.find(O+"body/"+O+"spreadsheet/"+T+"table")
    if sheet is None or sheet.get(T+"name") != "1":
        raise ValueError("missing first annual totals sheet")
    rows = sheet.findall(T+"table-row")
    lead = len(REGIONS) + 8
    if len(rows) < lead or any(r.get(T+"number-rows-repeated", "1") != "1" for r in rows[:lead]):
        raise ValueError("unexpected annual totals row layout")
    data = [head(r) for r in rows[:lead]]
    # Bind form, actual year and the annual-total headers, not the attachment name or event columns.
    def tx(i,j):
        return re.sub(r"\s+", "", text(data[i-1][j-1]))
    year = YEARS[key]
    title = tx(4,1)
    if (title != TITLE + ("(第二次修正)" if year == 113 else "")
            or tx(6,1) != f"中華民國{year}年" or tx(2,11) != FORM
            or tx(5,9) != UNIT or tx(7,3) != "總計"
            or tuple(tx(8,j) for j in (3,4)) != tuple(FIELDS.values())):
        raise ValueError("annual report form, year, unit or totals columns mismatch")
    if tuple(tx(i,1) for i in range(9,lead+1)) != REGIONS:
        raise ValueError("county sequence changed, duplicate, missing or unexpected subtotal")
    for row in rows[lead:]:
        if any(text(c) for c in head(row)[:4]):
            raise ValueError("ambiguous additional annual totals row")
    return {r: {"sheet": "1", "region_cell": f"A{i}", "statistical_roc_year": year,
                "title": title, "form": FORM, "unit_cell": "I5",
                "values": {k: reported(data[i-1][j-1],f"{col}{i}") for k,j,col in
                           (("product",3,"C"),("facility",4,"D"))}}
            for i,r in enumerate(REGIONS,9)}


def store(c,key,raw,h):
    if digest(raw) != h:
        raise ValueError("wrong source digest")
    rows = parse(key,raw)
    doc,new = document(c,key,VERSION,[key,VERSION,h,rows],h,{"source_url":URLS[key]})
    if new:
        for label,row in rows.items():
            section(c,doc,label,canonical(row))
    return {"status":"OBSERVED","raw_sha256":h,"rows":len(rows),"document_id":doc}


def verify(c,root,key,h,known):
    with gzip.open(Path(root)/(h+".gz"),"rb") as f:
        raw = f.read(MAX+1)
    if digest(raw) != h:
        raise ValueError("bad raw archive digest")
    rows = parse(key,raw)
    found = c.execute("""SELECT d.id,d.sha256,d.fetched_at,d.metadata FROM documents d
        JOIN sources s ON d.source_id=s.id
        WHERE s.id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",
        (key,URLS[key],VERSION,h)).fetchall()
    if not found:
        raise ValueError("no matching archived document")
    date_rows = sorted((_instant(stamp),doc,v,m) for doc,v,stamp,m in found)
    when,doc,contents,meta = date_rows[0]
    if when > known:
        raise LookupError("snapshot not observed at cutoff")
    expected = sorted((digest([doc,k]),k,canonical(v)) for k,v in rows.items())
    actual = c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if (actual != expected or contents != digest([key,VERSION,h,rows])
            or meta != canonical({"source_url":URLS[key]})):
        raise ValueError("indexed rows do not match archive")
    return {"document_id":doc,"raw_sha256":h,"url":URLS[key],"observed_at":when.isoformat(),"rows":rows}


def packet(c,root,shas,known_at):
    if len(shas)!=2 or any(not re.fullmatch(r"[0-9a-f]{64}", h) for h in shas):
        raise ValueError("two exact digests required")
    instant = _instant(known_at)
    try:
        reports = [verify(c,root,k,h,instant) for k,h in zip(URLS,shas,strict=True)]
    except LookupError:
        return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (OSError,EOFError,ValueError,ET.ParseError,BadZipFile,zlib.error):
        return {"status":"UNVERIFIED_ARCHIVE"}
    return {"status":"VERIFIED","known_at":instant.isoformat(),"reports":reports}


def compare(reports,region):
    raw = [r["rows"][region]["values"] for r in reports]
    solver = z3.Solver()
    solver.set(timeout=5000)
    items, facts = {}, []
    for k,title in FIELDS.items():
        a,b = [r[k]["thousand_twd"] for r in raw]
        if a is None or b is None:
            items[k] = {"column":title,"status":"MISSING_PUBLISHER_AMOUNT"}
            continue
        x,y = z3.Ints(k+"_113 "+k+"_114")
        solver.add(x==a,y==b)
        delta = b-a
        facts.append(y-x==delta)
        items[k] = {"column":title,"status":"VERIFIED_DISPLAY_DIFFERENCE",
                    "delta_thousand_twd":delta,"direction":"increased" if delta>0 else "decreased" if delta<0 else "unchanged"}
    return solver, z3.And(*facts) if facts else None, items


def lookup(c,root,shas,region,known_at):
    if region not in REGIONS:
        return {"status":"REGION_NOT_IN_REPORT"}
    p = packet(c,root,shas,known_at)
    if p["status"] != "VERIFIED":
        return p
    reports = p["reports"]
    solver, claim, columns = compare(reports,region)
    if claim is not None and (solver.check(claim)!=z3.sat or solver.check(z3.Not(claim))!=z3.unsat):
        return {"status":"PROOF_UNVERIFIED"}
    return {"status":"VERIFIED_ARCHIVED_TOTALS" if claim is not None else "NO_COMPARABLE_AMOUNTS",
            "region":region,"known_at":p["known_at"],"comparison":columns,"scope":SCOPE,
            "evidence":[{**{k:v for k,v in r.items() if k!="rows"},"row":r["rows"][region],
                         "section_id":digest([r["document_id"],region])} for r in reports]}


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):
        return {"status":"SOURCE_UNAVAILABLE"}
    p = packet(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if p["status"] != "VERIFIED":
        return p
    reports = p["reports"]
    checks = []
    for label in REGIONS:
        solver,claim,_ = compare(reports,label)
        if claim is None:
            continue
        refs = [evidence(c,r["document_id"],label,canonical(r["rows"][label]),digest([r["document_id"],label]))
                for r in reports]
        for side,predicate,expected in (("joined",claim,"SAT"),("alternative",z3.Not(claim),"UNSAT")):
            solver.push();solver.add(predicate)
            checks.append(record(c,run,"moa_archived_disaster_totals",label+":"+side,solver,expected,refs,SCOPE))
            solver.pop()
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "PROOF_UNVERIFIED",
            "verified_regions": len(checks)//2, "checks":checks}
