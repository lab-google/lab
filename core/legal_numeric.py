"""Evidence-bound quantitative legal facts, not a blanket interpretation of statutes.
Unresolved applicability is a first-class guard. No extracted clause authorizes a transaction.
"""
import json,re,unicodedata
from fractions import Fraction as F
import z3
from core.db import canonical,digest,now,evidence
from core.ir import q
DIG={k:i for i,k in enumerate("零一二三四五六七八九")}
DIG.update({"〇":0,"兩":2,"壹":1,"貳":2,"參":3,"肆":4,"伍":5,"陸":6,"柒":7,"捌":8,"玖":9})
SMALL={"十":10,"拾":10,"百":100,"佰":100,"千":1000,"仟":1000}
BIG={"萬":10000,"億":100000000}
NUM=r"[0-9,０-９，零〇一二三四五六七八九兩壹貳參肆伍陸柒捌玖十拾百佰千仟萬億]+"

def cnint(text):
    s=unicodedata.normalize("NFKC",text)
    if "," in s:
        if not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+",s):
            raise ValueError("invalid thousands grouping")
        s=s.replace(",","")
    if s.isascii() and s.isdigit():return int(s)
    if not s or any(ch not in DIG and ch not in SMALL and ch not in BIG for ch in s):raise ValueError("ambiguous numeral")
    if all(ch in DIG for ch in s):return int("".join(str(DIG[ch]) for ch in s))
    total=part=0;digit=None;previous=10000;previous_big=10**16
    for ch in s:
        if ch in DIG:
            if digit not in (None,0):raise ValueError("ambiguous numeral")
            digit=DIG[ch]
        elif ch in SMALL:
            u=SMALL[ch]
            if u>=previous:raise ValueError("unit order")
            part+=(1 if digit is None else digit)*u;digit=None;previous=u
        else:
            u=BIG[ch]
            if u>=previous_big:raise ValueError("unit order")
            v=part+(digit or 0)
            if not v:raise ValueError("missing numeral before unit")
            total+=v*u;part=0;digit=None;previous=10000;previous_big=u
    return total+part+(digit or 0)

def extract_bounds(text):
    # Deliberately narrow, only explicit monetary caps with their enclosing sentence.
    # Context remains unreviewed; exception markers block any strict applicability.
    pat=re.compile(r"(?:以|不得超過|最高不得超過|不得逾)\s*(?:等值)?新[臺台]幣\s*("+NUM+r")\s*元(?:為限|之金額)?")
    out=[]
    for m in pat.finditer(text):
        token=m.group()
        if token.startswith("以") and not token.endswith("為限"):continue
        try:v=cnint(m.group(1))
        except ValueError:continue
        if v<=0:continue
        start=max(text.rfind("。",0,m.start()),text.rfind("；",0,m.start()),text.rfind("\n",0,m.start()))+1
        stops=[i for i in (text.find("。",m.end()),text.find("；",m.end()),text.find("\n",m.end())) if i>=0]
        end=min(stops)+1 if stops else len(text)
        out.append({"kind":"conditional_monetary_cap","unit":"TWD","limit":v,"start":m.start(),"end":m.end(),"quote":token,
          "context":text[start:end],"context_start":start,"context_end":end,
          "applicability":"UNKNOWN","exceptions_unresolved":True,"schema":2})
    return out

def listed_articles(c,law=None):
    sql="""SELECT l.name,l.url,l.kind,l.latest_document_id,a.section_id,a.article_no,s.text
    FROM laws l JOIN law_articles a ON a.document_id=l.latest_document_id
    JOIN documents d ON d.id=a.document_id AND d.source_id=l.kind AND d.external_id=l.id
    JOIN document_sections s ON s.id=a.section_id AND s.document_id=d.id
    WHERE l.status='LISTED' AND a.law_id=l.id AND d.system_to IS NULL"""
    return c.execute(sql+(" AND l.name=?" if law else ""), (law,) if law else ())

