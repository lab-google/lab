"""Archive the two independent meanings of a voucher's dates, not case advice."""
from datetime import date,datetime,timezone
import gzip
from io import BytesIO
from pathlib import Path
import re
from zoneinfo import ZoneInfo
import zlib

from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PyPdfError
import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section
from core.legal_numeric import cnint

RULE,CPC="ey_voucher_contract_2020","cpc_voucher_usage_notice"
URLS={RULE:"https://www.ey.gov.tw/File/3CA2809FE5053D1?A=C",
      CPC:"https://cpc.ey.gov.tw/Page/E28097855E54084D/8e693814-9b69-4245-8636-c602d04f70e9"}
VERSION="voucher_temporal_scope_v1"
LIMIT=1_000_000
STATUS="VERIFIED_ARCHIVED_RULE_TEXT"
SCOPE=("Tests the wording of one archived joint notice only. Assumed in-scope is not inferred from a label, "
       "promotional end dates and other restrictions are not adjudicated, and neither performance nor "
       "recovery nor applicable current law is determined.")
ADOPTION=("unknown","yes","no")
KINDS=("assumed-in-scope","free-discount","electronic-money-ticket","unknown")
TITLE="商品(服務)禮券定型化契約應記載及不得記載事項"
ISSUE="經商字第10802414950號"
MINIMUM=r"二、發行人應依下列方式之一提供消費者自出售日起算至少([一二三四五六七八九十]+)年期間之履約保障機制："
CONTINUED=r"\(六\)履約保障機制，並載明逾保障期間者，發行人仍負履約責任。"
NO_EXPIRY=r"參、不得記載事項一、不得記載使用期限。"
EXCLUDE=r"前項所稱商品\(服務\)禮券不包括發行人無償發行之抵用券、折扣\(價\)券，及電子票證發行管理條例所稱之電子票證。"
WHEN=r"中華民國(\d{3})年(\d{1,2})月(\d{1,2})日以"+ISSUE+r"[^。]{1,400}公告訂定。自(\d{3})年(\d{1,2})月(\d{1,2})日生效，但業者得自願自公告日起適用。"


def unique(xs):
    if len(xs)!=1:raise ValueError("missing or ambiguous voucher clause")
    return xs[0]


def normalized(s):
    return re.sub(r"\s+","",s).replace("（","(").replace("）",")")


def roc(year,month,day):
    return date(int(year)+1911,int(month),int(day)).isoformat()


def parse(key,raw):
    if len(raw)>LIMIT:raise ValueError("source archive too large")
    if key==CPC:
        dom=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
        main=unique(dom.select(".words .words_content .data_left"))
        heading=unique(dom.select(".words .h2")).get_text(" ",strip=True)
        if "參觀旅展購買" not in heading or "禮券應注意哪些事項" not in heading:
            raise ValueError("not the consumer protection advisory")
        p=unique([normalized(x.get_text(" ",strip=True)) for x in main.select("p")
                if normalized(x.get_text(" ",strip=True)).startswith("6.禮券上不得有使用期限")])
        if p!="6.禮券上不得有使用期限、不合理之使用限制的記載。":
            raise ValueError("ambiguous consumer protection advisory")
        return {"advisory-expiry":{"locator":".words .words_content .data_left p; item 6",
                                   "excerpt":p,"scope":"travel fair advisory corroborates usage-date wording only"}}
    if key!=RULE or not raw.startswith(b"%PDF-"):
        raise ValueError("wrong voucher notice format")
    pdf=PdfReader(BytesIO(raw))
    if pdf.is_encrypted or not 3<=len(pdf.pages)<=10:raise ValueError("unexpected voucher document")
    p1=normalized(pdf.pages[0].extract_text());p3=normalized(pdf.pages[2].extract_text())
    if not p1.startswith(TITLE):raise ValueError("not the joint voucher notice")
    dates=unique(list(re.finditer(WHEN,p1)))
    start,effective=(roc(*dates.groups()[:3]),roc(*dates.groups()[3:]))
    if not start<effective:raise ValueError("unexpected voucher date precedences")
    min_term=unique(list(re.finditer(MINIMUM,p1)))
    years=cnint(min_term[1])
    if not 1<=years<=10:raise ValueError("unexpected guarantee duration")
    return {
        "commencement":{"page":1,"excerpt":dates[0],"publication":start,"effective":effective,"early_opt_in_allowed":True},
        "exclusions":{"page":1,"excerpt":unique(re.findall(EXCLUDE,p1))},
        "guarantee-minimum":{"page":1,"excerpt":min_term[0],"minimum_year_duration":years,"measured_from":"sale"},
        "post-guarantee-issuer":{"page":1,"excerpt":unique(re.findall(CONTINUED,p1)),"issuer_still_obligated":True},
        "no-voucher-use-expiry":{"page":3,"excerpt":unique(re.findall(NO_EXPIRY,p3)),"use_expiry_clause_forbidden":True}
    }


