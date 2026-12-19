"""Daily durable ingest and bounded research. Evidence and failures are retained."""
import argparse, concurrent.futures as cf, csv, gzip, io, json, os, re, zipfile, time
from pathlib import Path
from fractions import Fraction as F
import requests
from urllib3 import exceptions as transport_errors
from core.db import *
from core.ir import Rule,solve
from core.policy import extract_from_corpus
from core.usability import audit,crop_parse
from core.fallback_sources import historical_crop
from core.deposit_source import dated_url,parse as deposit_rows,inspect as inspect_deposit
from core.rehydrate import market_rules,reload_solver_models
from core.procurement_history import URLS as PROCUREMENT_HISTORY_URLS
from core.sme_award_pairs import KEY as SME_AWARD_KEY,URL as SME_AWARD_URL,store as store_sme_awards

from core.local_ordinance import (URLS as LOCAL_ORDINANCE_URLS,GAZ as LOCAL_GAZETTE_KEY,
                                  cached_issue,store as store_local_ordinance)
from core.vat_threshold import URLS as VAT_THRESHOLD_URLS,store as store_vat_threshold
from core.catalog_versions import CatalogRejected,read_csv as catalog_csv,update as catalog_update
from core.catalog_delistings import KEY as DELIST_KEY,URL as DELIST_URL,store as store_delistings
from core.constitutional_case import KEY as CONSTITUTIONAL_CASE_KEY,URL as CONSTITUTIONAL_CASE_URL,store as store_constitutional_case
from core.kaohsiung_net_zero import URLS as KAOHSIUNG_NET_ZERO_URLS,store as store_kaohsiung_net_zero
from core.taipei_park_ordinance import URLS as TAIPEI_PARK_URLS,store as store_taipei_park
from core.ndc_rules import URLS as NDC_RULE_URLS,store as store_ndc_rules
from core.gazette_calendar import KEY as GAZETTE_KEY,URL as GAZETTE_URL,store as store_gazette
from core.agri_trace import KEY as AGRI_TRACE_KEY,URL as AGRI_TRACE_URL,store as store_agri_trace

from core.employment_amendment import URLS as EMPLOYMENT_URLS,store as store_employment_amendment

from core.payment_limit_evidence import URLS as PAYMENT_LIMIT_URLS,store as store_payment_limits

from core.gdp_release_vintages import URLS as GDP_VINTAGE_URLS,store as store_gdp_vintages

from core.interbank_close_evidence import URLS as INTERBANK_CLOSE_URLS,store as store_interbank_close

