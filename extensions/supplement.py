"""Read-only research of published payout, commodity spreads and explicit legal predicates."""
import concurrent.futures as cf
import gzip, hashlib, io, json, re, zipfile
from collections import defaultdict, Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup
import z3

OUT=Path("out")
def fetch(url):
    with requests.get(url,timeout=(8,30),stream=True,headers={"User-Agent":"LAB public data research/0.5"}) as response:
        response.raise_for_status()
        raw=bytearray()
        for block in response.iter_content(65536):
            raw.extend(block)
            if len(raw)>160_000_000:raise ValueError("size limit")
    raw=bytes(raw);h=hashlib.sha256(raw).hexdigest()
    p=OUT/"raw"/(h+".gz");p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(gzip.compress(raw,mtime=0))
    return raw,{"url":url,"sha256":h,"bytes":len(raw)}
def number(s):
    s=str(s).replace(",","").strip()
    return Decimal(s)
def lottery():
    raw,meta=fetch("https://lotto.ctbcbank.com/result_all.htm")
    soup=BeautifulSoup(raw,"html.parser")
    text=" ".join(soup.stripped_strings)
    # Isolate each game by its explicit game and issue labels; not allocated jackpot pools.
    parts=re.split(r"遊\s*戲\s*",text)
    rows=[]
    for part in parts:
        m=re.match(r"\s*(.*?)\s*期\s*別\s*第\s*(\d+)\s*期",part,re.S)
        if not m:continue
        name,issue=m.groups()
        sales=re.search(r"本期銷售總額\s*新臺幣\s*([\d,]+)",part)
        if not sales:continue
        # Actual table rows, using header order to distinguish prize/count columns.
        for table in soup.find_all("table"):
            trs=[[c.get_text(" ",strip=True) for c in tr.find_all(["td","th"],recursive=False)] for tr in table.find_all("tr")]
            if not trs:continue
            # Game title and issue must be in same enclosing table to prevent mismatching.
            table_text=table.get_text(" ",strip=True)
            if issue not in table_text or name not in table_text:continue
            # Actual payout calculation from table rows with explicit tier labels.
            total=0;tiers=[]
            for tr in trs:
                if len(tr)<4 or not re.fullmatch(r"頭獎|貳獎|參獎|肆獎|伍獎|陸獎|柒獎|捌獎|玖獎|普獎|壹獎",tr[0].replace(" ","")):continue
                try:
                    x,y=map(number,tr[-2:])
                    # 6-column jackpot tables use winners then payout; 4-column fixed prizes use payout then winners.
                    winners,prize=(x,y) if len(tr)>=6 else (y,x)
                    total+=int(winners*prize);tiers.append(tr[0])
                except Exception:continue
            if len(set(tiers))<3:continue
            s=int(number(sales.group(1)))
            if s:rows.append(dict(game=name,issue=issue,sales=s,paid_prizes_before_tax=total,payout_ratio=float(Decimal(total)/s),tiers=len(set(tiers))))
            break
    # Independent targeted textual parser for the 539 fixed prize table.
    if not any(r["game"]=="今彩539" for r in rows):
        for part in parts:
            m=re.match(r"\s*今彩539\s*期\s*別\s*第\s*(\d+)\s*期",part)
            if not m:continue
            s=re.search(r"本期銷售總額\s*新臺幣\s*([\d,]+)",part)
            p=re.findall(r"(頭獎|貳獎|參獎|肆獎)\s*(?:任)?[2345]個\s*([\d,]+)\s*([\d,]+)",part.split("註")[0])
            # Some pages contain an earlier note reference. Use the explicit table segment instead.
            if len(p)!=4:
                p=re.findall(r"(頭獎|貳獎|參獎|肆獎)\s*(?:任)?[2345]個\s*([\d,]+)\s*([\d,]+)",part)
            if s and len(p)==4:
                sales=int(number(s.group(1)));paid=sum(int(number(x)*number(y)) for _,x,y in p)
                rows.append(dict(game="今彩539",issue=m.group(1),sales=sales,paid_prizes_before_tax=paid,payout_ratio=paid/sales,tiers=4))
    return dict(status="ANALYZED" if rows else "SCHEMA_UNKNOWN",source=meta,observations=rows,
                limitation="Historical aggregate payout, not future expectation or advice; unclaimed prizes, taxes and carryovers differ.")
