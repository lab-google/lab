"""Reproduce three archived remittance clauses; never authorize a transfer."""
from datetime import datetime, timezone
import gzip
from pathlib import Path
from zoneinfo import ZoneInfo
import re
import zlib

import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section
from core.legal_numeric import cnint
from core.payment_limit_evidence import RULE,TEMPLATE,URLS,MAX,NT,source_tiers

KIND="fsc-remittance-clauses-v1"
STATUS="CORROBORATED_ARCHIVED_REMITTANCE_CLAUSES"
SCOPE=("Published third subclauses only; incoming and outgoing monthly counters are distinct. "
       "Other clauses, including FX conversion/week limits and source-of-funds restrictions, are not included. Not an effective-law determination, transfer permission, balance, service availability or executed payment.")
PREFIX="國內外小額匯兌之每筆金額，以"+NT+"為限。"
MONTH="使用者辦理國內外小額匯兌之每月累計收款及付款金額，分別以"+NT+"為限"
SCOPED="自同機構之直系血親或監護人電子支付帳戶進行國內外小額匯兌之收款金額，每月累計以"+NT+"為限。"


def rows(key,raw):
    locator,edition,tiers=source_tiers(key,raw)
    result=[]
    specs=((PREFIX+"個人"+MONTH+"；非個人"+MONTH+"。",("per_transfer_twd","personal_month_each_direction_twd","nonpersonal_month_each_direction_twd")),
           (PREFIX,("per_transfer_twd",)),(SCOPED,("scoped_incoming_month_twd",)))
    for i,(tier,(pattern,fields)) in enumerate(zip(tiers,specs,strict=True),1):
        # The standard template has separate unnumbered paragraphs after tier III.
        clause=tier.split("（三）")[1]
        m=re.match(pattern,clause)
        if (not m or (i<3 and m.end()!=len(clause)) or
                (i==3 and clause[m.end():] and not
                 clause[m.end():].startswith("使用者得透過本公司同意之方式" if key==TEMPLATE else "前項各類電子支付帳戶辦理代理收付實質交易款項"))):
            raise ValueError("unsupported remittance clause or extra condition")
        vals=[cnint(x) for x in m.groups()]
        if not all(0<v<100_000_000 for v in vals):raise ValueError("unverified amount")
        result.append({"tier":i,"locator":f"{locator}:tier{i}:sub3","edition_date":edition,
                       "excerpt":m[0],"values":dict(zip(fields,vals,strict=True))})
    return result


def meta(key):
    return {"parser":KIND,"url":URLS[key]}


def store_if_supported(c,key,raw,sha):
    if digest(raw)!=sha:raise ValueError("FSC remittance hash mismatch")
    try: clauses=rows(key,raw)
    except ValueError:return "UNSUPPORTED_CLAUSE"
    doc,new=document(c,key,KIND,[KIND,key,sha,clauses],sha,meta(key))
    if new:
        for r in clauses:section(c,doc,r["locator"],canonical(r))
    return "OBSERVED"


def verify(c,raw_dir,key,sha,cutoff):
    with gzip.open(Path(raw_dir)/(sha+".gz"),"rb") as f:raw=f.read(MAX+1)
    if len(raw)>MAX or digest(raw)!=sha:raise ValueError("raw mismatch")
    clauses=rows(key,raw)
    hdr=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s
        ON s.id=d.source_id WHERE s.id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",
        (key,URLS[key],KIND,sha)).fetchall()
    if not hdr:raise ValueError("missing SQLite edition")
    observed=sorted((_instant(ts),doc,h,m) for doc,h,m,ts in hdr)
    eligible=[o for o in observed if o[0]<=cutoff]
    if not eligible:raise LookupError("not yet observed")
    t,doc,h,m=eligible[0]
    if clauses[0]["edition_date"]>t.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat():
        raise ValueError("document edition postdates observation")
    if h!=digest([KIND,key,sha,clauses]) or m!=canonical(meta(key)):raise ValueError("SQLite version mismatch")
    expected=sorted((digest([doc,r["locator"]]),r["locator"],canonical(r)) for r in clauses)
    actual=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
    if actual!=expected:raise ValueError("SQLite sections mismatch")
    return {"document_id":doc,"raw_sha256":sha,"source_url":URLS[key],"observed_at":t.isoformat(),
            "clauses":[{**r,"section_id":digest([doc,r["locator"]])} for r in clauses]}


