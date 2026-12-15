"""Parallel semantic extraction: immutable tasks, untrusted worker output, one DB writer."""
import argparse,json,os,re
from pathlib import Path
from core.db import connect,digest,canonical,now,check,task
from core.action_store import init
from core.semantic_queue import DDL,enqueue,deterministic_pass,store,run as compile_semantics
from core.action_proposals import DDL as ACTION_DDL,add,compile_pending

IMPORT_DDL="""CREATE TABLE IF NOT EXISTS semantic_batch_imports(
 batch_id TEXT PRIMARY KEY,summary TEXT NOT NULL,imported_at TEXT NOT NULL)"""

def setup(c):
    init(c);c.executescript(DDL);c.executescript(ACTION_DDL);c.execute(IMPORT_DDL)

def write(path,obj):
    p=Path(path);p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix(p.suffix+".tmp")
    with tmp.open("w",encoding="utf-8") as f:
        f.write(canonical(obj));f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)

def read(path):return json.loads(Path(path).read_text(encoding="utf-8"))

def run_key():
    return os.environ.get("GITHUB_RUN_ID","local")+"-"+os.environ.get("GITHUB_RUN_ATTEMPT","1")

def prepare(db,directory,workers,count):
    if not 1<=workers<=15 or not 1<=count<=40:raise ValueError("batch bounds")
    c=connect(db);setup(c);enqueue(c);deterministic_pass(c,limit=100000);c.commit()
    rows=c.execute("""SELECT q.section_id,s.document_id,s.locator,s.text,d.sha256
     FROM semantic_queue q JOIN document_sections s ON s.id=q.section_id
     JOIN documents d ON d.id=s.document_id JOIN sources x ON x.id=d.source_id
     WHERE q.status IN ('MODEL_PENDING','MODEL_RETRY') AND q.attempts<3 AND d.system_to IS NULL AND x.status='FETCHED' AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'))
     ORDER BY CASE WHEN x.domain IN ('bank','finance','points','payment','commerce') THEN 0 ELSE 1 END,q.priority DESC,q.attempts,q.section_id LIMIT ?""",(workers*count,)).fetchall()
    chunks=[[] for _ in range(workers)]
    for i,(sec,doc,loc,text,h) in enumerate(rows):
        chunks[i%workers].append({"section_id":sec,"document_id":doc,"locator":loc,"text":text,"text_hash":digest(text),"document_hash":h})
    for slot,items in enumerate(chunks):
        payload={"run":run_key(),"slot":slot,"items":items}
        write(Path(directory)/("input-"+str(slot)+".json"),{"payload":payload,"sha256":digest(payload)})
    print("SEMANTIC_BATCH_PREPARED",len(rows),"workers",workers,flush=True)
    c.close()

def envelope(path):
    data=read(path)
    if set(data)!={"payload","sha256"} or digest(data["payload"])!=data["sha256"]:raise ValueError("batch hash")
    return data

def segment(text):
    chunks=[];buf=""
    for part in re.split(r"(?<=[。；\n])",text):
        if len(part)>2500:raise ValueError("oversized sentence")
        if len(buf)+len(part)>2500:
            chunks.append(buf);buf=""
        buf+=part
    if buf:chunks.append(buf)
    if len(chunks)>8:raise ValueError("section processing limit")
    return chunks

