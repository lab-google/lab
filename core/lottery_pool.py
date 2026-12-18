"""Read-only reconciliation of issued prize-pool notices (no betting or prediction)."""
from datetime import date,datetime,timezone
import gzip
from pathlib import Path
import re
from zoneinfo import ZoneInfo
import zlib

from bs4 import BeautifulSoup
import z3

from core.corpus_reconciliation import _instant
from core.db import canonical,digest,document,evidence,section
from core.lottery import EXPECTED

URL="https://lotto.ctbcbank.com/result_all.htm"
KIND="ctbc_pool_columns_v1"
STATUS="VERIFIED_ARCHIVED_LOTTERY_POOL"
GAMES=("威力彩","大樂透")
SOURCE="lottery"
SIZE=2_000_000
SCOPE=("Observed issuer tables for an exact archived draw only. Blank prior-pool cells are not published "
       "amounts and are excluded from the displayed-cell subtotal. Any difference versus the headline "
       "is unassigned. Award amounts are not redemptions, predicted returns or next-draw balances.")
HEADER=["獎項","對中獎號數","本期各獎項獎金總額","上期累積獎金總額","中獎注數","每注中獎獎金"]
HEADLINE="本期總獎金（含累積）"


def integer(text):
    if not re.fullmatch(r"(?:0|[1-9]\d{0,14}|[1-9]\d{0,2}(?:,\d{3}){1,4})",text,re.ASCII):
        raise ValueError("invalid lottery integer")
    return int(text.replace(",",""))


def index(raw):
    if len(raw)>SIZE:raise ValueError("oversized lottery archive")
    dom=BeautifulSoup(raw,"html.parser")
    if not dom.title or dom.title.get_text(strip=True)!="獎號與獎金分配":
        raise ValueError("unexpected lottery archive title")
    tables=dom.find_all("table")
    if len(tables)>4000:raise ValueError("oversized lottery table count")
    positions={id(t):i+1 for i,t in enumerate(tables)}
    # Only direct rows and direct cells of each table count. Parent rows are not descendants' copies.
    trsets={}
    for row in dom.find_all("tr"):
        table=row.find_parent("table")
        if table is not None:
            trsets.setdefault(id(table),[]).append([
                re.sub(r"\s+","",cell.get_text(" ",strip=True))
                for cell in row.find_all(["td","th"],recursive=False)])
    def tr(t):return trsets.get(id(t),[])
    def id_table(t):
        return [r[0] if r else None for r in tr(t)[:3]]==["遊戲","期別","開獎日期"]
    def summary_table(t):return any(r and r[0]==HEADLINE for r in tr(t))
    def prize_table(t):return tr(t)[:2]==[["本期獎金分配"],HEADER]
    ids=[t for t in tables if id_table(t)]
    outs=[]
    for game in GAMES:
        same=[t for t in ids if tr(t)[0]==["遊戲",game]]
        if len(same)!=1:continue
        identity=same[0]
        try:
            region=next(p for p in identity.find_parents("table") if any(prize_table(q) for q in p.find_all("table")))
            nearby=region.find_all("table")
            if [id(t) for t in nearby if id_table(t)]!=[id(identity)]:raise ValueError("ambiguous draw grouping")
            totals=[t for t in nearby if summary_table(t)]
            prizes=[t for t in nearby if prize_table(t)]
            if len(totals)!=1 or len(prizes)!=1:raise ValueError("ambiguous pool tables")
            if any(len(row)!=2 for row in tr(identity)[:3]):raise ValueError("invalid identity cells")
            issue=re.fullmatch(r"第([0-9]{9})期",tr(identity)[1][1])
            when=re.fullmatch(r"民國([0-9]{3})年([0-9]{1,2})月([0-9]{1,2})日",tr(identity)[2][1])
            if not issue or not when or issue[1][:3]!=when[1]:
                raise ValueError("draw date/issue mismatch")
            day=date(int(when[1])+1911,int(when[2]),int(when[3])).isoformat()
            headrows=[(i,r) for i,r in enumerate(tr(totals[0]),1) if r and r[0]==HEADLINE]
            if len(headrows)!=1:raise ValueError("multiple published headlines")
            hidx,head=headrows[0]
            if len(head)<4 or head[1]!="新臺幣" or head[-1]!="元整" or any(head[3:-1]):
                raise ValueError("headline cells")
            awarded=[]
            tierrows=tr(prizes[0])[2:]
            if [row[0] if row else "" for row in tierrows]!=EXPECTED[game][0].split():
                raise ValueError("incomplete award order")
            for rownum,row in enumerate(tierrows,3):
                if len(row)!=6:raise ValueError("invalid award cells")
                label,_,allocation,prior,winners,prize=row
                item={"tier":label,"allocation_twd":integer(allocation),"prior_pool_twd":integer(prior) if prior else None,
                      "winning_entries":integer(winners),"per_award_twd":integer(prize),
                      "row":rownum}
                if not item["winning_entries"] and item["per_award_twd"]:
                    raise ValueError("amount for a zero-winner tier")
                awarded.append(item)
            outs.append({"game":game,"issue":issue[1],"draw_date":day,"headline_twd":integer(head[2]),
                         "source_tables":{"identity":positions[id(identity)],"headline":positions[id(totals[0])],
                                          "headline_row":hidx,"awards":positions[id(prizes[0])]},
                         "tiers":awarded})
        except (ValueError,StopIteration):continue
    return outs


