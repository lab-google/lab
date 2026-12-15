"""Public source expansion: exact issuer hosts, robots, bounded documents and API catalogs.
No login, private endpoints, browser evasion, or raw pages promoted to rules.
"""
import gzip,io,json,re,time
from collections import Counter
from datetime import datetime,timezone,timedelta
from pathlib import Path
from urllib.parse import urlsplit,urljoin,urldefrag
from urllib.robotparser import RobotFileParser
import requests
from bs4 import BeautifulSoup
from core.db import source,document,section,digest,now,canonical,task

SEEDS={
 "gazette":("government","https://gazette.nat.gov.tw/"),
 "finance":("government","https://www.mof.gov.tw/"),
 "fsc":("government","https://www.fsc.gov.tw/"),
 "judgments":("judicial","https://judgment.judicial.gov.tw/FJUD/default.aspx"),
 "pcc":("procurement","https://web.pcc.gov.tw/"),
 "labor":("benefit","https://www.mol.gov.tw/"),
 "sme":("benefit","https://www.sme.gov.tw/"),
 "invoice_cloud":("invoice","https://invoice.etax.nat.gov.tw/cloudNowNumber.html"),
 "einvoice":("invoice","https://www.einvoice.nat.gov.tw/portal/ods/ODS318E/einvoice_open_data"),
 "sports_rules":("sports","https://member2.sportslottery.com.tw/zh-tw/about-us/135"),
 "twse_api":("market","https://openapi.twse.com.tw/v1/swagger.json"),
 "tpex_api":("market","https://www.tpex.org.tw/openapi/"),
 "taifex_api":("market","https://openapi.taifex.com.tw/swagger.json"),
 "mops":("market","https://mops.twse.com.tw/"),
 "ctbc":("bank","https://www.ctbcbank.com/"),
 "cathay":("bank","https://www.cathaybk.com.tw/"),
 "esun":("bank","https://www.esunbank.com.tw/"),
 "taishin":("bank","https://www.taishinbank.com.tw/"),
 "linepay":("payment","https://pay.line.me/"),
 "easycard":("payment","https://www.easycard.com.tw/"),
 "ipass":("payment","https://www.i-pass.com.tw/"),
 "openpoint":("points","https://www.openpoint.com.tw/"),
 "happygo":("points","https://www.happygocard.com.tw/"),
 "eva":("points","https://www.evaair.com/"),
 "china_airlines":("points","https://www.china-airlines.com/"),
 "pchome":("commerce","https://24h.pchome.com.tw/"),
 "momo":("commerce","https://www.momoshop.com.tw/"),
 "shopee":("commerce","https://shopee.tw/"),
 "ruten":("commerce","https://www.ruten.com.tw/"),
 "biggo":("commerce","https://biggo.com.tw/"),
 "seven":("commerce","https://www.7-11.com.tw/"),
 "family":("commerce","https://www.family.com.tw/"),
}
HOSTS={urlsplit(x[1]).hostname for x in SEEDS.values()}
AGENT="LABResearch"
RELEVANT=re.compile(r"條款|契約|約定|注意事項|費率|手續費|辦法|規則|活動|回饋|補助|公告|開放資料|成交|行情|商品規格|terms|conditions|rules|fees|campaign|regulation|openapi|swagger",re.I)
SENSITIVE=re.compile(r"login|signin|logout|cart|checkout|payment/submit|account/login|register|delete|remove|reset|password|subscribe|personal|token=|secret=|signature=|api.?key=|auth=",re.I)
def eligible(url):
    try:
        p=urlsplit(url)
        return p.scheme=="https" and p.hostname in HOSTS and p.port in (None,443) and not p.username and not p.password and not SENSITIVE.search(p.path+"?"+p.query)
    except ValueError:return False

def register(c):
    for k,(domain,url) in SEEDS.items():
        c.execute("INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?)",("public:"+k,url,domain,None,now(),"REGISTERED"))