def worker(input_path,output_path):
    packet=envelope(input_path);p=packet["payload"]
    if p["run"]!=run_key():raise ValueError("wrong run")
    rows=[];model=None
    from core.semantic_queue import validate as validate_rule
    from core.action_proposals import validate as validate_action
    from collections import Counter
    reasons=Counter()
    if p["items"]:
        from core.local_semantic_model import Extractor
        model=Extractor()
    for item in p["items"]:
        row={"section_id":item["section_id"],"text_hash":item["text_hash"],"proposals":[],"actions":[]}
        try:
            if digest(item["text"])!=item["text_hash"]:raise ValueError("text hash")
            for chunk in segment(item["text"]):
                a=model.extract(chunk)
                if not isinstance(a,list) or len(a)>12:raise ValueError("proposal shape")
                row["proposals"].extend(a)
                if re.search(r"兌換|換購|換發|轉換|折抵",chunk):
                    b=model.extract_actions(chunk)
                    if not isinstance(b,list) or len(b)>12:raise ValueError("action shape")
                    row["actions"].extend(b)
            # Check against the complete original section, not the isolated chunk.
            # Duplicate/non-unique quotes are not promoted into a worker result.
            for field,validator in (("proposals",validate_rule),("actions",validate_action)):
                kept=[];seen=set()
                for obj in row[field]:
                    try:validator(obj,item["text"])
                    except (ValueError,KeyError,TypeError,ZeroDivisionError):
                        reasons["source_validation_rejected"]+=1;continue
                    key=digest(obj)
                    if key not in seen:kept.append(obj);seen.add(key)
                row[field]=kept
            row["status"]="PROPOSED" if row["proposals"] or row["actions"] else "ABSTAINED"
        except Exception as e:
            reasons[type(e).__name__]+=1
            row.update(status="FAILED",reason=type(e).__name__,proposals=[],actions=[])
        rows.append(row)
        # Checkpoint locally after each section; merger accepts only identified tasks.
        result={"run":p["run"],"slot":p["slot"],"input_hash":packet["sha256"],"extractor":model.identity,"rows":rows}
        write(output_path,{"payload":result,"sha256":digest(result)})
    if not rows:
        result={"run":p["run"],"slot":p["slot"],"input_hash":packet["sha256"],"extractor":"EMPTY_BATCH","rows":[]}
        write(output_path,{"payload":result,"sha256":digest(result)})
    print("SEMANTIC_WORKER_RESULT",p["slot"],len(rows),sum(r["status"]=="PROPOSED" for r in rows),flush=True)
    print("SEMANTIC_WORKER_DIAGNOSTIC "+canonical({"slot":p["slot"],"failed":dict(reasons),"abstained":sum(r["status"]=="ABSTAINED" for r in rows)}),flush=True)

