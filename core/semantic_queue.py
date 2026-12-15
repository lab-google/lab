"""Incremental legal/contract extraction and evidence-bound Z3 compilation."""
import json,re
from fractions import Fraction as F
import z3
from core.db import canonical,digest,now,evidence,task
from core.ir import q
from core.legal_numeric import cnint,NUM

DDL="""
CREATE TABLE IF NOT EXISTS semantic_queue(section_id TEXT PRIMARY KEY REFERENCES document_sections(id),status TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,priority INTEGER NOT NULL,updated_at TEXT NOT NULL,reason TEXT);
CREATE TABLE IF NOT EXISTS semantic_candidates(id TEXT PRIMARY KEY,section_id TEXT NOT NULL REFERENCES document_sections(id),evidence_id TEXT NOT NULL REFERENCES evidence(id),extractor TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS semantic_queue_pending ON semantic_queue(status,priority DESC,section_id);
CREATE INDEX IF NOT EXISTS semantic_candidates_section ON semantic_candidates(section_id);
CREATE TABLE IF NOT EXISTS literal_scan_state(section_id TEXT PRIMARY KEY REFERENCES document_sections(id),version INTEGER NOT NULL,scanned_at TEXT NOT NULL);
"""
FACT=re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MARKERS=re.compile(r"不得|應|得|但書|除.{0,60}外|為限|以上|以下|期限|資格|回饋|補助|給付|繳納|兌換|換購|換發|轉換|折抵")
NUMERIC=re.compile(r"(不得超過|不得逾|至少|不得低於)\s*(?:新[臺台]幣\s*)?("+NUM+r")\s*(元|日|月|年|次|人)")

def enqueue(c):
    count=0
    sql="""SELECT s.id,s.text FROM document_sections s JOIN documents d ON d.id=s.document_id
    JOIN sources x ON x.id=d.source_id WHERE d.system_to IS NULL AND
    (EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED')
     OR ((s.locator IN ('body','normalized_text') OR s.locator LIKE 'page:%') AND (x.domain IN ('bank','finance','points','payment') OR x.id IN ('credit_notice','bank_richart','payment_law','points_terms','credit_law') OR x.id LIKE 'public:%')))"""
    for sid,text in c.execute(sql):
        if not MARKERS.search(text):continue
        priority=10+min(20,len(MARKERS.findall(text)))+20*bool(re.search(r"新[臺台]幣|回饋|補助|利率|費率|兌換|換購|折抵",text))
        count+=c.execute("INSERT OR IGNORE INTO semantic_queue VALUES(?,'PENDING',0,?,?,NULL)",(sid,priority,now())).rowcount
    return count

def validate(candidate,text):
    keys={"quote","subject","effect","variable","comparison","value","unit","conditions","exceptions"}
    if not isinstance(candidate,dict) or set(candidate)!=keys:raise ValueError("schema")
    quote=candidate["quote"]
    if not isinstance(quote,str) or not 4<=len(quote)<=1200 or text.count(quote)!=1:raise ValueError("unique exact source span required")
    if not isinstance(candidate["subject"],str) or not candidate["subject"].strip() or len(candidate["subject"])>160 or candidate["subject"] not in quote:raise ValueError("subject")
    if candidate["effect"] not in ("require","deny","bound"):raise ValueError("effect")
    if not isinstance(candidate["variable"],str) or not FACT.fullmatch(candidate["variable"]):raise ValueError("variable")
    for k in ("conditions","exceptions"):
        items=candidate[k]
        if not isinstance(items,list) or len(items)>12 or any(not isinstance(x,str) or not x or x not in text or len(x)>500 for x in items):raise ValueError("condition/exception span")
    if candidate["effect"]=="bound":
        if candidate["comparison"] not in ("le","ge","lt","gt","eq") or candidate["unit"] not in ("TWD","day","month","year","count","person","ratio"):raise ValueError("bound type")
        raw=candidate["value"]
        if not isinstance(raw,str) or not re.fullmatch(r"\d{1,18}(?:/\d{1,12}|\.\d{1,10})?",raw):raise ValueError("number")
        value=F(raw)
        if value<0 or value>10**18:raise ValueError("range")
        nums=[]
        for token in re.findall(NUM,quote):
            try:nums.append(F(cnint(token)))
            except ValueError:pass
        for token in re.findall(r"\d+(?:\.\d+)?",quote):
            try:nums.append(F(token))
            except ValueError:pass
        if candidate["unit"]=="ratio":nums += [x/100 for x in nums]+[x/1000 for x in nums]
        if value not in nums:raise ValueError("numeric value not grounded")
    elif any(candidate[k] is not None for k in ("comparison","value","unit")):raise ValueError("boolean shape")
    return {**candidate,"offset":text.index(quote),"status":"UNKNOWN","reviewed":False}