def key(row):return row["game"]+":"+row["issue"]


def store(c,raw,h):
    if digest(raw)!=h:raise ValueError("lottery archive digest mismatch")
    try:rows=index(raw)
    except ValueError:return "UNRECOGNIZED"
    if not rows:return "UNRECOGNIZED"
    doc,new=document(c,SOURCE,KIND,[KIND,h,rows],h,{"url":URL})
    if new:
        for row in rows:section(c,doc,key(row),canonical(row))
    return "OBSERVED"


def amounts(entry):
    ts=entry["tiers"]
    def pool(row):return row["allocation_twd"]+(row["prior_pool_twd"] or 0)
    def award(row):return row["winning_entries"]*row["per_award_twd"]
    subtotal=sum(pool(t) for t in ts)
    positive=[t for t in ts if t["winning_entries"]]
    return {"total_of_published_tier_cells_twd":subtotal,"announced_minus_tier_cells_twd":entry["headline_twd"]-subtotal,
            "announced_awards_at_winning_entry_counts_twd":sum(map(award,ts)),
            "pool_in_zero_winner_rows_twd":sum(pool(t) for t in ts if not t["winning_entries"]),
            "unassigned_pool_minus_awards_in_positive_winner_rows_twd":sum(pool(t)-award(t) for t in positive)}


def proofs(entry):
    ts=entry["tiers"]
    vars=[z3.Ints(f"allocation_{i} prior_{i} count_{i} individual_{i}") for i in range(len(ts))]
    h=z3.Int("headline_twd")
    rows=[(a+p,n,n*x) for a,p,n,x in vars]
    zs=z3.Solver();zs.set(timeout=5000);zs.add(h==entry["headline_twd"])
    for (a,p,n,x),r in zip(vars,ts,strict=True):
        zs.add(a==r["allocation_twd"],p==(r["prior_pool_twd"] or 0),n==r["winning_entries"],x==r["per_award_twd"])
    total=z3.Sum([pool for pool,_,_ in rows]); awarded=z3.Sum([pay for _,_,pay in rows])
    no_winners=z3.Sum([z3.If(n==0,pool,0) for pool,n,_ in rows])
    difference=z3.Sum([z3.If(n>0,pool-pay,0) for pool,n,pay in rows])
    count=amounts(entry)
    return zs, [
        ("published_cell_subtotal_and_headline_difference","UNSAT",z3.Or(total!=count["total_of_published_tier_cells_twd"],
             h-total!=count["announced_minus_tier_cells_twd"])),
        ("awarded_totals_and_unassigned_pool","UNSAT",z3.Or(awarded!=count["announced_awards_at_winning_entry_counts_twd"],
             no_winners!=count["pool_in_zero_winner_rows_twd"],
             difference!=count["unassigned_pool_minus_awards_in_positive_winner_rows_twd"])),
        ("any_pool_over_allocation","SAT" if any(t["winning_entries"]*t["per_award_twd"]>
         t["allocation_twd"]+(t["prior_pool_twd"] or 0) for t in ts) else "UNSAT",z3.Or(*(pay>pool for pool,_,pay in rows))),
    ]