def robots(session,url,cache):
    p=urlsplit(url);base="https://"+p.netloc
    if base not in cache:
        try:
            r=session.get(base+"/robots.txt",timeout=(5,8),allow_redirects=False,headers={"User-Agent":AGENT})
            if r.status_code==404:cache[base]=None
            elif r.status_code==200 and len(r.content)<=500000:
                parser=RobotFileParser();parser.parse(r.text.splitlines());cache[base]=parser
            else:cache[base]=False
        except requests.RequestException:cache[base]=False
    parser=cache[base]
    return parser is None or (parser is not False and parser.can_fetch(AGENT,url))

def body(session,url,cache):
    initial_host=urlsplit(url).hostname
    visited=set()
    for _ in range(5):
        if not eligible(url) or urlsplit(url).hostname!=initial_host:raise ValueError("REDIRECT_SCOPE")
        if url in visited:raise ValueError("REDIRECT_LOOP")
        visited.add(url)
        if not robots(session,url,cache):raise ValueError("ROBOTS_OR_UNAVAILABLE")
        with session.get(url,timeout=(6,20),stream=True,allow_redirects=False,headers={"User-Agent":AGENT}) as r:
            if r.status_code in (301,302,303,307,308):
                loc=r.headers.get("Location")
                if not loc:raise ValueError("REDIRECT_MISSING_LOCATION")
                url=urldefrag(urljoin(url,loc))[0]
                continue
            if r.status_code!=200:raise ValueError("HTTP_"+str(r.status_code))
            out=bytearray()
            for part in r.iter_content(65536):
                out.extend(part)
                if len(out)>12_000_000:raise ValueError("BODY_LIMIT")
            return bytes(out),r.headers.get("Content-Type","").lower(),url
    raise ValueError("REDIRECT_LIMIT")

def add_link(c,sid,domain,base,url,title):
    url=urldefrag(urljoin(base,url))[0]
    if len(url)>1800 or not eligible(url) or urlsplit(url).hostname!=urlsplit(base).hostname:return False
    if not RELEVANT.search(title+" "+urlsplit(url).path):return False
    c.execute("INSERT INTO source_links VALUES(?,?,?,?,?) ON CONFLICT(source_id,url) DO UPDATE SET last_seen=excluded.last_seen",(sid,url,title[:300],now(),now()))
    key="public:link:"+digest(url)
    c.execute("INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?)",(key,url,domain,None,now(),"REGISTERED"))
    return True