def ingest(c,directory,batch_id,workers):
    if not re.fullmatch(r"(?:[0-9]+|local)-[0-9]+",batch_id) or not 1<=workers<=15:raise ValueError("batch scope")
    previous=c.execute("SELECT summary FROM semantic_batch_imports WHERE batch_id=?",(batch_id,)).fetchone()
    if previous:return {**json.loads(previous[0]),"already_imported":True}
    from collections import Counter
    reasons=Counter();abstained=0
    attempted=accepted=invalid=missing=failed=actions=duplicates=0;seen=set();directory=Path(directory)
    for slot in range(workers):
        inp=envelope(directory/("input-"+str(slot)+".json"));p=inp["payload"]
        if p["run"]!=batch_id or p["slot"]!=slot:raise ValueError("wrong input scope")
        expected={x["section_id"]:x for x in p["items"]}
        attempted+=len(expected)
        path=directory/("output-"+str(slot)+".json")
        if not path.exists():missing+=len(expected);continue
        try:
            packet=envelope(path);v=packet["payload"]
            if v["run"]!=batch_id or v["slot"]!=slot or v["input_hash"]!=inp["sha256"]:raise ValueError("worker mismatch")
            identity=v["extractor"]
            if not isinstance(identity,str) or len(identity)>240:raise ValueError("extractor")
            returned={}
            for row in v["rows"]:
                sec=row["section_id"]
                if sec not in expected or sec in returned or sec in seen:raise ValueError("unknown/duplicate task")
                returned[sec]=row
        except (ValueError,TypeError,KeyError):
            missing+=len(expected);continue
        missing+=len(expected)-len(returned)
        for sec,row in returned.items():
            seen.add(sec);item=expected[sec]
            actual=c.execute("""SELECT s.document_id,s.locator,s.text,d.sha256,d.system_to,x.status,q.status
              FROM document_sections s JOIN documents d ON d.id=s.document_id
              JOIN sources x ON x.id=d.source_id JOIN semantic_queue q ON q.section_id=s.id
              WHERE s.id=? AND (d.source_id NOT IN ('law','order') OR EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'))""",(sec,)).fetchone()
            if not actual or actual[4] is not None or actual[5]!="FETCHED" or actual[0]!=item["document_id"] or actual[3]!=item["document_hash"] or digest(actual[2])!=item["text_hash"] or row["text_hash"]!=item["text_hash"]:
                invalid+=1;continue
            if actual[6] in ("MODEL_PROPOSED","MODEL_FAILED","MODEL_ABSTAINED"):
                duplicates+=1;continue
            if actual[6] not in ("MODEL_PENDING","MODEL_RETRY"):
                invalid+=1;continue
            if row.get("status")=="ABSTAINED" or (row.get("status")=="PROPOSED" and not row.get("proposals") and not row.get("actions")):
                abstained+=1
                c.execute("UPDATE semantic_queue SET status='MODEL_ABSTAINED',attempts=attempts+1,updated_at=?,reason='no accepted literal candidate' WHERE section_id=?",(now(),sec))
                continue
            if row.get("status")!="PROPOSED":
                failed+=1
                reasons["worker_"+str(row.get("reason","unknown"))[:48]]+=1
                c.execute("UPDATE semantic_queue SET status=CASE WHEN attempts>=2 THEN 'MODEL_FAILED' ELSE 'MODEL_RETRY' END,attempts=attempts+1,updated_at=?,reason='worker failed' WHERE section_id=?",(now(),sec))
                continue
            if not isinstance(row.get("proposals"),list) or not isinstance(row.get("actions"),list) or len(row["proposals"])>96 or len(row["actions"])>96:
                invalid+=1;continue
            valid=0;bad=0
            for candidate in row["proposals"]:
                try:store(c,sec,actual[0],actual[1],actual[2],candidate,identity);valid+=1
                except (ValueError,KeyError,TypeError,ZeroDivisionError) as exc:
                    bad+=1;reasons["rule_"+str(exc)[:80]]+=1
            for candidate in row["actions"]:
                try:add(c,sec,actual[0],actual[1],actual[2],candidate,identity);actions+=1
                except (ValueError,KeyError,TypeError,ZeroDivisionError) as exc:
                    bad+=1;reasons["action_"+str(exc)[:80]]+=1
            accepted+=valid;invalid+=bad
            # Invalid model output does not count as fully processed.
            status="MODEL_RETRY" if bad else "MODEL_PROPOSED"
            c.execute("UPDATE semantic_queue SET status=CASE WHEN ?='MODEL_RETRY' AND attempts>=2 THEN 'MODEL_FAILED' ELSE ? END,attempts=attempts+1,updated_at=?,reason=? WHERE section_id=?",(status,status,now(),"invalid candidate" if bad else None,sec))
    summary={"batch_id":batch_id,"attempted_sections":attempted,"missing_sections":missing,
        "failed_sections":failed,"invalid_outputs":invalid,"accepted_rule_proposals":accepted,
        "accepted_action_proposals":actions,"duplicate_or_final_sections":duplicates,"abstained_sections":abstained,"rejection_reasons":dict(reasons),
        "status":"PARTIAL" if missing or failed or invalid or abstained else "BATCH_COMPLETE"}
    c.execute("INSERT INTO semantic_batch_imports VALUES(?,?,?)",(batch_id,canonical(summary),now()))
    return summary

