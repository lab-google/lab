"""Bank-published Taiwan quote timestamps; fetch time must not substitute for them."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

TAIPEI=ZoneInfo("Asia/Taipei")
MAX_QUOTE_GAP_SECONDS=600
MARKER="fx_quote_time_v4"
ARCHIVE="bank_quote_sections_v4"
STAMP=r"(20\d{2})[/.-](\d{1,2})[/.-](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?"
LABELS={"s01":r"牌價最新掛牌時間|掛牌時間","s02":r"牌告(?:匯率)?時間|更新時間",
        "s03":r"更新時間","s04":r"牌告(?:匯率)?時間|更新時間"}

def quote_instant(value):
    m=re.fullmatch(STAMP,value.strip()) if isinstance(value,str) else None
    if not m:return None
    try:return datetime(*(int(x or 0) for x in m.groups()),tzinfo=TAIPEI)
    except ValueError:return None

def explicit_quote_time(source,text,*,label=None):
    label=label or LABELS.get(source)
    if not label:return None
    # A damaged second publication label is ambiguity, not evidence that
    # the first label is authoritative. Do not accept a timestamp prefix.
    labels=list(re.finditer(r"(?:"+label+r")\s*[：:]\s*",text))
    valid={}
    for found in labels:
        tail=text[found.end():]
        stamp=re.match(STAMP+r"(?![\d:./-])",tail)
        if not stamp:return None
        # These adapters only establish printed Taipei-local times. Do not
        # strip an explicit zone and silently reinterpret the wall clock.
        suffix=tail[stamp.end():]
        if re.match(r"\s*(?:[（(]\s*)?(?:Z\b|UTC\b|GMT\b|[+−-]\s*[0-9])",suffix,re.I):
            return None
        instant=quote_instant(stamp[0])
        if instant is None:return None
        valid[instant]=stamp[0]
    return next(iter(valid.values())) if len(valid)==1 else None


def source_quote_scope(source,soup):
    """The First Bank quote table and its clock share one named panel."""
    if source!="s04":
        return soup
    panels=soup.select("#forex_rate_content")
    if panels or soup.select_one("#forward_forex_content"):
        if len(panels)!=1:
            return None
        panel,=panels
        headings=[x.get_text(" ",strip=True) for x in panel.select("table > caption")]
        return panel if headings==["各幣別牌告匯率表格"] else None
    return soup  # Previous source format uses explicit quote labels, never effective date.


def source_quote_time(source,soup):
    scope=source_quote_scope(source,soup)
    if scope is None:
        return None
    text=scope.get_text(" ",strip=True)
    if source=="s04" and scope is not soup:
        return explicit_quote_time(source,text,label=r"資料生效日期")
    return explicit_quote_time(source,text)


def live_quote_time(value,at):
    stamp=quote_instant(value)
    return bool(stamp and at.tzinfo is not None and stamp.date()==at.astimezone(TAIPEI).date() and
                0<=(at-stamp).total_seconds()<=MAX_QUOTE_GAP_SECONDS)

def pair_candidates(rows):
    indexed=[(i,r,quote_instant(r.get("source_time"))) for i,r in enumerate(rows)]
    return [(i,j) for i,a,ta in indexed for j,b,tb in indexed if a["source"]!=b["source"] and
            ta is not None and tb is not None and ta.date()==tb.date() and
            abs((tb-ta).total_seconds())<=MAX_QUOTE_GAP_SECONDS]


def archive_quotes(c, key, meta, raw):
    """Release solver inputs only when all stored rows match the verified HTML."""
    from bs4 import BeautifulSoup
    from lab import SOURCES,quotes
    from core.db import canonical,digest,document,evidence,section
    raw_hash=meta["sha256"]
    if digest(raw)!=raw_hash or key!="bank:"+meta.get("id",""):
        raise ValueError("bank quote raw identity mismatch")
    sid=meta["id"]
    configured=SOURCES.get(sid)
    if sid not in LABELS or not configured or (meta["url"],meta["layout"])!=configured[1:]:
        raise ValueError("bank quote source mismatch")
    soup=BeautifulSoup(raw,"html.parser")
    declared=meta.get("source_time")
    public=source_quote_time(sid,soup)
    if declared is not None and (quote_instant(declared) is None or quote_instant(declared)!=quote_instant(public)):
        raise ValueError("bank quote time not bound to public page")
    # A caller that withheld a timestamp (e.g. future quote) may not regain it.
    rows=quotes({**meta,"source_time":public if declared is not None else None},soup)
    if not rows:
        raise ValueError("no quotes")
    expected={r["currency"]+":"+r["kind"]:canonical(r) for r in rows}
    fields={"source_url":meta["url"],"source_time":public if declared is not None else None,"time_parser":MARKER}
    version=[ARCHIVE,raw_hash,fields,expected]
    doc,new=document(c,key,"snapshot",version,raw_hash,fields)
    if new:
        for loc,body in expected.items():
            section(c,doc,loc,body)
    header=c.execute("SELECT raw_sha256,sha256,metadata FROM documents WHERE id=? AND system_to IS NULL",(doc,)).fetchone()
    if header!=(raw_hash,digest(version),canonical(fields)):
        raise ValueError("bank quote archive header mismatch")
    stored=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
    if len(stored)!=len(expected) or {loc:body for _,loc,body in stored}!=expected:
        raise ValueError("bank quote archive rows mismatch")
    ids={loc:evidence(c,doc,loc,body,sec) for sec,loc,body in stored}
    return doc,[{**r,"evidence_id":ids[r["currency"]+":"+r["kind"]]} for r in rows]


def quote_inventory(c,run,rows,record):
    """Keep verified single-source observations usable even when no pair qualifies."""
    import z3
    from core.ir import q
    from fractions import Fraction
    by_source={}
    for row in rows:
        if quote_instant(row.get("source_time")) is None or not row.get("evidence_id"):continue
        by_source.setdefault(row["source"],[]).append(row)
    results=[];diagnostics=[]
    for source,observations in sorted(by_source.items()):
        chosen=z3.Int("selected_quote")
        bid,ask,gap,loss=z3.Reals("published_bid published_ask quoted_gap quoted_roundtrip_loss_fraction")
        cases=[]
        mismatches=[]
        for i,r in enumerate(observations):
            b,a=Fraction(r["bid"]),Fraction(r["ask"])
            gap_value=a-b
            loss_value=gap_value/a if a>0 else Fraction(0)
            cases.append(z3.And(chosen==i,bid==q(b),ask==q(a),gap==q(gap_value),loss==q(loss_value)))
            mismatches.append(z3.And(chosen==i,loss*q(a)!=q(gap_value)))
            if 0<b<=a:
                diagnostics.append({"bank":source,"currency":r["currency"],"quote_kind":r["kind"],
                    "published_at_taipei":quote_instant(r["source_time"]).isoformat(),
                    "quoted_gap_twd_per_unit":str(gap_value),
                    "quoted_roundtrip_loss_fraction":str(loss_value),"evidence_id":r["evidence_id"]})
        invalid=z3.Or(bid<=0,ask<bid,gap!=ask-bid,loss<0,loss>=1,*mismatches)
        for label,query,expected in (("observed",z3.BoolVal(True),"SAT"),
             ("nonpositive_inverted_or_inconsistent_gap",invalid,"UNSAT")):
            sol=z3.Solver();sol.add(z3.Or(*cases),query)
            results.append(record(c,run,"fx_quote_inventory",source+":"+label,sol,expected,
                [r["evidence_id"] for r in observations],"same bank, currency, quote kind and publication instant; indicative bid–ask gap before fees, not an executable price"))
    verified=bool(results) and all(r["matched"] for r in results)
    return {"status":"DIAGNOSTIC_Z3" if verified else "NO_MODEL" if not results else "FAILED",
            "banks":len(by_source),"checks":results,"quoted_gap_observations":diagnostics if verified else []}

def current_archive_quote(c,ev,at):
    """Bind a live action to its exact quote row and the whole active snapshot."""
    import json
    from core.db import canonical,digest
    from lab import SOURCES
    row=c.execute("""SELECT d.id,d.source_id,d.raw_sha256,d.sha256,d.metadata,d.external_id,
        e.locator,e.excerpt,e.section_id
        FROM evidence e JOIN documents d ON d.id=e.document_id
        WHERE e.id=? AND d.system_to IS NULL""",(ev,)).fetchone()
    if row is None:return None
    doc,key,raw_hash,version,raw_fields,external,locator,excerpt,section_id=row
    bank=key.removeprefix("bank:")
    if not raw_hash or not re.fullmatch(r"[0-9a-f]{64}",raw_hash) or bank not in LABELS or key!="bank:"+bank or external!="snapshot":
        return None
    try:
        fields=json.loads(raw_fields)
        if not isinstance(fields,dict) or canonical(fields)!=raw_fields or set(fields)!={"source_url","source_time","time_parser"}:
            return None
        if fields["source_url"]!=SOURCES[bank][1] or fields["time_parser"]!=MARKER or not live_quote_time(fields["source_time"],at):
            return None
        rows=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
        by_loc={loc:body for _,loc,body in rows}
        if len(by_loc)!=len(rows) or digest([ARCHIVE,raw_hash,fields,by_loc])!=version or (section_id,locator,excerpt) not in rows:
            return None
        quote=json.loads(excerpt)
        if (quote["source"],quote["kind"],quote["currency"]+":cash",quote_instant(quote["source_time"])) != (
            bank,"cash",locator,quote_instant(fields["source_time"])):
            return None
        return quote
    except (TypeError,ValueError,KeyError,AttributeError):
        return None


def lookup(c, raw_hash, bank, currency, kind, published_at):
    """Read an exact versioned public quote, not a current offer or execution price."""
    import json
    from fractions import Fraction
    import z3
    from core.db import canonical,digest
    from core.ir import q
    from lab import SOURCES
    if not re.fullmatch(r"[0-9a-f]{64}",raw_hash):
        raise ValueError("explicit raw SHA256 required")
    if bank not in LABELS or not re.fullmatch(r"[A-Z]{3}",currency) or kind not in ("cash","spot"):
        raise ValueError("invalid bank source, currency or quote kind")
    if not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?\+08:00",published_at):
        raise ValueError("exact Taipei publication timestamp required")
    expected_time=datetime.fromisoformat(published_at)
    key="bank:"+bank
    docs=c.execute("""SELECT id,sha256,metadata FROM documents WHERE
        source_id=? AND external_id='snapshot' AND raw_sha256=? ORDER BY fetched_at DESC,id""",
        (key,raw_hash)).fetchall()
    verified={}
    for doc,archive_hash,header in docs:
        try:
            fields=json.loads(header)
            if not isinstance(fields,dict) or canonical(fields)!=header or set(fields)!={"source_url","source_time","time_parser"}:
                continue
            if fields["source_url"]!=SOURCES[bank][1] or fields["time_parser"]!=MARKER or quote_instant(fields["source_time"])!=expected_time:
                continue
            sections=c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)).fetchall()
            expected={loc:body for _,loc,body in sections}
            if len(expected)!=len(sections) or digest([ARCHIVE,raw_hash,fields,expected])!=archive_hash:
                continue
            for sec,loc,body in sections:
                if loc==currency+":"+kind:
                    quote=json.loads(body)
                    if (quote["source"],quote["currency"],quote["kind"],quote_instant(quote["source_time"]))!=(bank,currency,kind,expected_time):
                        continue
                    verified.setdefault(archive_hash,(doc,sec,loc,quote))
        except (KeyError,TypeError,ValueError):
            continue
    if len(verified)!=1:
        return {"status":"OBSERVATION_UNAVAILABLE"}
    doc,sec,loc,row=next(iter(verified.values()))
    bid,ask=Fraction(row["bid"]),Fraction(row["ask"])
    if not 0<bid<=ask:
        return {"status":"OBSERVATION_UNAVAILABLE"}
    b,a,g=z3.Reals("fx_observed_bid fx_observed_ask fx_observed_gap")
    solver=z3.Solver()
    solver.add(b==q(bid),a==q(ask),g==a-b)
    if solver.check()!=z3.sat or not z3.is_true(z3.simplify(solver.model().eval(g)==q(ask-bid))):
        return {"status":"UNDETERMINED"}
    return {"status":"OBSERVED","bank":bank,"currency":currency,"quote_kind":kind,
            "published_at_taipei":expected_time.isoformat(),"bid":str(bid),"ask":str(ask),"quoted_gap":str(ask-bid),
            "provenance":{"source_url":SOURCES[bank][1],"raw_sha256":raw_hash,"document_id":doc,"section_id":sec,"locator":loc},
            "scope":"Historical published quote and exact indicative gap, not an executable rate; no fees or eligibility inferred."}


def compare_quote_kinds(c,raw_hash,bank,currency,published_at):
    """Compare the bank's indicative spreads, never compose executable trades."""
    from fractions import Fraction
    import z3
    from core.ir import q
    cash=lookup(c,raw_hash,bank,currency,"cash",published_at)
    spot=lookup(c,raw_hash,bank,currency,"spot",published_at)
    if cash["status"]!="OBSERVED" or spot["status"]!="OBSERVED":
        return {"status":"OBSERVATION_UNAVAILABLE"}
    cp,sp=cash["provenance"],spot["provenance"]
    if cp["document_id"]!=sp["document_id"] or cp["section_id"]==sp["section_id"]:
        return {"status":"OBSERVATION_UNAVAILABLE"}
    cb,ca,sb,sa=map(Fraction,(cash["bid"],cash["ask"],spot["bid"],spot["ask"]))
    cash_gap,spot_gap=ca-cb,sa-sb
    cash_bid,cash_ask,spot_bid,spot_ask,delta=z3.Reals("cash_bid cash_ask spot_bid spot_ask cash_minus_spot_gap")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(cash_bid==q(cb),cash_ask==q(ca),spot_bid==q(sb),spot_ask==q(sa),
               delta==cash_ask-cash_bid-(spot_ask-spot_bid))
    invalid=z3.Or(cash_ask<cash_bid,spot_ask<spot_bid,delta!=q(cash_gap-spot_gap))
    if solver.check()!=z3.sat or solver.check(invalid)!=z3.unsat:
        return {"status":"UNDETERMINED"}
    return {"status":"VERIFIED_HISTORICAL_COMPARISON","bank":bank,"currency":currency,
            "published_at_taipei":cash["published_at_taipei"],"cash_gap":str(cash_gap),
            "spot_gap":str(spot_gap),"cash_minus_spot_gap":str(cash_gap-spot_gap),
            "provenance":{"source_url":cp["source_url"],"raw_sha256":raw_hash,"document_id":cp["document_id"],
                          "quote_sections":{"cash":{"section_id":cp["section_id"],"locator":cp["locator"]},
                                            "spot":{"section_id":sp["section_id"],"locator":sp["locator"]}}},
            "scope":"Same bank and publication instant, historical quoted TWD spreads per unit; excludes fees and execution."}