def parse(c,sid,domain,url,raw,mime,h):
    doc,new=document(c,sid,"public_snapshot",h,h,{"mime":mime,"final_url":url,"source_url":url})
    if raw[:4]==b"%PDF":
        from pypdf import PdfReader
        pdf=PdfReader(io.BytesIO(raw))
        if len(pdf.pages)>200:raise ValueError("PDF_PAGE_LIMIT")
        pages=[p.extract_text() or "" for p in pdf.pages]
        if sum(map(len,pages))<50:raise ValueError("SCANNED_OR_EMPTY_PDF")
        if new:
            for i,t in enumerate(pages,1):
                if t.strip():section(c,doc,"page:"+str(i),t)
        return {"status":"DOCUMENT_PARSED","pages":len(pages),"characters":sum(map(len,pages))}
    if "json" in mime or raw.lstrip()[:1] in (b"{",b"["):
        obj=json.loads(raw.decode("utf-8-sig"))
        if isinstance(obj,dict) and isinstance(obj.get("paths"),dict):
            links=0
            # Index GET endpoints with no required non-path parameters only.
            base=url.rsplit("/",1)[0]+"/"
            for route,methods in obj["paths"].items():
                if not isinstance(methods,dict) or "get" not in methods or "{" in route:continue
                op=methods["get"]
                if not isinstance(op,dict) or any(x.get("required") for x in methods.get("parameters",[])+op.get("parameters",[]) if isinstance(x,dict)):continue
                name=str(op.get("summary",""))+" "+str(op.get("description",""))
                # Resolve relative to declared Swagger basePath when present.
                b=urljoin(url,obj.get("basePath","/").rstrip("/")+"/") if obj.get("basePath") else base
                links+=add_link(c,sid,domain,url,urljoin(b,route.lstrip("/")),name or "openapi")
            if new:section(c,doc,"api_catalog",canonical({"paths":list(obj["paths"]),"links":links}))
            return {"status":"API_CATALOG_PARSED","paths":len(obj["paths"]),"links":links}
        rows=obj if isinstance(obj,list) else next((obj[k] for k in ("data","Data","records","results") if isinstance(obj.get(k),list)),[]) if isinstance(obj,dict) else []
        if not rows or not all(isinstance(x,dict) for x in rows):raise ValueError("UNKNOWN_JSON_SCHEMA")
        if new:
            for i,row in enumerate(rows[:2000]):section(c,doc,str(i),canonical(row))
        return {"status":"STRUCTURED_INVENTORY","rows":len(rows),"indexed_rows":min(len(rows),2000)}
    soup=BeautifulSoup(raw,"html.parser");links=0
    for a in soup.select("a[href]"):
        title=" ".join(a.stripped_strings)[:300]
        if add_link(c,sid,domain,url,a["href"],title):links+=1
        if links>=100:break
    for tag in soup.select("script,style,noscript,nav,footer"):tag.decompose()
    main=soup.select_one("main,article") or soup
    text="\n".join(main.stripped_strings)
    if len(text)<50 and links==0:raise ValueError("EMPTY_DOCUMENT")
    if new:section(c,doc,"body",text)
    return {"status":"DOCUMENT_PARSED" if len(text)>=50 else "LINKS_ONLY","characters":len(text),"links":links}

def run(c,run_id,out,limit=6):
    register(c);cache={};results=[];selected=set()
    out=Path(out)/"raw";out.mkdir(parents=True,exist_ok=True)
    rows=c.execute("SELECT id,url,domain,status,updated_at FROM sources WHERE id LIKE 'public:%' ORDER BY CASE WHEN status='REGISTERED' THEN 0 ELSE 1 END,updated_at,id").fetchall()
    for sid,url,domain,status,updated in rows:
        if len(results)>=limit:break
        if not eligible(url):continue
        host=urlsplit(url).hostname
        if host in selected:continue
        try:
            if status!="REGISTERED" and datetime.now(timezone.utc)-datetime.fromisoformat(updated)<timedelta(days=1):continue
        except ValueError:continue
        selected.add(host)
        c.execute("SAVEPOINT public_fetch")
        try:
            with requests.Session() as session:
                raw,mime,final_url=body(session,url,cache)
            h=digest(raw);(out/(h+".gz")).write_bytes(gzip.compress(raw,mtime=0))
            source(c,sid,url,domain,"FETCHED")
            r=parse(c,sid,domain,final_url,raw,mime,h);r.update(source=sid,raw_sha256=h,redirected=final_url!=url)
            c.execute("RELEASE public_fetch");results.append(r)
        except Exception as e:
            c.execute("ROLLBACK TO public_fetch");c.execute("RELEASE public_fetch")
            source(c,sid,url,domain,"FAILED")
            reason=str(e) if isinstance(e,ValueError) and re.fullmatch(r"[A-Z0-9_]+",str(e)) else type(e).__name__
            results.append({"source":sid,"status":"FAILED","reason":reason})
        time.sleep(1)
    summary={"attempted":len(results),"results":results,"registered":c.execute("SELECT count(*) FROM sources WHERE id LIKE 'public:%'").fetchone()[0],
            "scope":"bounded public sources; parsed documents or structured inventory are not complete semantic rules"}
    task(c,run_id,"public_source_expansion","INCOMPLETE",summary)
    return summary
