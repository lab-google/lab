"""Propose explicit resource conversions from source language.
No implicit cross-issuer transfer, no guessed cash value, no grant or debt omission.
"""
import json,re,unicodedata
from fractions import Fraction as F
from core.db import canonical,digest,now,evidence
from core.legal_numeric import cnint,NUM
from core.domain_actions import save
DDL="""
CREATE TABLE IF NOT EXISTS action_proposals(id TEXT PRIMARY KEY,section_id TEXT NOT NULL REFERENCES document_sections(id),evidence_id TEXT NOT NULL REFERENCES evidence(id),payload TEXT NOT NULL,extractor TEXT NOT NULL,created_at TEXT NOT NULL,status TEXT NOT NULL,action_id TEXT REFERENCES action_ir(id));
"""
UNITS={"元","點","哩","張","份","個","件","股","公斤","公克","次"}
EXCHANGE=re.compile(r"兌換|換購|換發|轉換|折抵")
UNSAFE_SCOPE=re.compile(r"抽獎|中獎|機率|借款|貸款|信用額度|預借現金|保證金|槓桿|返還義務|退貨")
def norm(s):return unicodedata.normalize("NFKC",s).strip()
def number_candidates(quote,unit):
    values=[]
    for m in re.finditer(r"("+NUM+r")\s*"+re.escape(unit),quote):
        try:values.append(F(cnint(m.group(1))))
        except ValueError:pass
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*"+re.escape(unit),quote):
        try:values.append(F(m.group(1)))
        except ValueError:pass
    return values

def validate(obj,text):
    if not isinstance(obj,dict) or set(obj)!={"quote","verb","input","output","conditions","exceptions"}:raise ValueError("action proposal schema")
    quote=obj["quote"]
    if not isinstance(quote,str) or len(quote)>1000 or len(quote)<8 or text.count(quote)!=1:raise ValueError("verbatim action span")
    if UNSAFE_SCOPE.search(quote):raise ValueError("obligation or stochastic scope requires specialized model")
    verb=obj["verb"]
    if not isinstance(verb,str) or verb not in quote or not EXCHANGE.fullmatch(verb):raise ValueError("explicit conversion required")
    if not all(isinstance(obj[k],list) and len(obj[k])<=12 and all(isinstance(x,str) and x and x in text and len(x)<=500 for x in obj[k]) for k in ("conditions","exceptions")):raise ValueError("condition evidence")
    for side in ("input","output"):
        item=obj[side]
        if not isinstance(item,dict) or set(item)!={"label","amount","unit"}:raise ValueError("resource shape")
        label,amount,unit=item["label"],item["amount"],item["unit"]
        if not isinstance(label,str) or not 1<=len(label)<=80 or label not in quote or unit not in UNITS:raise ValueError("resource literal")
        if not isinstance(amount,str) or not re.fullmatch(r"\d{1,12}(?:\.\d{1,6})?",amount):raise ValueError("quantity shape")
        value=F(amount)
        if not 0<value<=10**12 or value not in number_candidates(quote,unit):raise ValueError("quantity not source-grounded")
    if norm(obj["input"]["label"])==norm(obj["output"]["label"]) and obj["input"]["unit"]==obj["output"]["unit"]:raise ValueError("same resource conversion")
    return {**obj,"offset":text.index(quote),"status":"UNKNOWN"}

def enumerate_exchanges(text):
    """Strict literal exchange grammar. Never infer a cash equivalence or redemption."""
    number=r"(?:[0-9]{1,12}(?:\.[0-9]{1,6})?|"+NUM+r")"
    unit=r"(元|點|哩|張|份|個|件|股|公斤|公克|次)"
    # Two explicitly labelled and quantified resources with an affirmative verb.
    # A long clause, multiple verbs or qualifiers is left for review, not guessed.
    pattern=re.compile(r"^([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z]{1,24}?)\s*("+number+r")\s*"+unit+r"\s*(?:可|得)?(兌換|換購|換發|轉換|折抵)\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z]{1,24}?)\s*("+number+r")\s*"+unit+r"[。；]?$")
    for part in re.finditer(r"[^。；\n]+[。；]?",text):
        quote=part.group().strip()
        if UNSAFE_SCOPE.search(quote) or re.search(r"不得|不可|禁止|未滿|以上|以下|至少|最高|僅限|除外|不得超過",quote):continue
        m=pattern.fullmatch(quote)
        if not m:continue
        left,n1,u1,verb,right,n2,u2=m.groups()
        def amount(x):
            if re.fullmatch(r"\d+(?:\.\d+)?",x):return x
            return str(cnint(x))
        try:
            obj={"quote":quote,"verb":verb,"input":{"label":left,"amount":amount(n1),"unit":u1},
                 "output":{"label":right,"amount":amount(n2),"unit":u2},"conditions":[],"exceptions":[]}
            validate(obj,text)
        except (ValueError,ZeroDivisionError):continue
        yield obj

