"""Replay two hash-verified CBC archives through isolated SQLite and Z3."""
import argparse
from contextlib import closing
import json
from pathlib import Path

from core.cbc_term_changes import compare
from core.cbc_term_deposits import KINDS
from core.db import check,connect,digest,evidence,source
from core.official_finance import URL,locator,snapshot_version
from core.pipeline import index
from core.rehydrate import reload_solver_models
from core.usability import record

KEY="bank_deposit_cbc"
MAX_BYTES=8_000_000


def replay(older,newer,older_sha256,newer_sha256):
    with closing(connect(":memory:")) as c:
        source(c,KEY,URL,"historical CBC archive")
        def read(raw,expected):
            if not 0<len(raw)<=MAX_BYTES or digest(raw)!=expected:
                raise ValueError("CBC archive checksum or size mismatch")
            receipt=index(c,KEY,raw,expected)
            doc=receipt["document_id"]
            rows=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
            stored=c.execute("SELECT sha256 FROM documents WHERE id=? AND source_id=? AND raw_sha256=?",
                             (doc,KEY,expected)).fetchone()
            parsed=[(sid,loc,text,json.loads(text)) for sid,loc,text in rows]
            if (not stored or len(parsed)!=receipt["rows"] or any(loc!=locator(row) for _,loc,_,row in parsed)
                    or stored[0]!=digest(snapshot_version(expected,[row for *_,row in parsed]))):
                raise ValueError("CBC snapshot readback mismatch")
            return [(row,evidence(c,doc,loc,text,sid)) for sid,loc,text,row in parsed if row["kind"] in KINDS]

        older_rows=read(older,older_sha256)
        newer_rows=read(newer,newer_sha256)
        run="cbc-comparison-"+digest([older_sha256,newer_sha256])[:16]
        findings=compare(c,run,older_rows,newer_rows,record)
        rebuilt=reload_solver_models(c,run)
        if findings["checks"] and (findings["status"]!="DIAGNOSTIC_Z3" or rebuilt["status"]!="PASS"
                or rebuilt["reloaded"]!=len(findings["checks"])):
            raise ValueError("CBC comparison did not round-trip")
        check(c)
    findings.pop("checks")
    return {**findings,"older_sha256":older_sha256,"newer_sha256":newer_sha256,"models_reloaded":rebuilt["reloaded"]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("older",type=Path)
    p.add_argument("newer",type=Path)
    p.add_argument("--older-sha256",required=True)
    p.add_argument("--newer-sha256",required=True)
    a=p.parse_args()
    try:
        with a.older.open("rb") as older,a.newer.open("rb") as newer:
            result=replay(older.read(MAX_BYTES+1),newer.read(MAX_BYTES+1),a.older_sha256,a.newer_sha256)
    except (ValueError,OSError) as exc:
        p.error(str(exc))
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
