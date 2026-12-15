"""Read-only research interface for the persisted action universe.
No trading, claims, payments or state-changing external operations.
"""
import argparse,json,sqlite3
from pathlib import Path
from fractions import Fraction as F
from core.action_store import load
from core.review import resolve,current_evidence
from core.planner import plan
from core.verify import maximize_cents,minimize_capital

def readonly(path):
    p=Path(path).resolve()
    c=sqlite3.connect(p.as_uri()+"?mode=ro",uri=True);return c

def universe(c,run=None):
    if run is None:
        row=c.execute("""SELECT r.run_id FROM run_action_set r JOIN tasks t ON t.run_id=r.run_id
           WHERE t.kind='temporal_planner' ORDER BY t.created_at DESC LIMIT 1""").fetchone()
        if not row:return None,[]
        run=row[0]
    ids=[x[0] for x in c.execute("SELECT action_id FROM run_action_set WHERE run_id=? ORDER BY action_id",(run,))]
    current=[]
    for a in load(c,ids):
        if not all(current_evidence(c,e)[0] for e in a.evidence):continue
        if a.domain in ("market","crypto_fee_scenario","fx_cash"):
            from datetime import datetime,timezone
            stamps=[c.execute("SELECT d.fetched_at FROM evidence e JOIN documents d ON d.id=e.document_id WHERE e.id=?",(e,)).fetchone()[0] for e in a.evidence]
            if any(not 0<=(datetime.now(timezone.utc)-datetime.fromisoformat(t)).total_seconds()<=600 for t in stamps):continue
        current.append(a)
    return run,current

def main():
    p=argparse.ArgumentParser();p.add_argument("--db",default="state/lab.sqlite")
    sub=p.add_subparsers(dest="cmd",required=True)
    a=sub.add_parser("status");a.add_argument("--run")
    s=sub.add_parser("evidence");s.add_argument("phrase");s.add_argument("--limit",type=int,default=10)
    g=sub.add_parser("gaps");g.add_argument("--limit",type=int,default=30)
    q=sub.add_parser("query");q.add_argument("--run");q.add_argument("--cash",required=True);q.add_argument("--capital",required=True)
    q.add_argument("--steps",type=int,default=4);q.add_argument("--horizon",type=int,default=0)
    q.add_argument("--facts-json");q.add_argument("--conditional",action="store_true");q.add_argument("--minimize-capital",action="store_true");q.add_argument("--minimum-gain",default="0.01")
    q.add_argument("--goal-resource");q.add_argument("--goal-amount");q.add_argument("--max-spend")
    args=p.parse_args();c=readonly(args.db)
    try:
        if args.cmd=="evidence":
            from core.evidence_search import search
            print(json.dumps(search(c,args.phrase,args.limit),ensure_ascii=False,indent=2));return
        if args.cmd=="gaps":
            if not 1<=args.limit<=100:raise ValueError("gap limit")
            rows=c.execute("SELECT id,domain,description,status,last_seen FROM research_gaps ORDER BY last_seen DESC,id LIMIT ?",(args.limit,)).fetchall()
            print(json.dumps([{"id":r[0],"domain":r[1],"description":r[2],"status":r[3],"last_seen":r[4],"candidate_count":c.execute("SELECT count(*) FROM gap_candidates WHERE gap_id=?",(r[0],)).fetchone()[0]} for r in rows],ensure_ascii=False,indent=2));return
        run,actions=universe(c,args.run)
        actions,policies,proofs=resolve(c,actions)
        if args.cmd=="status":
            result={"run":run,"actions":len(actions),"reviewed":len(proofs),"domains":sorted({x.domain for x in actions}),"resources":sorted({k for x in actions for d in (x.inputs,x.outputs,x.fixed_inputs,x.fixed_outputs,x.computed_inputs,x.computed_outputs) for k in d})}
        else:
            facts={}
            if args.facts_json:facts=json.loads(Path(args.facts_json).read_text(encoding="utf-8"))
            if not isinstance(facts,dict):raise ValueError("facts")
            statuses=facts.get("qualification",{});typed=facts.get("policy",{})
            target=None
            if args.goal_resource:
                if args.goal_amount is None or args.max_spend is None:raise ValueError("goal amount and max spend required")
                target=(args.goal_resource,F(args.goal_amount))
            if args.minimize_capital:
                if target:raise ValueError("capital minimization requires a cash goal")
                result=minimize_capital(actions,args.cash,args.capital,args.steps,args.horizon,statuses,not args.conditional,F(args.minimum_gain),policies=policies,policy_facts=typed)
                if result.get("best"):result["best"].pop("model",None)
            else:
                result=plan(actions,{args.cash:F(args.capital)},args.cash,args.steps,args.horizon,statuses,not args.conditional,
                            min_gain=F(args.minimum_gain),policies=policies,policy_facts=typed,target=target,max_spend=F(args.max_spend) if target else None)
            result.pop("model",None)
            result.update(run=run,reviewed_action_count=len(proofs),scope="conditional or reviewed bounded model, not an executed transaction")
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
    finally:c.close()
if __name__=="__main__":main()
