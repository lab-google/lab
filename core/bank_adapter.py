"""Parse explicit public bank terms, with a browser fallback for empty SPA shells."""
import hashlib,re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from bs4 import BeautifulSoup

def rendered_terms(urls,out):
    """No login, CAPTCHA bypass, or private APIs. Render only public issuer pages."""
    results={};out=Path(out);out.mkdir(parents=True,exist_ok=True)
    try:from playwright.sync_api import sync_playwright
    except ImportError:return results
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            context=browser.new_context(locale="zh-TW")
            page=context.new_page()
            for key,url in urls.items():
                if urlsplit(url).hostname!="www.rakuten-bank.com.tw":continue
                try:
                    r=page.goto(url,wait_until="domcontentloaded",timeout=20000)
                    if not r or r.status>=400:continue
                    page.locator("body").wait_for(timeout=10000)
                    try:page.get_by_text("活動期間",exact=False).first.wait_for(timeout=7000)
                    except Exception:pass
                    if urlsplit(page.url).hostname!="www.rakuten-bank.com.tw":continue
                    raw=page.content().encode("utf-8")
                    if len(raw)>5_000_000:continue
                    text="".join(BeautifulSoup(raw,"html.parser").stripped_strings)
                    if len(text)<100 or "活動期間" not in text:continue
                    h=hashlib.sha256(raw).hexdigest();(out/(h+".html")).write_bytes(raw)
                    results[key]={"text":text,"sha256":h,"url":url,"method":"public_browser_render"}
                except Exception:continue
            context.close();browser.close()
    except Exception:pass
    return results

def parse_offer(text,today):
    # All recognized values are source-grounded. Incomplete terms never imply approval.
    # A date range plus explicit first-account and one-off incompatibility is mandatory.
    D=r"20\d{2}/\d{1,2}/\d{1,2}"
    patterns={
        "period":r"活動期間[:：]("+D+r")[~～\-－至]("+D+r")",
        "first":r"首次成功(?:開立.{0,12}?帳戶|開戶)",
        "exclusive":r"不得與其他樂天國際銀行新戶活動併用",
        "cash":r"(?:即可獲得|新戶可獲得)新[臺台]幣([0-9,]+)元(?:現金回饋|回饋金)",
        "qualifying_payment":r"(?:不限金額)?成功付款(?:1|一)次",
        "exclusion":r"成功付款次數不包含[「『]儲值[」』][、,][「『]提領[」』]",
    }
    matches={k:re.search(v,text) for k,v in patterns.items()}
    if not all(matches.values()):return {"status":"UNKNOWN","missing":[k for k,v in matches.items() if not v]}
    start,end=[date(*map(int,d.split("/"))) for d in matches["period"].groups()]
    if not start<=today<=end:return {"status":"EXPIRED_OR_FUTURE"}
    return {"status":"PARTIAL","amount":int(matches["cash"].group(1).replace(",","")),
        "start":str(start),"end":str(end),"cost":None,"eligibility":"UNKNOWN",
        "spans":{k:{"text":m.group(),"start":m.start(),"end":m.end()} for k,m in matches.items()}}
