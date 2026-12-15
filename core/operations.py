"""Independent scheduled-run ledger. Manual/push runs never count as daily SLA."""
import json,os,re,urllib.request
from datetime import datetime,timedelta,time,timezone
from pathlib import Path

SCHEDULE_HOUR=22
def instant(s):
    x=datetime.fromisoformat(s.replace("Z","+00:00"))
    if x.tzinfo is None:raise ValueError("naive timestamp")
    return x.astimezone(timezone.utc)

def compute(runs,at,window=30):
    at=at.astimezone(timezone.utc)
    if not 1<=window<=90:raise ValueError("window")
    # Associate runs with the most recent 22:00 UTC scheduled slot. Give a
    # full 24 hours before declaring a slot missing; today's slot is not due.
    latest=datetime.combine(at.date(),time(SCHEDULE_HOUR),timezone.utc)
    if latest>at:latest-=timedelta(days=1)
    last_closed=latest-timedelta(days=1)
    slots=[last_closed-timedelta(days=n) for n in reversed(range(window))]
    by_slot={s:[] for s in slots}
    for r in runs:
        if r.get("event")!="schedule":continue
        try:t=instant(r["created_at"])
        except (KeyError,ValueError,TypeError):continue
        slot=datetime.combine(t.date(),time(SCHEDULE_HOUR),timezone.utc)
        if slot>t:slot-=timedelta(days=1)
        if slot in by_slot:by_slot[slot].append(r)
    days=[];successes=0
    for slot in slots:
        rs=sorted(by_slot[slot],key=lambda r:(r["created_at"],r["id"]))
        # A rerun of a scheduled run is still one scheduled slot, not two.
        statuses=[r.get("conclusion") if r.get("status")=="completed" else "pending" for r in rs]
        ok="success" in statuses
        successes+=ok
        days.append({"scheduled_utc":slot.isoformat(),"run_ids":[int(r["id"]) for r in rs],
                     "outcome":"SUCCESS" if ok else ("MISSING" if not rs else "INCOMPLETE" if "pending" in statuses else "FAILED"),
                     "conclusions":statuses})
    actual_days=sum(bool(d["run_ids"]) for d in days)
    ratio=successes/window
    return {"status":"PASS" if window==30 and actual_days==30 and ratio>=.95 else "INCOMPLETE",
            "expected_closed_slots":window,"slots_with_actual_runs":actual_days,"successful_slots":successes,
            "success_rate":str(successes)+"/"+str(window),"success_rate_percent":round(100*ratio,4),
            "slots":days,"as_of_utc":at.isoformat(),
            "scope":"database workflow only; success requires whole workflow conclusion, including Z3 acceptance. Push/manual runs excluded; missed slots count as not successful."}

def collect(at=None):
    at=at or datetime.now(timezone.utc)
    repo=os.environ.get("GITHUB_REPOSITORY","");token=os.environ.get("GH_TOKEN")
    if not token or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repo):
        return {"status":"UNAVAILABLE","reason":"GitHub scheduled-run API context missing"}
    cutoff=(at-timedelta(days=32)).date().isoformat()
    runs=[]
    for page in range(1,5):
        url="https://api.github.com/repos/"+repo+"/actions/workflows/database.yml/runs?event=schedule&created=%3E%3D"+cutoff+"&per_page=100&page="+str(page)
        req=urllib.request.Request(url,headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json","User-Agent":"LAB-operations-audit"})
        with urllib.request.urlopen(req,timeout=15) as response:
            data=json.load(response)
        rows=data.get("workflow_runs")
        if not isinstance(rows,list):raise ValueError("run response")
        runs.extend(rows)
        if len(rows)<100:return compute(runs,at)
    return {"status":"UNAVAILABLE","reason":"run API pagination bound reached; no incomplete SLA certification"}

def main():
    try:result=collect()
    except Exception as e:result={"status":"UNAVAILABLE","error":type(e).__name__}
    out=Path("out");out.mkdir(exist_ok=True)
    (out/"operations_report.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print("OPERATIONS_AUDIT "+json.dumps({k:v for k,v in result.items() if k!="slots"},ensure_ascii=False),flush=True)
if __name__=="__main__":main()