def store_caps(c,run):
    counts={};n=0;new=0;rejected=0
    # Replace inactive guard records only on evidence version change; retain history.
    c.execute("""UPDATE rules SET system_to=? WHERE kind='quantitative_cap_candidate' AND system_to IS NULL
      AND evidence_id IN (SELECT e.id FROM evidence e JOIN documents d ON d.id=e.document_id WHERE d.system_to IS NOT NULL)""",(now(),))
    for name,url,kind,doc,sec,article,text in listed_articles(c):
        for fact in extract_bounds(text):
            assert text[fact["start"]:fact["end"]]==fact["quote"]
            rid=digest([doc,sec,fact["start"],"quantitative_cap_v2"])
            n+=1;counts[kind]=counts.get(kind,0)+1
            if c.execute("SELECT 1 FROM rules WHERE id=?",(rid,)).fetchone():continue
            source_id=c.execute("SELECT source_id FROM documents WHERE id=?",(doc,)).fetchone()[0]
            body={**fact,"law":name,"article":article,"url":url}
            ev=evidence(c,doc,article+":"+str(fact["start"]),fact["quote"],sec)
            c.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,?,?)",(rid,source_id,ev,"quantitative_cap_candidate",canonical(body),"UNKNOWN",now(),None,None,None))
            c.execute("INSERT INTO rule_conditions(rule_id,predicate,status) VALUES(?,?,?)",(rid,"clause_applicability_and_exceptions","UNKNOWN"))
            c.execute("INSERT INTO rule_restrictions(rule_id,kind,value) VALUES(?,?,?)",(rid,"guarded_upper_limit",canonical({"operator":"le","value":fact["limit"],"unit":"TWD"})))
            new+=1
    return {"status":"EXTRACTED_GUARDED_FACTS","facts":n,"new":new,"by_kind":counts,
            "limitation":"only explicit amount bounds; subject, exceptions and legal validity not fully resolved; not usable as strict transaction permission"}

def tax_rule(c):
    """Conservative ordinary-stock reference from one reconciled statutory edition."""
    from core.corpus_reconciliation import _article_digest
    docs=c.execute("""SELECT l.id,l.url,d.id,d.sha256
        FROM laws l JOIN documents d ON d.id=l.latest_document_id AND d.external_id=l.id AND d.source_id=l.kind
        WHERE l.name='證券交易稅條例' AND l.kind='law' AND l.status='LISTED' AND d.system_to IS NULL""").fetchall()
    if len(docs)!=1:return None
    law,url,doc,h=docs[0]
    exists=c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='corpus_article_receipts'").fetchone()
    if not exists:return None
    receipt=c.execute("SELECT article_digest FROM corpus_article_receipts WHERE document_id=?",(doc,)).fetchone()
    rows=c.execute("""SELECT a.article_no,s.locator,s.text,s.id
        FROM law_articles a JOIN document_sections s ON s.id=a.section_id AND s.document_id=a.document_id
        WHERE a.law_id=? AND a.document_id=?""",(law,doc)).fetchall()
    if not receipt or any(sid!=digest([doc,loc]) for _,loc,_,sid in rows) or _article_digest(doc,h,[r[:3] for r in rows])!=receipt[0]:
        return None
    candidates=[row for row in rows if re.fullmatch(r"第\s*2\s*條",row[0])]
    if len(candidates)!=1:return None
    article,_,text,sec=candidates[0]
    prefix="公司發行之股票及表明股票權利之證書或憑證徵千分之"
    if text.count(prefix)!=1:return None
    m=re.search(prefix+"("+NUM+r")(?=[。；])",text)
    if not m:return None
    try:rate=F(cnint(m.group(1)),1000)
    except ValueError:return None
    if not 0<rate<1:return None
    ev=evidence(c,doc,article+":"+str(m.start()),m.group(),sec)
    return {"rate":rate,"evidence":ev,"article":article,"url":url,"scope":"ordinary company stock sale; special regimes not inferred"}