def resource(source_id,item):
    # Currency remains issuer-scoped until a separately evidenced transfer is available.
    label=norm(item["label"]);unit=item["unit"]
    if label in ("新臺幣","新台幣","新臺幣現金","新台幣現金","現金") and unit=="元":
        return "issuer:"+source_id+":TWD"
    return "issuer:"+source_id+":resource:"+digest([label,unit])[:24]

def add(c,sec,doc,loc,text,obj,extractor):
    valid=validate(obj,text);pid=digest([sec,extractor,valid])
    previous=c.execute("SELECT id FROM action_proposals WHERE section_id=? AND payload=?",(sec,canonical(valid))).fetchone()
    if previous:return previous[0]
    ev=evidence(c,doc,loc+":"+str(valid["offset"]),valid["quote"],sec)
    c.execute("INSERT OR IGNORE INTO action_proposals VALUES(?,?,?,?,?,?,'UNKNOWN',NULL)",(pid,sec,ev,canonical(valid),extractor,now()))
    return pid

def compile_pending(c,limit=200):
    rows=c.execute("""SELECT p.id,p.payload,p.evidence_id,s.text,d.source_id,x.domain,x.status
    FROM action_proposals p JOIN document_sections s ON s.id=p.section_id JOIN documents d ON d.id=s.document_id
    JOIN sources x ON x.id=d.source_id WHERE p.action_id IS NULL AND p.status='UNKNOWN' AND d.system_to IS NULL AND EXISTS(SELECT 1 FROM sources x WHERE x.id=d.source_id AND x.status='FETCHED') AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'))
    ORDER BY p.id LIMIT ?""",(limit,)).fetchall()
    compiled=[];rejected=0;deferred=0
    for pid,raw,ev,text,sid,domain,source_status in rows:
        if source_status!="FETCHED":deferred+=1;continue
        c.execute("SAVEPOINT action_proposal")
        try:
            obj=json.loads(raw);original={k:v for k,v in obj.items() if k not in ("offset","status")}
            validate(original,text)
            a,b=resource(sid,obj["input"]),resource(sid,obj["output"])
            if a==b:raise ValueError("ambiguous same-resource conversion")
            payload={"domain":"semantic:"+domain,"inputs":{a:obj["input"]["amount"]},"outputs":{b:obj["output"]["amount"]},
                "minimum":"1","maximum":"1","lot":"1","limit":{"id":pid,"max_uses":1,"max_volume":"1"},
                "opens":0,"closes":0,"requires":["applicable_"+pid[:16],"costs_verified_"+pid[:16],"resource_identity_verified_"+pid[:16],"exceptions_resolved_"+pid[:16]],
                "reviewed":False,"costs_known":False,"exceptions_resolved":False,"validity_known":False}
            aid=save(c,ev,"semantic_conversion",payload)
            c.execute("UPDATE action_proposals SET action_id=?,status='COMPILED_CONDITIONAL' WHERE id=?",(aid,pid))
            c.execute("RELEASE action_proposal");compiled.append(aid)
        except (ValueError,KeyError,TypeError,ZeroDivisionError):
            c.execute("ROLLBACK TO action_proposal");c.execute("RELEASE action_proposal")
            c.execute("UPDATE action_proposals SET status='REJECTED' WHERE id=?",(pid,));rejected+=1
    # Existing conditional conversions can re-enter only while their source is current.
    active=[r[0] for r in c.execute("""SELECT p.action_id FROM action_proposals p JOIN evidence e ON e.id=p.evidence_id
    JOIN documents d ON d.id=e.document_id JOIN sources x ON x.id=d.source_id
    WHERE p.status='COMPILED_CONDITIONAL' AND d.system_to IS NULL AND x.status='FETCHED' AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED')) ORDER BY p.action_id""")]
    return {"compiled":len(compiled),"rejected":rejected,"deferred":deferred,"action_ids":active,
            "scope":"single literal exchange, issuer-scoped resources, actual cost/eligibility/settlement unknown"}