OUT=Path("out")
RAW=OUT/"raw"
MAX=160_000_000
URLS={
 "law":"https://law.moj.gov.tw/api/ch/law/json",
 "order":"https://law.moj.gov.tw/api/ch/order/json",
 "government":"https://data.gov.tw/datasets/export/csv",
 "stock":"https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
 "stock_company":"https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
 "invoice":"https://invoice.etax.nat.gov.tw/",
 "lottery":"https://lotto.ctbcbank.com/result_all.htm",
 "sports":"https://www.sportslottery.com.tw/",
 "bank":"https://www.rakuten-bank.com.tw/portal/campaign/overview",
 "bank_richart":"https://richart.tw/TSDIB_RichartWeb/discount/discount-details?discount=399",
 "commodity":"https://data.moa.gov.tw/Service/OpenData/FromM/FarmTransData.aspx?IsTransData=1&UnitId=037",
 "points_terms":"https://www.openpoint.com.tw/cdn/point_notice.html",
 "payment_law":"https://law.fsc.gov.tw/LawContent.aspx?id=GL001543",
 "credit_law":"https://law.fsc.gov.tw/LawContent.aspx?id=FL006433",
 "futures_day":"https://openapi.taifex.com.tw/v1/DailyMarketReportFut",
 "options_day":"https://openapi.taifex.com.tw/v1/DailyMarketReportOpt",
 "credit_notice":"https://event.esunbank.com.tw/credit/notice/index.html",
 "bank_deposit":"https://rate.bot.com.tw/twd?Lang=zh-TW",
 "bank_deposit_en":"https://rate.bot.com.tw/twd?Lang=en-US",
 "bank_deposit_dated":dated_url(),
 "bank_deposit_cbc":"https://www.cbc.gov.tw/public/data/OpenData/Rate.csv",
 "procurement_sme":"https://pms.sme.gov.tw/PMSApi/v2/ODT/OPN",
 "commodity_historical":"https://trionnemesis.github.io/tw-agri-copilot/taipei/index.html",
 "commodity_page":"https://data.moa.gov.tw/open_search.aspx?id=037",
 "commodity_csv":"https://data.moa.gov.tw/Service/OpenData/FromM/FarmTransData.aspx?FOTT=CSV&IsTransData=1&UnitId=037",
}
from core.moe_enrolment_archive import URLS as MOE_ENROLMENT_URLS, store as store_moe_enrolment
URLS.update(MOE_ENROLMENT_URLS)
from core.post_letter_archive import URLS as POST_LETTER_URLS, store as store_post_letter
URLS.update(POST_LETTER_URLS)
from core.taipower_net_archive import SOURCE as TAIPOWER_KEY, URL as TAIPOWER_URL, store as store_taipower
URLS[TAIPOWER_KEY]=TAIPOWER_URL
from core.taipei_water_archive import URLS as TAIPEI_WATER_URLS, store as store_taipei_water
URLS.update(TAIPEI_WATER_URLS)
from core.cpc_retail_prices import URLS as CPC_PRICE_URLS, DATA as CPC_PRICE_DATA, store as store_cpc_prices
URLS.update(CPC_PRICE_URLS)
from core.dgpa_calendar import URLS as DGPA_CALENDAR_URLS, PLAIN as DGPA_PLAIN, DATED as DGPA_DATED, store as store_dgpa_calendar
URLS.update(DGPA_CALENDAR_URLS)
from core.moa_disaster_archive import URLS as MOA_DISASTER_URLS, store as store_moa_disaster
URLS.update(MOA_DISASTER_URLS)
from core.voucher_archive import URLS as VOUCHER_URLS, store as store_voucher
URLS.update(VOUCHER_URLS)
from core.occupational_wage_bands import (
    CSV as OCCUPATIONAL_CSV, JSON as OCCUPATIONAL_JSON, URLS as OCCUPATIONAL_URLS, store as store_occupational,
)
URLS.update(OCCUPATIONAL_URLS)
from core.invoice_draw import DRAW_URLS,store as store_invoice_draw
URLS.update(DRAW_URLS)
from core.invoice_cloud import KEY as CLOUD_MILLION_KEY,URL as CLOUD_MILLION_URL,store as store_cloud_million
URLS[CLOUD_MILLION_KEY]=CLOUD_MILLION_URL
URLS[AGRI_TRACE_KEY]=AGRI_TRACE_URL
URLS[GAZETTE_KEY]=GAZETTE_URL
URLS.update(NDC_RULE_URLS)
URLS.update(EMPLOYMENT_URLS)
URLS.update(PAYMENT_LIMIT_URLS)
URLS.update(GDP_VINTAGE_URLS)
URLS.update(INTERBANK_CLOSE_URLS)
URLS.update(TAIPEI_PARK_URLS)
URLS.update(KAOHSIUNG_NET_ZERO_URLS)
URLS[CONSTITUTIONAL_CASE_KEY]=CONSTITUTIONAL_CASE_URL
URLS[DELIST_KEY]=DELIST_URL
URLS.update(LOCAL_ORDINANCE_URLS)
URLS.update(VAT_THRESHOLD_URLS)
URLS.update(PROCUREMENT_HISTORY_URLS)
URLS[SME_AWARD_KEY]=SME_AWARD_URL
from core.taifex_public_costs import URLS as TAIFEX_COST_URLS
URLS.update(TAIFEX_COST_URLS)
from core.taifex_contract_links import KEY as TAIFEX_CODE_KEY,URL as TAIFEX_CODE_URL,store as store_taifex_codes
URLS[TAIFEX_CODE_KEY]=TAIFEX_CODE_URL