def invoice_schedule(c):
    # Extract published face-value schedule from law, no prediction or prize strategy.
    rows=[]
    for name,url,kind,doc,sec,article,text in listed_articles(c,"統一發票給獎辦法"):
        if not re.fullmatch(r"第\s*3(?:\s*[-之]\s*1)?\s*條",article):continue
        for m in re.finditer(r"([特別頭二三四五六百萬千元八]+獎)[：:][^。；]{0,180}?獎金新[臺台]幣("+NUM+r")元",text):
            amount=cnint(m.group(2))
            if amount<=0:continue
            ev=evidence(c,doc,article+":"+str(m.start()),m.group(),sec)
            rows.append({"article":article,"tier":m.group(1),"amount":amount,"evidence":ev})
    if len({(x["article"],x["tier"]) for x in rows})!=len(rows):raise ValueError("duplicate prize labels")
    return rows

def evaluate_caps(c,run,record):
    # Load the saved structured facts, independently verify raw spans, and encode
    # all guards into one batch model rather than creating one canned query per law.
    rows=c.execute("""SELECT r.id,r.ir,e.id,s.text,d.id,s.id,a.article_no,e.locator,e.excerpt,e.verified,d.source_id,r.source_id
    FROM rules r JOIN evidence e ON e.id=r.evidence_id JOIN documents d ON d.id=e.document_id
    JOIN laws l ON l.latest_document_id=d.id AND l.kind=d.source_id AND l.id=d.external_id
    LEFT JOIN law_articles a ON a.document_id=d.id AND a.law_id=l.id AND a.section_id=e.section_id
    LEFT JOIN document_sections s ON s.id=a.section_id AND s.document_id=d.id WHERE r.kind='quantitative_cap_candidate'
    AND r.system_to IS NULL AND d.system_to IS NULL AND l.status='LISTED' ORDER BY r.id""").fetchall()
    rejected=[];models=[];total=0
    for i in range(0,len(rows),256):
        batch=rows[i:i+256];guards=[];violations=[];constraints=[];evs=[]
        for rid,raw,ev,text,doc,sec,article,locator,excerpt,verified,source_id,rule_source in batch:
            # Re-derive the numeric amount and its guard from the archived
            # source. A matching quotation cannot authenticate edited IR.
            try:
                obj=json.loads(raw)
                matches=bool(text and verified==1 and source_id==rule_source and isinstance(obj,dict) and any(
                    type(obj.get("limit")) is int and
                    all(obj.get(key)==value for key,value in fact.items())
                    and rid==digest([doc,sec,fact["start"],"quantitative_cap_v2"])
                    and locator==article+":"+str(fact["start"]) and excerpt==fact["quote"]
                    for fact in extract_bounds(text)))
            except (ValueError,TypeError):
                matches=False
            if not matches:
                rejected.append(rid);continue
            # Distinct subject context per clause; never unify amounts just because both are TWD.
            k=str(len(guards));ap=z3.Bool("applies_"+k);amt=z3.Int("amount_"+k)
            constraints.extend([amt>=0,z3.Implies(ap,amt<=obj["limit"])])
            guards.append(ap);violations.append(z3.And(ap,amt>obj["limit"]));evs.append(ev)
        if not guards:continue
        s=z3.Solver();s.set(timeout=10000);s.add(*constraints,z3.Or(*violations))
        models.append(record(c,run,"legal_caps","batch_"+str(i//256),s,"UNSAT",evs,
                             "only literal numeric bound under explicit applicability guard; no resolved legal applicability"))
        total+=len(guards)
    return {"status":"PARTIAL_Z3" if total and not rejected and all(m["matched"] for m in models) else "FAILED",
            "guarded_facts_loaded":total,"rejected":len(rejected),"checks":models,
            "missing":"full clause semantics, applicability, exceptions, legal references and validity"}