def deterministic(text):
    for m in NUMERIC.finditer(text):
        try:n=cnint(m.group(2))
        except ValueError:continue
        left=max(text.rfind("。",0,m.start()),text.rfind("；",0,m.start()),text.rfind("\n",0,m.start()))+1
        stops=[p for p in (text.find("。",m.end()),text.find("；",m.end()),text.find("\n",m.end())) if p>=0]
        right=min(stops)+1 if stops else len(text)
        quote=text[left:right].strip();subject=text[left:m.start()].strip()
        if not subject or len(subject)>160 or len(quote)>1200:continue
        yield {"quote":quote,"subject":subject,"effect":"bound","variable":"quantity","comparison":"le" if m.group(1) in ("不得超過","不得逾") else "ge","value":str(n),"unit":{"元":"TWD","日":"day","月":"month","年":"year","次":"count","人":"person"}[m.group(3)],"conditions":[],"exceptions":[]}

def compile_candidate(obj,namespace):
    applies=z3.Bool(namespace+"_applies");exception=z3.Bool(namespace+"_exception")
    active=z3.And(applies,z3.Not(exception))
    if obj["effect"]=="bound":
        x=z3.Real(namespace+"_"+obj["variable"]);v=q(F(obj["value"]))
        pred={"le":x<=v,"ge":x>=v,"lt":x<v,"gt":x>v,"eq":x==v}[obj["comparison"]]
    else:
        x=z3.Bool(namespace+"_"+obj["variable"]);pred=x if obj["effect"]=="require" else z3.Not(x)
    return z3.Implies(active,pred),active,pred

def store(c,sec,doc,locator,text,candidate,extractor):
    obj=validate(candidate,text);rid=digest([sec,extractor,obj])
    previous=c.execute("SELECT id FROM semantic_candidates WHERE section_id=? AND payload=?",(sec,canonical(obj))).fetchone()
    if previous:return previous[0]
    ev=evidence(c,doc,locator+":"+str(obj["offset"]),obj["quote"],sec)
    c.execute("INSERT OR IGNORE INTO semantic_candidates VALUES(?,?,?,?,?,'UNKNOWN',?)",(rid,sec,ev,extractor,canonical(obj),now()))
    return rid

def deterministic_pass(c,limit=20000):
    rows=c.execute("""SELECT q.section_id,s.document_id,s.locator,s.text FROM semantic_queue q
    JOIN document_sections s ON s.id=q.section_id JOIN documents d ON d.id=s.document_id
    WHERE q.status='PENDING' AND d.system_to IS NULL AND EXISTS(SELECT 1 FROM sources x WHERE x.id=d.source_id AND x.status='FETCHED') AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED')) ORDER BY q.priority DESC,q.section_id LIMIT ?""",(limit,)).fetchall()
    made=0
    for sec,doc,loc,text in rows:
        from core.literal_rules import enumerate_candidates
        for obj in enumerate_candidates(text):
            try:store(c,sec,doc,loc,text,obj,"explicit_literal_v2");made+=1
            except (ValueError,ZeroDivisionError):continue
        c.execute("UPDATE semantic_queue SET status='MODEL_PENDING',updated_at=? WHERE section_id=?",(now(),sec))
    return {"processed":len(rows),"proposals":made}