def store(c,key,raw,sha):
    if digest(raw)!=sha:raise ValueError("digest mismatch")
    try: fragments=parse(key,raw)
    except PyPdfError as e:raise ValueError("unverified notice PDF") from e
    doc,new=document(c,key,VERSION,[VERSION,key,sha,fragments],sha,{"source_url":URLS[key]})
    if new:
        for loc,clause in fragments.items():section(c,doc,loc,canonical(clause))
    return {"status":"OBSERVED","raw_sha256":sha,"document_id":doc,"fragments":len(fragments)}


def verify(c,root,key,sha,cutoff):
    with gzip.open(Path(root)/(sha+".gz"),"rb") as arc:raw=arc.read(LIMIT+1)
    if digest(raw)!=sha:raise ValueError("archive hash mismatch")
    values=parse(key,raw)
    obs=c.execute("""SELECT d.fetched_at,d.id,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
                     WHERE s.id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",
                     (key,URLS[key],VERSION,sha)).fetchall()
    if not obs:raise ValueError("unverified archive in SQLite")
    eligible=[(ts,doc,v,m) for t,doc,v,m in obs if (ts:=_instant(t))<=cutoff]
    if not eligible:raise LookupError("not yet known")
    t,d,v,m=min(eligible)
    if key==RULE and t.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat()<values["commencement"]["publication"]:
        raise ValueError("archive observation predates publication")
    if v!=digest([VERSION,key,sha,values]) or m!=canonical({"source_url":URLS[key]}):
        raise ValueError("wrong source packet")
    expected=sorted((digest([d,loc]),loc,canonical(info)) for loc,info in values.items())
    stored=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(d,)).fetchall()
    if stored!=expected:raise ValueError("SQLite fragment mismatch")
    return {"observed_at":t.isoformat(),"document_id":d,"source_url":URLS[key],"raw_sha256":sha,
            "fragments":{k:{**info,"section_id":digest([d,k])} for k,info in values.items()}}


def bundle(c,root,shas,known_at):
    cutoff=_instant(known_at)
    if len(shas)!=2 or any(not isinstance(x,str) or not re.fullmatch(r"[0-9a-f]{64}",x) for x in shas):
        raise ValueError("two exact lowercase SHA-256 values required")
    try:packets={k:verify(c,root,k,h,cutoff) for k,h in zip(URLS,shas,strict=True)}
    except LookupError:return {"status":"NOT_KNOWN_AT_CUTOFF"}
    except (OSError,EOFError,ValueError,PyPdfError,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    return {"status":STATUS,"packets":packets,"known_at":cutoff.isoformat()}


def model(f):
    day,scope,years=z3.Ints("document_application_date scope_code performance_guarantee_whole_years_min")
    opted,has_expiry,still_responsible,after_guarantee=z3.Bools("explicit_early_adoption voucher_use_expiry_clause issuer_obligation_after_guarantee after_guarantee")
    starts=date.fromisoformat(f["commencement"]["publication"]).toordinal()
    mandatory=date.fromisoformat(f["commencement"]["effective"]).toordinal()
    minimum=f["guarantee-minimum"]["minimum_year_duration"]
    active=z3.And(scope==0,day>=starts,z3.Or(day>=mandatory,opted))
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(scope>=0,scope<=2,years>=0,z3.Implies(active,z3.And(years>=minimum,z3.Not(has_expiry),
                      z3.Implies(after_guarantee,still_responsible))))
    tests=[
        ("no_application_before_publication","UNSAT",z3.And(day<starts,active),["commencement"]),
        ("early_adoption_yes","SAT",z3.And(day==starts,opted,scope==0,active),["commencement"]),
        ("no_early_mandatory_default","UNSAT",z3.And(day==mandatory-1,z3.Not(opted),active),["commencement"]),
        ("ordinary_start_without_optional_adoption","SAT",z3.And(day==mandatory,z3.Not(opted),scope==0,active),["commencement"]),
        ("excluded_categories_not_modeled","UNSAT",z3.And(scope!=0,active),["commencement","exclusions"]),
        ("in_scope_guarantee_below_minimum","UNSAT",z3.And(active,years<minimum),["commencement","guarantee-minimum"]),
        ("declared_guarantee_does_not_create_use_expiry","UNSAT",z3.And(active,years==minimum,has_expiry),["commencement","guarantee-minimum","no-voucher-use-expiry","advisory-expiry"]),
        ("after_guarantee_issuer_obligation_not_zero","UNSAT",z3.And(active,after_guarantee,z3.Not(still_responsible)),["commencement","post-guarantee-issuer"]),
    ]
    return solver,tests


def lookup(c,root,shas,when,scope,adopted,known_at):
    current=date.fromisoformat(when)
    if current.isoformat()!=when or scope not in KINDS or adopted not in ADOPTION:
        raise ValueError("use an ISO date and explicit test scope/adoption")
    p=bundle(c,root,shas,known_at)
    if p["status"]!=STATUS:return p
    f=p["packets"][RULE]["fragments"];t=f["commencement"]
    if when<t["publication"]:return {"status":"BEFORE_ARCHIVED_PUBLICATION"}
    if scope=="unknown":return {"status":"VOUCHER_SCOPE_UNKNOWN"}
    if scope!="assumed-in-scope":return {"status":"EXCLUDED_CATEGORY_NOT_MODELED"}
    if when<t["effective"] and adopted!="yes":
        return {"status":"EARLY_ADOPTION_UNKNOWN" if adopted=="unknown" else "NO_ADOPTION_ASSUMED_BEFORE_MANDATORY_DATE"}
    s,checks=model(f)
    if any(str(s.check(stmt)).upper()!=want for _,want,stmt,_ in checks):
        return {"status":"PROOF_UNVERIFIED"}
    return {**p,"examined_on":when,"phase":"ordinary" if when>=t["effective"] else "assumed-voluntary",
            "minimum_guarantee_years_from_sale":f["guarantee-minimum"]["minimum_year_duration"],
            "voucher_use_expiry_clause_forbidden":True,"issuer_obligation_continues_after_guarantee":True,
            "checks":{name:want for name,want,_,_ in checks},"scope":SCOPE}


def audit(c,run,report,root,record):
    if any(report.get(k,{}).get("status")!="OBSERVED" for k in URLS):return {"status":"SOURCE_UNAVAILABLE"}
    p=bundle(c,root,[report[k]["raw_sha256"] for k in URLS],datetime.now(timezone.utc).isoformat())
    if p["status"]!=STATUS:return p
    packets=p["packets"];s,checks=model(packets[RULE]["fragments"]);results=[]
    for name,want,stmt,locs in checks:
        refs=[]
        for loc in locs:
            pack=packets[CPC if loc=="advisory-expiry" else RULE]
            fragment=pack["fragments"][loc]
            value={k:v for k,v in fragment.items() if k!="section_id"}
            refs.append(evidence(c,pack["document_id"],loc,canonical(value),fragment["section_id"]))
        s.push();s.add(stmt);results.append(record(c,run,"voucher_archive",name,s,want,refs,SCOPE));s.pop()
    return {"status":"DIAGNOSTIC_Z3" if all(x["matched"] for x in results) else "PROOF_UNVERIFIED","checks":results}