def ingest_ready(db,directory,out,workers=12):
    directory=Path(directory);summaries=[];errors=[]
    dirs=sorted([p for p in directory.iterdir() if p.is_dir() and re.fullmatch(r"[0-9]+-[0-9]+",p.name)]) if directory.exists() else []
    if not dirs:
        summary={"status":"NO_READY_BATCH","batches":[],"errors":[]}
        write(Path(out)/"semantic_import_report.json",summary);return summary
    c=connect(db);setup(c);enqueue(c);deterministic_pass(c,limit=100000);c.commit()
    for path in dirs:
        c.execute("SAVEPOINT batch_ingest")
        try:
            marker=path/"complete.json"
            if marker.exists():
                ready=read(marker)
                if ready.get("run")!=path.name or ready.get("workers")!=workers:raise ValueError("completion marker")
            elif not all((path/("output-"+str(i)+".json")).exists() for i in range(workers)):
                raise ValueError("batch is not complete")
            result=ingest(c,path,path.name,workers)
            c.execute("RELEASE batch_ingest");c.commit();summaries.append(result)
        except (ValueError,KeyError,TypeError,OSError) as exc:
            c.execute("ROLLBACK TO batch_ingest");c.execute("RELEASE batch_ingest")
            errors.append({"batch_id":path.name,"error":type(exc).__name__})
    check(c);c.commit();c.close()
    summary={"status":"PARTIAL" if errors or any(r["status"]!="BATCH_COMPLETE" for r in summaries) else "IMPORTED",
        "batches":summaries,"errors":errors}
    write(Path(out)/"semantic_import_report.json",summary)
    print("SEMANTIC_INBOX_RESULT "+canonical(summary),flush=True)
    return summary

def merge(db,directory,out,workers):
    c=connect(db);setup(c);enqueue(c);deterministic_pass(c,limit=100000)
    imported=ingest(c,directory,run_key(),workers)
    from core.usability import record
    compiled=compile_semantics(c,run_key(),record,0)
    proposals=compile_pending(c,limit=500)
    from core.action_store import replan_after_semantics
    planner=replan_after_semantics(c,run_key(),proposals["action_ids"])
    from core.rehydrate import reload_solver_models
    check(c);c.commit()
    reload=reload_solver_models(c,run_key())
    summary={"run":run_key(),**imported,
      "compiled_candidates":compiled["candidate_count"],"new_action_mappings":proposals["compiled"],
      "queue":compiled["queue"],"planner":{"status":planner["status"],"actions":planner["action_count"],"domains":planner["domains"],"expired_or_inactive_actions":planner["expired_or_inactive_actions"],"queries":len(planner["queries"])},"model_reload":reload,"status":"PARTIAL" if imported["status"]!="BATCH_COMPLETE" or reload["status"]!="PASS" else "BATCH_COMPLETE",
      "scope":"completed batch only; semantic interpretation and full legal applicability not certified"}
    task(c,run_key(),"parallel_semantic_batch",summary["status"],summary);c.commit();c.close()
    write(Path(out)/"semantic_batch_report.json",summary)
    print("SEMANTIC_MERGE_RESULT "+canonical(summary),flush=True)

def main():
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest="cmd",required=True)
    a=sub.add_parser("prepare");a.add_argument("--db",default="state/lab.sqlite");a.add_argument("--directory",default="batch");a.add_argument("--workers",type=int,default=12);a.add_argument("--count",type=int,default=8)
    a=sub.add_parser("worker");a.add_argument("--input",required=True);a.add_argument("--output",required=True)
    a=sub.add_parser("merge");a.add_argument("--db",default="state/lab.sqlite");a.add_argument("--directory",default="batch");a.add_argument("--out",default="out");a.add_argument("--workers",type=int,default=12)
    a=sub.add_parser("ingest-ready");a.add_argument("--db",default="state/lab.sqlite");a.add_argument("--directory",default="batch/inbox");a.add_argument("--out",default="out");a.add_argument("--workers",type=int,default=12)
    a=p.parse_args()
    if a.cmd=="ingest-ready":ingest_ready(a.db,a.directory,a.out,a.workers)
    elif a.cmd=="prepare":prepare(a.db,a.directory,a.workers,a.count)
    elif a.cmd=="worker":worker(a.input,a.output)
    else:merge(a.db,a.directory,a.out,a.workers)
if __name__=="__main__":main()