def refresh_literal_scan(c,limit=20000):
    """Versioned backfill independent of the model queue. Never reset model attempts."""
    from core.literal_rules import enumerate_candidates
    from core.action_proposals import add,enumerate_exchanges
    rows=c.execute("""SELECT q.section_id,s.document_id,s.locator,s.text FROM semantic_queue q
       JOIN document_sections s ON s.id=q.section_id JOIN documents d ON d.id=s.document_id
       JOIN sources x ON x.id=d.source_id LEFT JOIN literal_scan_state v ON v.section_id=q.section_id
       WHERE COALESCE(v.version,0)<2 AND d.system_to IS NULL AND x.status='FETCHED'
       AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'))
       ORDER BY q.priority DESC,q.section_id LIMIT ?""",(limit,)).fetchall()
    candidates=exchanges=0
    before=c.execute("SELECT count(*) FROM semantic_candidates").fetchone()[0]
    before_actions=c.execute("SELECT count(*) FROM action_proposals").fetchone()[0]
    for sec,doc,loc,text in rows:
        for obj in enumerate_candidates(text):
            store(c,sec,doc,loc,text,obj,"explicit_literal_v2");candidates+=1
        for obj in enumerate_exchanges(text):
            add(c,sec,doc,loc,text,obj,"explicit_exchange_v2");exchanges+=1
        c.execute("INSERT OR REPLACE INTO literal_scan_state VALUES(?,2,?)",(sec,now()))
    return {"scanned_sections":len(rows),"candidate_observations":candidates,"exchange_observations":exchanges,
            "new_rule_candidates":c.execute("SELECT count(*) FROM semantic_candidates").fetchone()[0]-before,
            "new_exchange_candidates":c.execute("SELECT count(*) FROM action_proposals").fetchone()[0]-before_actions,
            "version":2,"scope":"literal candidate backfill; full semantic and applicability review not established"}

def local_model_pass(c,limit=0):
    if limit<=0:return {"status":"DISABLED_FOR_RUN","processed":0}
    from core.local_semantic_model import Extractor
    try:model=Extractor()
    except Exception as e:return {"status":"FAILED","error":type(e).__name__,"processed":0}
    rows=c.execute("""SELECT q.section_id,s.document_id,s.locator,s.text FROM semantic_queue q
      JOIN document_sections s ON s.id=q.section_id JOIN documents d ON d.id=s.document_id
      WHERE q.status IN ('MODEL_PENDING','MODEL_RETRY') AND q.attempts<3 AND d.system_to IS NULL AND EXISTS(SELECT 1 FROM sources x WHERE x.id=d.source_id AND x.status='FETCHED') AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'))
      ORDER BY q.priority DESC,q.section_id LIMIT ?""",(limit,)).fetchall()
    processed=accepted=failed=abstained=0
    for sec,doc,loc,text in rows:
        c.execute("SAVEPOINT semantic_section")
        try:
            # Segment at sentence boundaries rather than silently truncating.
            chunks=[];buf=""
            for part in re.split(r"(?<=[。；\n])",text):
                if len(part)>2500:raise ValueError("oversized sentence")
                if len(buf)+len(part)>2500:
                    chunks.append(buf);buf=""
                buf+=part
            if buf:chunks.append(buf)
            if len(chunks)>4:raise ValueError("section needs longer processing budget")
            candidates=[]
            for chunk in chunks:
                result=model.extract(chunk)
                if not isinstance(result,list) or len(result)>12:raise ValueError("output shape")
                candidates.extend(result)
            from core.action_proposals import add
            valid=actions=0
            for obj in candidates:
                try:store(c,sec,doc,loc,text,obj,model.identity);valid+=1
                except (ValueError,KeyError,TypeError,ZeroDivisionError):continue
            for chunk in chunks:
                if not re.search(r"兌換|換購|換發|轉換|折抵",chunk):continue
                proposals=model.extract_actions(chunk)
                if not isinstance(proposals,list) or len(proposals)>12:raise ValueError("action proposal shape")
                for obj in proposals:
                    try:add(c,sec,doc,loc,text,obj,model.identity);actions+=1
                    except (ValueError,ZeroDivisionError):continue
            accepted+=valid;processed+=1
            status="MODEL_PROPOSED" if valid or actions else "MODEL_ABSTAINED"
            abstained+=status=="MODEL_ABSTAINED"
            c.execute("UPDATE semantic_queue SET status=?,attempts=attempts+1,updated_at=?,reason=? WHERE section_id=?",(status,now(),"no accepted literal candidate" if status=="MODEL_ABSTAINED" else None,sec))
            c.execute("RELEASE semantic_section")
        except Exception as e:
            c.execute("ROLLBACK TO semantic_section");c.execute("RELEASE semantic_section")
            failed+=1
            c.execute("UPDATE semantic_queue SET status=CASE WHEN attempts>=2 THEN 'MODEL_FAILED' ELSE 'MODEL_RETRY' END,attempts=attempts+1,updated_at=?,reason=? WHERE section_id=?",(now(),type(e).__name__,sec))
        c.commit()
    return {"status":"PARTIAL" if processed else "FAILED","processed":processed,"proposals":accepted,"failed":failed,"abstained":abstained,"extractor":model.identity}