def proofs(v):
    # Model only conditions in the selected subclauses. An absence of coverage is
    # not a prohibition, nor does meeting the bound make a real transaction permitted.
    n,rec,pay=z3.Ints("remittance_amount_twd month_receipts_twd month_payments_twd")
    per,same,kin,guardian=z3.Bools("personal_account same_institution lineal_relative legal_guardian")
    covered=z3.And(same,z3.Or(kin,guardian))
    positive=z3.And(n>=0,rec>=0,pay>=0)
    one,two,three=v
    a=one["per_transfer_twd"]; b=two["per_transfer_twd"]
    monthly=z3.If(per,one["personal_month_each_direction_twd"],one["nonpersonal_month_each_direction_twd"])
    cap=three["scoped_incoming_month_twd"]
    f1=z3.And(positive,n<=a,rec<=monthly,pay<=monthly)
    f2=z3.And(positive,n<=b)
    f3=z3.And(positive,covered,rec<=cap)
    return [
        (1,"both_monthly_counters_at_bound","SAT",z3.And(f1,per,rec==monthly,pay==monthly,n==a)),
        (1,"either_monthly_direction_above_bound","UNSAT",z3.And(f1,z3.Or(rec>monthly,pay>monthly))),
        (1,"nonpersonal_month_boundary","SAT",z3.And(f1,z3.Not(per),rec==monthly,n==a)),
        (1,"per_transfer_overflow","UNSAT",z3.And(f1,n>a)),
        (2,"per_transfer_boundary","SAT",z3.And(f2,n==b)),
        (2,"per_transfer_overflow","UNSAT",z3.And(f2,n>b)),
        (3,"same_institution_guardian_at_boundary","SAT",z3.And(f3,z3.Not(kin),guardian,rec==cap)),
        (3,"same_institution_lineal_at_boundary","SAT",z3.And(f3,kin,z3.Not(guardian),rec==cap)),
        (3,"not_within_extracted_relationship","UNSAT",z3.And(f3,z3.Or(z3.Not(same),z3.And(z3.Not(kin),z3.Not(guardian))))),
        (3,"scoped_monthly_receipts_overflow","UNSAT",z3.And(f3,rec>cap)),
    ]


def lookup(c,raw_dir,rule_sha,template_sha,known_at):
    cutoff=_instant(known_at)
    if not all(isinstance(s,str) and re.fullmatch(r"[0-9a-f]{64}",s) for s in (rule_sha,template_sha)):
        raise ValueError("exact lowercase SHA-256 required")
    try: packets={k:verify(c,raw_dir,k,sha,cutoff) for k,sha in ((RULE,rule_sha),(TEMPLATE,template_sha))}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (OSError,EOFError,ValueError,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    values=[[r["values"] for r in packets[k]["clauses"]] for k in (RULE,TEMPLATE)]
    if values[0]!=values[1]:return {"status":"SOURCE_DISAGREEMENT"}
    checked=[]
    for tier,name,wanted,predicate in proofs(values[0]):
        solver=z3.Solver();solver.set(timeout=5000);solver.add(predicate)
        actual=str(solver.check()).upper()
        if actual!=wanted:return {"status":"PROOF_UNVERIFIED"}
        checked.append({"tier":tier,"name":name,"status":actual})
    return {"status":STATUS,"known_at":cutoff.isoformat(),"source_packets":packets,"limits_by_tier":values[0],
            "checks":checked,"scope":SCOPE}


def audit(c,run,report,raw_dir,record):
    if any(report.get(k,{}).get("remittance")!="OBSERVED" for k in (RULE,TEMPLATE)):
        return {"status":"SOURCE_UNAVAILABLE"}
    found=lookup(c,raw_dir,report[RULE]["raw_sha256"],report[TEMPLATE]["raw_sha256"],datetime.now(timezone.utc).isoformat())
    if found["status"]!=STATUS:return found
    checks=[]
    for tier,name,wanted,predicate in proofs(found["limits_by_tier"]):
        refs=[]
        for p in found["source_packets"].values():
            clause=p["clauses"][tier-1];clause_id=clause["section_id"]
            dbrow={k:v for k,v in clause.items() if k!="section_id"}
            refs.append(evidence(c,p["document_id"],clause["locator"],canonical(dbrow),clause_id))
        solver=z3.Solver();solver.set(timeout=5000);solver.add(predicate)
        checks.append(record(c,run,"fsc_remittance_clause",f"tier{tier}_{name}",solver,wanted,refs,SCOPE))
    return {"status":STATUS if all(r["matched"] for r in checks) else "PROOF_UNVERIFIED","checks":checks}