def fetch_once(url):
    with requests.get(url,stream=True,timeout=(10,45),headers={"User-Agent":"LAB public data research/1.0"}) as r:
        r.raise_for_status();buf=bytearray()
        for b in r.iter_content(65536):
            buf.extend(b)
            if len(buf)>MAX:raise ValueError("response limit")
    raw=bytes(buf);h=digest(raw);RAW.mkdir(parents=True,exist_ok=True)
    (RAW/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
    return raw,h

def fetch(url):
    # Retry transient server/network failures only. Never retry access refusal.
    for attempt in range(3):
        try:return fetch_once(url)
        except requests.HTTPError as e:
            code=e.response.status_code if e.response is not None else None
            if code not in (429,500,502,503,504) or attempt==2:raise
            wait=e.response.headers.get("Retry-After","")
            if wait and not wait.isdigit():raise
            delay=max(2**attempt,int(wait or 0))
            if delay>30:raise
            time.sleep(delay)
        except requests.exceptions.SSLError:
            # Certificate errors are not repaired by retrying or relaxing verification.
            raise
        except (requests.ConnectTimeout,requests.ReadTimeout,requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError):
            if attempt==2:raise
            time.sleep(2**attempt)
    raise RuntimeError("unreachable")

def transport_reason(exc):
    # Requests may wrap urllib3's read timeout in ConnectionError after
    # headers arrive. Classify exception types only; never publish messages.
    kinds=(
        ("TLS_ERROR",(requests.exceptions.SSLError,transport_errors.SSLError)),
        ("READ_TIMEOUT",(requests.ReadTimeout,transport_errors.ReadTimeoutError)),
        ("CONNECTION_ESTABLISHMENT_FAILED",(transport_errors.NewConnectionError,)),
        ("CONNECT_TIMEOUT",(requests.ConnectTimeout,transport_errors.ConnectTimeoutError)),
        ("RESPONSE_INTERRUPTED",(requests.exceptions.ChunkedEncodingError,transport_errors.ProtocolError)),
    )
    seen=set();stack=[exc];chain=[]
    while stack and len(chain)<12:
        error=stack.pop()
        if not isinstance(error,BaseException) or id(error) in seen:continue
        seen.add(id(error));chain.append(error)
        stack.extend((error.__cause__,error.__context__,getattr(error,"reason",None),*error.args[:4]))
    for reason,classes in kinds:
        if any(isinstance(item,classes) for item in chain):return reason
    return "CONNECTION_FAILURE" if isinstance(exc,requests.ConnectionError) else None

def failure_info(exc):
    out={"error":type(exc).__name__}
    transport=transport_reason(exc)
    if transport:out["transport_reason"]=transport
    response=getattr(exc,"response",None)
    if response is not None:out["http_status"]=response.status_code
    if isinstance(exc,CatalogRejected):
        out["parser_reason"]=str(exc)
        if exc.coverage is not None:out["catalog_coverage"]=exc.coverage
    if isinstance(exc,ValueError):
        # Only parser errors with an explicitly known public-facing message.
        if str(exc) in {"no quote date","no deposit rows","conflicting rates","invalid rate","unknown observation schema","insufficient text","unknown law schema","official law snapshot coverage dropped sharply","official law article coverage dropped sharply","invalid article list","invalid law abandonment note","unexpected archive","invalid gazette XML","unknown gazette schema","unknown local ordinance inventory","unknown Taoyuan gazette PDF","historical gazette checksum mismatch","unverified VAT order"}:
            out["parser_reason"]=str(exc)
    return out

def decode_json(raw):
    if raw[:2]==b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos=[i for i in z.infolist() if i.filename.lower().endswith(".json") and i.file_size<=300_000_000]
            if len(infos)!=1:raise ValueError("unexpected archive")
            raw=z.read(infos[0])
    return json.loads(raw.decode("utf-8-sig"))

def laws(c,kind,raw,h):
    from core.corpus_reconciliation import source_listing_status
    obj=decode_json(raw);rows=obj if isinstance(obj,list) else obj.get("Laws",obj.get("laws",[]))
    if not isinstance(rows,list) or not rows:raise ValueError("unknown law schema")
    # The API returns a complete catalogue, not a page. A syntactically valid
    # partial response is not evidence that most previously listed laws vanished.
    identities={}
    for law in rows:
        name=law.get("LawName")
        code=law.get("LawPCode") or law.get("PCode") or law.get("LawURL")
        if not name or not code:raise ValueError("law without identifier")
        key=digest([kind,code])
        if key in identities:raise ValueError("duplicate law")
        identities[key]=law
    previous={r[0] for r in c.execute(
        "SELECT id FROM laws WHERE kind=? AND status='LISTED'",(kind,))}
    if len(previous)>=20 and 10*len(previous.intersection(identities))<9*len(previous):
        raise ValueError("official law snapshot coverage dropped sharply")
    # A full identity catalogue can still contain truncated article bodies.
    # Check before writing any new version. A changed official modification date
    # may legitimately reduce articles; absent bodies are never assumed repeal.
    previous_articles={lid:(json.loads(meta).get("source_modified"),n)
        for lid,meta,n in c.execute("""
        SELECT l.id,d.metadata,count(a.id) FROM laws l
        JOIN documents d ON d.id=l.latest_document_id
        LEFT JOIN law_articles a ON a.document_id=d.id
        WHERE l.kind=? AND l.status='LISTED' GROUP BY l.id,d.id
        """,(kind,))}
    listing={lid:source_listing_status(law) for lid,law in identities.items()}
    for lid,law in identities.items():
        arr=law.get("LawArticles")
        if arr is None:arr=[]
        if not isinstance(arr,list) or any(not isinstance(item,dict) or
                (item.get("ArticleContent") is not None and not isinstance(item.get("ArticleContent"),str))
                for item in arr):
            raise ValueError("invalid article list")
        n=sum(bool((item.get("ArticleContent") or "").strip()) for item in arr)
        old_date,old_n=previous_articles.get(lid,(None,0))
        new_date=law.get("LawModifiedDate")
        if listing[lid]=="LISTED" and old_n and (
            n==0 or (old_date and old_date==new_date and old_n>=10 and 10*n<9*old_n)):
            raise ValueError("official law article coverage dropped sharply")
    articles=changed=empty=0
    for id,law in identities.items():
        name=law.get("LawName");url=law.get("LawURL")
        doc,new=document(c,kind,id,law,h,{"law_name":name,"source_url":url,"source_modified":law.get("LawModifiedDate")})
        status=listing[id]
        c.execute("INSERT INTO laws VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,url=excluded.url,latest_document_id=excluded.latest_document_id,last_seen=excluded.last_seen,status=excluded.status",(id,kind,name,url or URLS[kind],doc,now(),status))
        arr=law.get("LawArticles") or []
        if not isinstance(arr,list):raise ValueError("invalid article list")
        for j,a in enumerate(arr):
            t=a.get("ArticleContent") or "";no=str(a.get("ArticleNo") or j)
            if not t:empty+=1;continue
            articles+=1
            if new:
                sid=section(c,doc,f"{j}:{no}",t)
                c.execute("INSERT INTO law_articles VALUES(?,?,?,?,?)",(digest([doc,j]),id,doc,no,sid))
        changed+=new
    # Missing is not proof of repeal. Preserve the previous version and flag.
    for (id,) in c.execute("SELECT id FROM laws WHERE kind=?",(kind,)).fetchall():
        if id not in identities:c.execute("UPDATE laws SET status='NOT_SEEN' WHERE id=?",(id,))
    return {"status":"IMPORTED","laws":len(rows),"articles":articles,"empty_sections":empty,"new_versions":changed,"raw_sha256":h,"semantic_rules":0}

def index(c,key,raw,h):
    if key==TAIFEX_CODE_KEY:return store_taifex_codes(c,raw,h)
    if key in DRAW_URLS:return store_invoice_draw(c,raw,h,key)
    if key==CLOUD_MILLION_KEY:return store_cloud_million(c,raw,h,fetch)
    if key=="government":
        rows=catalog_csv(raw,h)
        version_report=catalog_update(c,rows,h)
        doc,new=document(c,key,"catalog",h,h,{"rows":len(rows),"source_url":URLS[key]})
        if new:section(c,doc,"catalog_summary",canonical({"rows":len(rows),"datasets":version_report["datasets"]}))
        links=0
        for row in rows:
            title=next((v for k,v in row.items() if k and ("名稱" in k or "name" in k.lower())),None)
            for v in row.values():
                if not isinstance(v,str):continue
                for url in re.findall(r"https?://[^\s,;\"<>]+",v):
                    c.execute("INSERT INTO source_links VALUES(?,?,?,?,?) ON CONFLICT(source_id,url) DO UPDATE SET last_seen=excluded.last_seen",(key,url,title,now(),now()));links+=1
        return {"status":"INDEXED","rows":len(rows),"links_observed":links,"new_version":new,"raw_sha256":h,"dataset_versions":version_report}
    if key=="lottery":
        from core.lottery import parse
        from core.lottery_pool import store as store_lottery_pool
        result=parse(raw);doc,new=document(c,key,"draws",h,h,{"status":result["status"],"source_url":URLS[key]})
        if new:
            for item in result["observations"]:section(c,doc,item["game"]+":"+item["issue"],canonical(item))
        return dict(result,raw_sha256=h,semantic_rules=0,pool_rows=store_lottery_pool(c,raw,h))
    if key in LOCAL_ORDINANCE_URLS:return store_local_ordinance(c,key,raw,h)
    if key in VAT_THRESHOLD_URLS:return store_vat_threshold(c,key,raw,h)
    if key==GAZETTE_KEY:return store_gazette(c,raw,h)
    if key in MOE_ENROLMENT_URLS:return store_moe_enrolment(c,key,raw,h)
    if key in POST_LETTER_URLS:return store_post_letter(c,key,raw,h)
    if key==TAIPOWER_KEY:return store_taipower(c,raw,h)
    if key in TAIPEI_WATER_URLS:return store_taipei_water(c,key,raw,h)
    if key in CPC_PRICE_URLS:return store_cpc_prices(c,key,raw,h)
    if key in DGPA_CALENDAR_URLS:return store_dgpa_calendar(c,key,raw,h)
    if key in MOA_DISASTER_URLS:return store_moa_disaster(c,key,raw,h)
    if key in VOUCHER_URLS:return store_voucher(c,key,raw,h)
    if key in OCCUPATIONAL_URLS:return store_occupational(c,key,raw,h)
    if key in EMPLOYMENT_URLS:return store_employment_amendment(c,key,raw,h)
    if key in PAYMENT_LIMIT_URLS:return store_payment_limits(c,key,raw,h)
    if key in GDP_VINTAGE_URLS:return store_gdp_vintages(c,key,raw,h)
    if key in INTERBANK_CLOSE_URLS:return store_interbank_close(c,key,raw,h)
    if key in NDC_RULE_URLS:return store_ndc_rules(c,key,raw,h)
    if key in TAIPEI_PARK_URLS:return store_taipei_park(c,key,raw,h)
    if key in KAOHSIUNG_NET_ZERO_URLS:return store_kaohsiung_net_zero(c,key,raw,h)
    if key==CONSTITUTIONAL_CASE_KEY:return store_constitutional_case(c,raw,h)
    if key==DELIST_KEY:return store_delistings(c,raw,h)
    if key==AGRI_TRACE_KEY:
        if digest(raw)!=h:raise ValueError("agriculture trace raw identity mismatch")
        return store_agri_trace(c,decode_json(raw),h)
    if key==SME_AWARD_KEY:return store_sme_awards(c,raw,h)
    if key in PROCUREMENT_HISTORY_URLS:
        from core.procurement_history import parse,CATALOG,archive_version
        rows=parse(raw,key)
        schema=archive_version(key)
        version=[schema,h,rows]
        if digest(raw)!=h:raise ValueError("procurement snapshot raw identity mismatch")
        doc,new=document(c,key,"snapshot",version,h,{"rows":len(rows),"catalog":CATALOG[key],"source_url":URLS[key],"locator_version":schema})
        if new:
            for row in rows:section(c,doc,row["source_locator"],canonical(row))
        return {"status":"OBSERVED","rows":len(rows),"raw_sha256":h,"semantic_rules":0}
    if key in ("stock","stock_company","commodity","commodity_csv","commodity_page","commodity_historical","bank_deposit","bank_deposit_en","bank_deposit_dated","bank_deposit_cbc","procurement_sme","futures_day","options_day",*TAIFEX_COST_URLS):
        if key=="commodity_historical":
            rows=historical_crop(raw)
        elif key in ("bank_deposit","bank_deposit_en","bank_deposit_dated"):
            rows=deposit_rows(raw)
        elif key=="bank_deposit_cbc":
            from core.official_finance import parse
            rows=parse(raw,include_terms=True)
        elif key=="procurement_sme":
            if digest(raw)!=h:raise ValueError("SME raw snapshot identity mismatch")
            from core.official_procurement import ARCHIVE_VERSION,parse as parse_sme_notices
            rows=parse_sme_notices(raw)
        elif key=="commodity_page":
            rows=crop_parse(raw)
        elif key=="commodity_csv":
            rows=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
            if not rows or "作物代號" not in rows[0]:raise ValueError("unknown crop CSV schema")
        else:
            obj=decode_json(raw);rows=obj if isinstance(obj,list) else obj.get("Data",obj.get("data",[]))
        if not isinstance(rows,list) or not rows:raise ValueError("unknown observation schema")
        metadata={"rows":len(rows),"source_url":URLS[key]}
        if key in ("bank_deposit_cbc","procurement_sme"):
            # These stable official URLs directly serve the indexed snapshot, not a directory.
            metadata["source_url"]=URLS[key]
        # Preserve older raw observations; re-index the same bytes once for the new schema.
        if key=="bank_deposit_cbc":
            from core.official_finance import locator,snapshot_version
            metadata["locator_scheme"]="csv-physical-lines-and-rate-mode-v1"
        version=snapshot_version(h,rows) if key=="bank_deposit_cbc" else h
        if key=="procurement_sme":version=[ARCHIVE_VERSION,h,rows]
        if key in TAIFEX_COST_URLS:
            from core.taifex_public_costs import archive_payload as schedule_archive_payload
            if digest(raw)!=h or not all(isinstance(row,dict) for row in rows):
                raise ValueError("TAIFEX schedule raw identity or schema mismatch")
            version=schedule_archive_payload(key,h,rows)
        if key in ("stock","stock_company"):
            from core.twse_observations import archive_payload
            if digest(raw)!=h:raise ValueError("TWSE snapshot raw identity mismatch")
            version=archive_payload(key,h,rows)
        if key in ("bank_deposit","bank_deposit_en","bank_deposit_dated"):
            from core.deposit_source import archive_payload as deposit_archive_payload
            if digest(raw)!=h:raise ValueError("BOT deposit archive raw identity mismatch")
            version=deposit_archive_payload(key,h,rows)
        if key=="bank_deposit_cbc" and digest(raw)!=h:
            raise ValueError("CBC deposit archive raw identity mismatch")
        if key in ("futures_day","options_day"):
            from core.taifex_observations import archive_payload
            if digest(raw)!=h or not all(isinstance(r,dict) for r in rows):
                raise ValueError("TAIFEX snapshot raw or record identity mismatch")
            version=archive_payload(key,h,rows)
        doc,new=document(c,key,"snapshot",version,h,metadata)
        if new:
            for i,row in enumerate(rows):
                label=locator(row) if key=="bank_deposit_cbc" else str(i)
                section(c,doc,label,canonical(row))
        result={"status":"OBSERVED","rows":len(rows),"raw_sha256":h,"semantic_rules":0}
        if key in TAIFEX_COST_URLS or key in ("procurement_sme","bank_deposit","bank_deposit_en","bank_deposit_dated","bank_deposit_cbc","stock","stock_company","futures_day","options_day"):result["document_id"]=doc
        return result
    from bs4 import BeautifulSoup
    soup=BeautifulSoup(raw,"html.parser");t=" ".join(soup.stripped_strings)
    if len(t)<50:raise ValueError("insufficient text")
    doc,new=document(c,key,"entry",h,h,{"title":soup.title.get_text(strip=True) if soup.title else None,"source_url":URLS[key]})
    if new:section(c,doc,"body",t)
    return {"status":"FETCHED_ENTRY_ONLY","characters":len(t),"raw_sha256":h,"semantic_rules":0}

def market(c,run):
    import market as m
    report={};all_rules=[]
    for venue in ("max","bitopro"):
        sid="market:"+venue
        source(c,sid,m.M if venue=="max" else m.B,"market")
        try:
            cm,rows=m.catalog(venue)
            if not rows:raise ValueError("no catalog")
            fm,fee=m.fee_source(venue)
            wm,withdrawal,withdraw_min=m.withdrawal_source(venue)
            # Bounded public sample; no claim of full market coverage or execution.
            # Select via existing structural reachability rather than hardcoded symbols.
            found,multi,cut=m.structural_markets(rows)
            selected=sorted([r for r in rows if r["market"] in found],key=lambda r:(r["market"] not in multi,r["market"]))[:12]
            books=[]
            for row in selected:
                bm,b=m.book(row)
                if b is None:continue
                books.append(b)
                import time;time.sleep(.25)
            rules=[];book_sources=[];entity=venue
            c.execute("INSERT OR IGNORE INTO entities VALUES(?,?,?,?)",(entity,"market",venue,"{}"))
            for b in books:
                doc,new=document(c,sid,b["market"],b,b["evidence"],{"snapshot":b["time"]})
                text=canonical(b)
                sec=section(c,doc,"book",text) if new else c.execute("SELECT id FROM document_sections WHERE document_id=? AND locator=\'book\'",(doc,)).fetchone()
                if isinstance(sec,tuple):sec=sec[0]
                if sec is None:sec=section(c,doc,"book",text)
                ev=evidence(c,doc,"best bid and ask",text,sec)
                book_sources.append((b,doc,ev))
                for side,src,dst,rate,cap in (
                    ("sell",b["base"],b["quote"],b["bid"][0],b["bid"][1]),
                    ("buy",b["quote"],b["base"],1/b["ask"][0],b["ask"][0]*b["ask"][1])):
                    src=venue+":"+src;dst=venue+":"+dst
                    for a in (src,dst):c.execute("INSERT OR IGNORE INTO resources VALUES(?,?,?,?)",(a,entity,a.split(":")[-1],"{}"))
                    pid=digest([doc,side])
                    c.execute("INSERT OR IGNORE INTO market_prices VALUES(?,?,?,?,?,?)",(pid,src,ev,str(b["time"]),str(rate),side))
                    c.execute("INSERT OR IGNORE INTO market_depth VALUES(?,?,?)",(pid,pid,str(cap)))
                    # Fee, legal eligibility, settlement, rounding, and cash withdrawal unverified:
                    # gross observation only, not an executable or strict rule.
                    rid=digest([doc,side]);minimum=min(cap,F(1,100000000))
                    rule=Rule(rid,{src:F(1)},{dst:rate},minimum,cap,1,ev,"UNKNOWN",False)
                    if not c.execute("SELECT 1 FROM rules WHERE id=?",(rid,)).fetchone():
                        c.execute("UPDATE rules SET system_to=? WHERE source_id=? AND system_to IS NULL AND kind=? AND id IN (SELECT rules.id FROM rules JOIN evidence ON rules.evidence_id=evidence.id JOIN documents ON evidence.document_id=documents.id WHERE documents.external_id=? )",(now(),sid,side,b["market"]))
                        c.execute("INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,?,?)",(rid,sid,ev,side,canonical(rule.__dict__),"UNKNOWN",now(),None,None,None))
                        c.execute("INSERT INTO rule_conditions(rule_id,predicate,status) VALUES(?,?,?)",(rid,"real_world_eligibility_and_costs","UNKNOWN"))
                        for role,a,v in (("INPUT",src,1),("OUTPUT",dst,rate)):
                            c.execute("INSERT INTO rule_effects(rule_id,resource_id,role,amount) VALUES(?,?,?,?)",(rid,a,role,str(v)))
                        c.execute("INSERT INTO rule_restrictions(rule_id,kind,value) VALUES(?,?,?)",(rid,"snapshot_capacity",str(cap)))
                    rules.append(rule)
            # Solve from persisted rows, not directly from parser objects.
            ids=[r.id for r in rules]
            rules=market_rules(c,ids)
            all_rules.extend(rules)
            cash=venue+":TWD"
            checks=[]
            for strict in (True,False):
                result=solve(rules,{cash:10000},cash,steps=4,strict=strict)
                model=result.pop("model","")
                c.execute("INSERT INTO solver_results VALUES(?,?,?,?,?)",(digest([run,venue,strict]),run,result["status"],model,canonical(result)))
                if result["status"]=="SAT":
                    oid=digest([run,venue,strict,"candidate"])
                    c.execute("INSERT INTO opportunities VALUES(?,?,?,?,?,?)",(oid,run,"CONDITIONAL","10000",result["net"],canonical(result)))
                    for i,(rid,amount) in enumerate(result["trace"]):c.execute("INSERT INTO opportunity_steps(opportunity_id,step,rule_id,details) VALUES(?,?,?,?)",(oid,i,rid,canonical({"amount":amount})))
                checks.append({k:v for k,v in result.items() if k!="trace"})
            from core.crypto_actions import compile_books
            fee_actions=compile_books(c,venue,book_sources,fee,fm,wm)
            report[venue]={"fee_actions":fee_actions,"withdrawal_fee":str(withdrawal) if withdrawal is not None else None,"withdrawal_min":str(withdraw_min) if withdraw_min is not None else None,"catalog":len(rows),"sample":len(selected),"books":len(books),"rules":len(rules),"stored_rules_loaded":len(rules),"current_rule_ids":[r.id for r in rules],"fee_observed":str(fee) if fee is not None else None,"coverage_truncated":cut or len(found)>len(selected),"checks":checks}
            c.commit()
        except Exception as e:
            c.rollback();report[venue]={"status":"FAILED","error":type(e).__name__}
    return report

def main():
    p=argparse.ArgumentParser();p.add_argument("--db",default="state/lab.sqlite");a=p.parse_args()
    OUT.mkdir(exist_ok=True);run=os.environ.get("GITHUB_RUN_ID","local")+"-"+os.environ.get("GITHUB_RUN_ATTEMPT","1")
    c=connect(a.db);before=counts(c);report={}
    from core.changes import snapshot,finish,coverage as semantic_coverage
    observed_before=snapshot(c)
    if (OUT/"operations_report.json").exists():
        report["operations"]=json.loads((OUT/"operations_report.json").read_text(encoding="utf-8"))
    if (OUT/"semantic_import_report.json").exists():
        report["semantic_batch_import"]=json.loads((OUT/"semantic_import_report.json").read_text(encoding="utf-8"))
    prior_issue=cached_issue(c)
    if prior_issue:
        report[LOCAL_GAZETTE_KEY]=prior_issue
        with c:task(c,run,LOCAL_GAZETTE_KEY,prior_issue["status"],prior_issue)
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        jobs={key:pool.submit(fetch,url) for key,url in URLS.items() if key not in report}
        for key,job in jobs.items():
            raw=h=None
            try:
                raw,h=job.result()
                with c:
                    source(c,key,URLS[key],key,license="OGDL-1.0" if key in ("law","order","government","bank_deposit_cbc","procurement_sme",SME_AWARD_KEY,AGRI_TRACE_KEY,GAZETTE_KEY,DELIST_KEY,TAIPOWER_KEY,CPC_PRICE_DATA,DGPA_PLAIN,DGPA_DATED,OCCUPATIONAL_JSON,OCCUPATIONAL_CSV,*MOE_ENROLMENT_URLS,*MOA_DISASTER_URLS,*NDC_RULE_URLS) else None)
                    result=laws(c,key,raw,h) if key in ("law","order") else index(c,key,raw,h)
                    task(c,run,key,result["status"],result)
                report[key]=result
            except Exception as e:
                info=failure_info(e)
                if h is not None:info["raw_sha256"]=h
                if raw is not None and key.startswith("bank_deposit"):
                    info["response_diagnostic"]=inspect_deposit(raw)
                with c:
                    source(c,key,URLS[key],key,"FAILED");task(c,run,key,"FAILED",info)
                report[key]={"status":"FAILED",**info}
    with c:
        from core.corpus_reconciliation import from_archive
        report["corpus_reconciliation"]=from_archive(c,run,report,RAW)
        report["policy"]=extract_from_corpus(c,run)
    from core.action_store import init as init_action_store
    init_action_store(c)
    report["markets"]=market(c,run)
    with c:
        from core.commerce import collect as commerce_collect
        report["commerce"]=commerce_collect(c,run,fetch)
        report["z3_input_audit"]=audit(c,run,report)
        from core.employment_amendment import audit as employment_audit
        from core.usability import record
        report["employment_amendment_diagnostic"]=employment_audit(c,run,report,RAW,record)
        from core.payment_limit_evidence import audit as payment_limit_audit
        report["fsc_payment_limit_diagnostic"]=payment_limit_audit(c,run,report,RAW,record)
        from core.payment_remittance import audit as remittance_audit
        report["fsc_remittance_diagnostic"]=remittance_audit(c,run,report,RAW,record)
        from core.lottery_pool import audit as lottery_pool_audit
        report["lottery_pool_diagnostic"]=lottery_pool_audit(c,run,report.get("lottery",{}),RAW,record)
        from core.moe_enrolment_archive import audit as moe_enrolment_audit
        report["moe_enrolment_archive"]=moe_enrolment_audit(c,run,report,RAW,record)
        from core.post_letter_archive import audit as post_letter_audit
        report["post_domestic_archived_letter"]=post_letter_audit(c,run,report,RAW,record)
        from core.taipower_net_archive import audit as taipower_audit
        report["taipower_archived_category"]=taipower_audit(c,run,report.get(TAIPOWER_KEY,{}),RAW,record)
        from core.taipei_water_archive import audit as taipei_water_audit
        report["taipei_water_historical_usage"]=taipei_water_audit(c,run,report,RAW,record)
        from core.cpc_retail_prices import audit as cpc_prices_audit
        report["cpc_archived_retail_prices"]=cpc_prices_audit(c,run,report,RAW,record)
        from core.dgpa_calendar import audit as dgpa_calendar_audit
        report["dgpa_calendar_diagnostic"]=dgpa_calendar_audit(c,run,report,RAW,record)
        from core.moa_disaster_archive import audit as moa_disaster_audit
        report["moa_archived_disaster_totals"]=moa_disaster_audit(c,run,report,RAW,record)
        from core.voucher_archive import audit as voucher_audit
        report["voucher_archive"]=voucher_audit(c,run,report,RAW,record)
        from core.occupational_wage_bands import audit as occupational_audit
        report["occupational_wage_bands"]=occupational_audit(c,run,report,RAW,record)
        from core.gdp_release_vintages import audit as gdp_release_audit
        report["dgbas_gdp_vintage_diagnostic"]=gdp_release_audit(c,run,report,RAW,record)
        from core.interbank_close_evidence import audit as interbank_close_audit
        report["cbc_interbank_close_reference"]=interbank_close_audit(c,run,report,RAW,record)
        from core.procurement_period_clauses import audit as procurement_period_audit
        report["procurement_period_clauses"]=procurement_period_audit(c,run,report,RAW,record)
    from core.action_store import run_planner
    from core.references import scan as scan_references
    with c:
        report["statute_references"]=scan_references(c,run)
        from core.discovery import discover,coverage,fetch_discovered
        report["source_discovery"]=discover(c,run)
        report["discovered_fetch"]=fetch_discovered(c,run,OUT)
        from core.public_sources import run as public_sources
        report["public_source_expansion"]=public_sources(c,run,OUT)
        report["source_coverage"]=coverage(c,run)
    from core.semantic_queue import run as semantic_run
    report["semantic_extraction"]=semantic_run(c,run,record,max(0,min(8,int(os.environ.get("LAB_SEMANTIC_LIMIT","0")))))
    from core.action_proposals import compile_pending
    from core.evidence_search import run as gap_research
    with c:
        report["evidence_gap_research"]=gap_research(c,run,report["z3_input_audit"])
        report["action_proposals"]=compile_pending(c)
        from core.references import link_rules
        report["statutory_rule_links"]=link_rules(c,run)
        report["z3_input_audit"]["semantic_action_ids"]=report["action_proposals"]["action_ids"]
        report["temporal_planner"]=run_planner(c,run,report["markets"],report["z3_input_audit"])
    with c:
        report["changes"]=finish(c,run,observed_before)
        report["semantic_coverage"]=semantic_coverage(c)
    check(c);c.commit()
    report["stored_models_reload"]=reload_solver_models(c,run)
    from core.decision_replay import audit as replay_decisions
    report["decision_replay"]=replay_decisions(c,run)
    from core.provenance_audit import audit as audit_document_provenance
    report["document_provenance"]=audit_document_provenance(c)
    from core.daily_report import write as write_daily
    report["daily_research"]=write_daily(c,run,report,OUT)
    from core.opportunity_verifier import summary as opportunity_summary
    verification=opportunity_summary(c,run)
    result={"run":run,"commit":os.environ.get("GITHUB_SHA","LOCAL_UNKNOWN"),"sources":report,"before":before,"after":counts(c),"confirmed_profit_count":verification["confirmed_profit_count"],"opportunity_verification":verification,"integrity":"ok","limitations":["law corpus indexed; only explicitly tested partial statutory predicates compiled","entry pages are not complete rules","market sample is gross conditional analysis, not bank cash","no complete cross-domain or legal validation"]}
    c.close()
    (OUT/"database_report.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    # A completed, integrity-checked snapshot must survive a source outage.
    # The separate post-publication acceptance step still fails on missing data.
    from core.run_acceptance import summarize
    print("DATABASE_RESULT "+canonical(summarize(result)),flush=True)
if __name__=="__main__":main()
