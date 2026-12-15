"""Bank-published Taiwan quote timestamps; fetch time must not substitute for them."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

TAIPEI=ZoneInfo("Asia/Taipei")
MAX_QUOTE_GAP_SECONDS=600
MARKER="fx_quote_time_v1"
STAMP=r"(20\d{2})[/.-](\d{1,2})[/.-](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?"
LABELS={"s01":r"牌價最新掛牌時間|掛牌時間","s02":r"牌告(?:匯率)?時間|更新時間",
        "s03":r"更新時間","s04":r"牌告(?:匯率)?時間|更新時間"}

def quote_instant(value):
    m=re.fullmatch(STAMP,value.strip()) if isinstance(value,str) else None
    if not m:return None
    try:return datetime(*(int(x or 0) for x in m.groups()),tzinfo=TAIPEI)
    except ValueError:return None

def explicit_quote_time(source,text):
    label=LABELS.get(source)
    if not label:return None
    matches=re.findall(r"(?:"+label+r")\s*[：:]\s*("+STAMP+r")",text)
    valid={quote_instant(m[0]):m[0] for m in matches if quote_instant(m[0]) is not None}
    return next(iter(valid.values())) if len(valid)==1 else None

def live_quote_time(value,at):
    stamp=quote_instant(value)
    return bool(stamp and at.tzinfo is not None and stamp.date()==at.astimezone(TAIPEI).date() and
                0<=(at-stamp).total_seconds()<=MAX_QUOTE_GAP_SECONDS)

def pair_candidates(rows):
    indexed=[(i,r,quote_instant(r.get("source_time"))) for i,r in enumerate(rows)]
    return [(i,j) for i,a,ta in indexed for j,b,tb in indexed if a["source"]!=b["source"] and
            ta is not None and tb is not None and ta.date()==tb.date() and
            abs((tb-ta).total_seconds())<=MAX_QUOTE_GAP_SECONDS]


def quote_inventory(c,run,rows,record):
    """Keep verified single-source observations usable even when no pair qualifies."""
    import z3
    from core.ir import q
    from fractions import Fraction
    by_source={}
    for row in rows:
        if quote_instant(row.get("source_time")) is None or not row.get("evidence_id"):continue
        by_source.setdefault(row["source"],[]).append(row)
    results=[]
    for source,observations in sorted(by_source.items()):
        chosen=z3.Int("selected_quote")
        bid,ask=z3.Reals("published_bid published_ask")
        cases=[z3.And(chosen==i,bid==q(Fraction(r["bid"])),ask==q(Fraction(r["ask"])))
               for i,r in enumerate(observations)]
        for label,query,expected in (("observed",z3.BoolVal(True),"SAT"),
             ("nonpositive_or_inverted",z3.Or(bid<=0,ask<bid),"UNSAT")):
            sol=z3.Solver();sol.add(z3.Or(*cases),query)
            results.append(record(c,run,"fx_quote_inventory",source+":"+label,sol,expected,
                [r["evidence_id"] for r in observations],"bank-published quote scope only, no spread or executable price"))
    return {"status":"DIAGNOSTIC_Z3" if results and all(r["matched"] for r in results) else "NO_MODEL" if not results else "FAILED",
            "banks":len(by_source),"checks":results}