def compare_banks(c,left,right,currency,kind):
    """Compare two explicitly selected historical rows of the same quote kind."""
    import z3
    from fractions import Fraction as F
    from core.ir import q

    unavailable={"status":"OBSERVATION_UNAVAILABLE"}
    if left[1]==right[1]:
        return unavailable
    rows=[lookup(c,raw,bank,currency,kind,stamp) for raw,bank,stamp in (left,right)]
    if any(r["status"]!="OBSERVED" for r in rows):
        return unavailable
    ta,tb=(datetime.fromisoformat(r["published_at_taipei"]) for r in rows)
    seconds=int(abs((ta-tb).total_seconds()))
    if ta.date()!=tb.date() or seconds>MAX_QUOTE_GAP_SECONDS:
        return unavailable
    a,b=rows
    prices=[F(r[field]) for r in rows for field in ("bid","ask")]
    abid,aask,bbid,bask,ab,ba=z3.Reals("bank_a_bid bank_a_ask bank_b_bid bank_b_ask a_to_b b_to_a")
    expected=[prices[2]-prices[1],prices[0]-prices[3]]
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(*(x==q(y) for x,y in zip((abid,aask,bbid,bask),prices)),ab==bbid-aask,ba==abid-bask)
    if solver.check()!=z3.sat or solver.check(z3.Or(ab!=q(expected[0]),ba!=q(expected[1])))!=z3.unsat:
        return {"status":"UNDETERMINED"}
    return {"status":"VERIFIED_HISTORICAL_COMPARISON","currency":currency,"quote_kind":kind,
            "quote_gap_seconds":seconds,"quotes":rows,
            "directions":[{"buy_from":buy["bank"],"sell_to":sell["bank"],"quoted_difference_per_unit":str(delta)}
                          for (buy,sell),delta in zip(((a,b),(b,a)),expected)],
            "scope":"Historical public quotes only; excludes actual fees, availability, settlement and eligibility.",
            "executable_profit":False}