def laws():
    results=[];candidates=[];target=None
    for kind in ("law","order"):
        try:
            raw,meta=fetch("https://law.moj.gov.tw/api/ch/"+kind+"/json")
            if raw[:2]==b"PK":
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    info=next(x for x in z.infolist() if x.filename.lower().endswith(".json") and x.file_size<300_000_000)
                    raw=z.read(info)
            obj=json.loads(raw.decode("utf-8-sig"))
            rows=obj if isinstance(obj,list) else obj.get("Laws",obj.get("laws",[]))
            if not rows:raise ValueError("unrecognized law schema: "+str(list(obj)[:8]))
            count=0;matched=0
            for law in rows:
                name=law.get("LawName","")
                articles=law.get("LawArticles",[])
                for article in articles:
                    t=article.get("ArticleContent","");no=article.get("ArticleNo","")
                    if not t:continue
                    count+=1
                    if name=="貨物稅條例" and re.search(r"11\s*[-之]\s*1",no):target=t
                    if re.search(r"補助|退還|減徵|免徵|獎勵",t) and re.search(r"不得|為限|應|但",t):
                        matched+=1
                        candidates.append(dict(name=name,article=no,text=t,url=law.get("LawURL"),source_hash=meta["sha256"],status="NEEDS_SEMANTIC_REVIEW"))
            results.append(dict(kind=kind,source=meta,laws=len(rows),articles=count,candidates=matched))
        except Exception as e:results.append(dict(kind=kind,error=str(e)[:180]))
    if target is None:
        try:
            raw,meta=fetch("https://law.moj.gov.tw/LawClass/LawAll.aspx?PCode=G0340076")
            t=" ".join(BeautifulSoup(raw,"html.parser").stripped_strings)
            m=re.search(r"自中華民國一百十四年六月十五日起至一百十八年十二月三十一日止.{0,300}?每臺減徵稅額以新臺幣二千元為限",t)
            if m:target=m.group(0)
        except Exception:pass
    model={"status":"UNKNOWN"}
    if target:
        compact=re.sub(r"\s+","",target)
        if all(k in compact for k in ("第一級或第二級","非供銷售","未退貨或換貨","二千元為限","一百十八年十二月三十一日")):
            level=z3.Int("level"); category=z3.Int("category"); day=z3.Int("day"); refund=z3.Int("refund")
            new,resale,returned=z3.Bools("new resale returned")
            valid=z3.And(z3.Or(level==1,level==2),category>=0,category<=2,new,z3.Not(resale),z3.Not(returned),day>=20250615,day<=20291231)
            s=z3.Solver();s.add(valid,refund>=0,refund<=2000,refund>2000);over=str(s.check())
            s=z3.Solver();s.add(valid,resale);res=str(s.check())
            model=dict(status="MODEL_TESTED",law="貨物稅條例第11-1條",above_cap=over,resale_eligible=res,
                       limitation="Manually encoded necessary conditions only; actual tax table, procedure and all other rules not certified.")
    (OUT/"law_candidates.json").write_text(json.dumps(candidates,ensure_ascii=False),encoding="utf-8")
    return dict(status="INDEXED" if any("articles" in x for x in results) else "CORPUS_UNAVAILABLE",sources=results,model=model)
def commodities():
    errors=[];records=[];sources=[]
    for url in ("https://data.moa.gov.tw/Service/OpenData/FromM/FarmTransData.aspx?IsTransData=1&UnitId=037","https://data.coa.gov.tw/Service/OpenData/FromM/FarmTransData.aspx"):
        try:
            raw,meta=fetch(url);obj=json.loads(raw)
            rows=obj if isinstance(obj,list) else obj.get("Data",obj.get("data",[]))
            for r in rows:
                try:
                    dt=r.get("交易日期") or r.get("TransDate")
                    item=r.get("作物代號") or r.get("CropCode")
                    name=r.get("作物名稱") or r.get("CropName")
                    market=r.get("市場名稱") or r.get("MarketName")
                    p=number(r.get("平均價") or r.get("平均價(元/公斤)") or r.get("平均價(元_公斤)") or r.get("Avg_Price"))
                    q=number(r.get("交易量") or r.get("交易量(公斤)") or r.get("Trans_Quantity"))
                    if dt and item and name and market and p>0 and q>0:records.append((dt,item,name,market,p,q,meta["sha256"]))
                except Exception:continue
            sources.append(meta)
            if records:break
        except Exception as e:errors.append(str(e)[:160])
    if not records:
        # Alternate published mirror, limited page sample, match exact name and date only.
        for i in range(1,9):
            try:
                raw,meta=fetch("https://a.shuhao.idv.tw/content/ag/Agricultural?p="+str(i));sources.append(meta)
                for tr in BeautifulSoup(raw,"html.parser").select("tr"):
                    cs=[c.get_text(" ",strip=True) for c in tr.find_all("td",recursive=False)]
                    if len(cs)<8 or not re.fullmatch(r"\d{4}/\d{1,2}/\d{1,2}",cs[0]):continue
                    try:q,p=number(cs[3]),number(cs[4])
                    except Exception:continue
                    if p>0 and q>0:records.append((cs[0],cs[2],cs[2],cs[1],p,q,meta["sha256"]))
            except Exception as e:errors.append(str(e)[:160])
    groups=defaultdict(dict)
    for dt,item,name,market,p,q,h in records:groups[(dt,item,name)][market]=(p,q,h)
    out=[]
    for (dt,item,name),g in groups.items():
        if len(g)<2:continue
        lo,hi=min(g,key=lambda k:g[k][0]),max(g,key=lambda k:g[k][0]);a,b=g[lo],g[hi]
        if b[0]>a[0]:
            out.append(dict(date=dt,item=name,low_market=lo,high_market=hi,low_avg=str(a[0]),high_avg=str(b[0]),
                            gross_difference_per_kg=str(b[0]-a[0]),evidence=[a[2],b[2]],net_profit=None))
    out.sort(key=lambda r:Decimal(r["gross_difference_per_kg"]),reverse=True)
    return dict(status="ANALYZED" if records else "NO_DATA",records=len(records),groups=len(groups),positive_spreads=len(out),top=out[:10],sources=sources,errors=errors,
                limitation="Same-day historical wholesale averages are not executable buy/sell prices; quality, market access, transport, spoilage and fees unknown.")
def main():
    OUT.mkdir(exist_ok=True)
    with cf.ThreadPoolExecutor(max_workers=3) as p:
        jobs={k:p.submit(f) for k,f in (("lottery",lottery),("law",laws),("commodity",commodities))}
        out={}
        for k,j in jobs.items():
            try:out[k]=j.result()
            except Exception as e:out[k]={"status":"FAILED","error":str(e)[:200]}
    (OUT/"supplement.json").write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8")
    print("SUPPLEMENT "+json.dumps(out,ensure_ascii=False,separators=(",",":")),flush=True)
    if any(x.get("status") in ("FAILED","NO_DATA","SCHEMA_UNKNOWN","CORPUS_UNAVAILABLE") for x in out.values()):raise SystemExit(1)
if __name__=="__main__":main()