def run(c,run_id,record,model_limit=0):
    from core.action_proposals import DDL as ACTION_PROPOSAL_DDL
    c.executescript(DDL);c.executescript(ACTION_PROPOSAL_DDL);queued=enqueue(c);d=deterministic_pass(c);backfill=refresh_literal_scan(c);m=local_model_pass(c,model_limit)
    rows=c.execute("""SELECT p.id,p.payload,p.evidence_id,s.text FROM semantic_candidates p
       JOIN document_sections s ON s.id=p.section_id JOIN documents d ON d.id=s.document_id
       WHERE d.system_to IS NULL AND EXISTS(SELECT 1 FROM sources x WHERE x.id=d.source_id AND x.status='FETCHED') AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED')) ORDER BY p.id""").fetchall()
    checks=[];rejected=0
    for offset in range(0,len(rows),128):
        assertions=[];violations=[];evs=[]
        for rid,raw,ev,text in rows[offset:offset+128]:
            try:
                obj=json.loads(raw);original={k:v for k,v in obj.items() if k not in ("offset","status","reviewed")}
                validate(original,text)
                a,g,p=compile_candidate(obj,"p_"+str(len(assertions)))
                assertions.append(a);violations.append(z3.And(g,z3.Not(p)));evs.append(ev)
            except (ValueError,KeyError,ZeroDivisionError):rejected+=1
        if not assertions:continue
        s=z3.Solver();s.set(timeout=10000);s.add(*assertions,z3.Or(*violations))
        checks.append(record(c,run_id,"semantic_proposals",str(offset//128),s,"UNSAT",evs,"guarded candidate compilation only; no applicability or legal accuracy certified"))
    status_counts=dict(c.execute("SELECT status,count(*) FROM semantic_queue GROUP BY status"))
    result={"status":"PARTIAL_Z3" if checks and not rejected and all(x["matched"] for x in checks) else "FAILED","new_queue":queued,
            "deterministic":d,"literal_backfill":backfill,"local_model":m,"queue":status_counts,"candidate_count":len(rows),"rejected":rejected,"checks":checks,
            "missing":"reviewed semantic applicability, full exceptions and complete real action mapping"}
    task(c,run_id,"semantic_extraction","INCOMPLETE",result)
    return result