def lookup(c,raw_dir,sha,game,issue,known_at):
    if game not in GAMES or not re.fullmatch(r"[0-9]{9}",issue) or not re.fullmatch(r"[a-f0-9]{64}",sha):
        raise ValueError("exact supported game, nine-digit issue and SHA-256 required")
    cutoff=_instant(known_at)
    try:
        with gzip.open(Path(raw_dir)/(sha+".gz"),"rb") as f:raw=f.read(SIZE+1)
        if digest(raw)!=sha:raise ValueError("archive digest mismatch")
        rows=index(raw)
        hdr=c.execute("""SELECT d.id,d.fetched_at,d.sha256,d.metadata FROM documents d JOIN sources s ON s.id=d.source_id
                        WHERE s.id=? AND s.url=? AND d.external_id=? AND d.raw_sha256=?""",(SOURCE,URL,KIND,sha)).fetchall()
        if not hdr:return {"status":"UNVERIFIED_ARCHIVE"}
        observations=sorted((_instant(ts),doc,h,m) for doc,ts,h,m in hdr)
        eligible=[x for x in observations if x[0]<=cutoff]
        if not eligible:return {"status":"NOT_KNOWN_AT_CUTOFF"}
        ts,doc,version,meta=eligible[0]
        actual=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=? ORDER BY id",(doc,)).fetchall()
        expect=sorted((digest([doc,key(x)]),key(x),canonical(x)) for x in rows)
        if actual!=expect or version!=digest([KIND,sha,rows]) or meta!=canonical({"url":URL}):
            raise ValueError("archive SQLite mismatch")
    except (OSError,EOFError,ValueError,zlib.error):return {"status":"UNVERIFIED_ARCHIVE"}
    entry=next((e for e in rows if e["game"]==game and e["issue"]==issue),None)
    if entry is None:return {"status":"EXACT_DRAW_NOT_IN_ARCHIVE"}
    if entry["draw_date"]>ts.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat():
        return {"status":"UNVERIFIED_ARCHIVE"}
    solver,models=proofs(entry)
    if any(str(solver.check(stmt)).upper()!=expect for _,expect,stmt in models):
        return {"status":"PROOF_UNVERIFIED"}
    return {"status":STATUS,"observed_at":ts.isoformat(),"source_url":URL,"source_sha256":sha,"document_id":doc,
            "section_id":digest([doc,key(entry)]),"entry":entry,"amounts":amounts(entry),
            "checks":{name:value for name,value,_ in models},"scope":SCOPE}


def audit(c,run,report,raw_dir,record):
    if report.get("pool_rows")!="OBSERVED":return {"status":"SOURCE_UNAVAILABLE"}
    sha=report["raw_sha256"];now=datetime.now(timezone.utc).isoformat();checks=[]
    packets=[]
    for r in report.get("observations",[]):
        if r["game"] not in GAMES:continue
        p=lookup(c,raw_dir,sha,r["game"],r["issue"],now)
        if p["status"]!=STATUS:return p
        packets.append(p)
    if {p["entry"]["game"] for p in packets}!=set(GAMES):return {"status":"INCOMPLETE_SCOPE"}
    for p in packets:
        entry=p["entry"]
        ref=evidence(c,p["document_id"],key(entry),canonical(entry),p["section_id"])
        solver,models=proofs(entry)
        for name,wanted,stmt in models:
            solver.push();solver.add(stmt)
            checks.append(record(c,run,"ctbc_prize_pool",key(entry)+":"+name,solver,wanted,[ref],SCOPE))
            solver.pop()
    return {"status":"DIAGNOSTIC_Z3" if checks and all(x["matched"] for x in checks) else "UNVERIFIED","checks":checks}
