"""Central bank public dataset 9464, daily posted rates. No inferred promotional rate."""
import csv,io,re,unicodedata
from datetime import date
from fractions import Fraction as F

URL="https://www.cbc.gov.tw/public/data/OpenData/Rate.csv"
CATALOG="https://data.gov.tw/dataset/9464"
def date_value(s):
    s=unicodedata.normalize("NFKC",str(s)).strip()
    if re.fullmatch(r"\d{7,8}",s):y,m,d=int(s[:-4]),int(s[-4:-2]),int(s[-2:])
    else:
        m=re.fullmatch(r"(\d{2,4})[/.-](\d{1,2})[/.-](\d{1,2})",s)
        if not m:raise ValueError("date format")
        y,m,d=map(int,m.groups())
    if y<1911:y+=1911
    if not 2000<=y<=2100:raise ValueError("date year")
    return date(y,m,d)

def rate_value(raw):
    # CBC OAS 9464: 00705 is 00.705 percent, not 705 percent.
    if re.fullmatch(r"\d{5}",raw):return F(int(raw),100000)
    if re.fullmatch(r"\d{1,2}(?:\.\d{1,3})?",raw):return F(raw)/100
    return None

def parse(raw):
    # Strict decoding and exact documented column names; keep original cells.
    for codec in ("utf-8-sig","cp950"):
        try:text=raw.decode(codec);break
        except UnicodeDecodeError:continue
    else:raise ValueError("unknown CSV encoding")
    reader=csv.DictReader(io.StringIO(text))
    def name(k):return re.sub(r"^\d+\s*[.、:]?\s*","",unicodedata.normalize("NFKC",k).strip())
    if not reader.fieldnames:raise ValueError("no header")
    fields={name(k):k for k in reader.fieldnames}
    required=("資料日期","金融機構代號","金融機構名稱","牌告利率名稱","額度代碼","生效日期")
    if not all(k in fields for k in required):raise ValueError("unknown CBC header")
    rates={kind:next((original for key,original in fields.items() if key.startswith(label)),None) for kind,label in (("fixed","固定利率"),("floating","機動利率"))}
    if not all(rates.values()):raise ValueError("missing rate fields")
    rows=[];seen={}
    for original in reader:
        def get(k):return unicodedata.normalize("NFKC",str(original[fields[k]] or "")).strip()
        label=get("牌告利率名稱")
        kind={"活期存款":"demand","活期儲蓄存款":"savings"}.get(label)
        if not kind or get("額度代碼") not in ("00","00000"):continue
        bank=get("金融機構代號")
        if not bank or not get("金融機構名稱"):continue
        try:
            dt=date_value(get("資料日期"));effective=date_value(get("生效日期"))
        except ValueError:continue
        if effective>dt:continue
        for mode,column in rates.items():
            raw_rate=unicodedata.normalize("NFKC",str(original.get(column) or "")).strip()
            rate=rate_value(raw_rate)
            if rate is None or not 0<rate<=1:continue
            key=(bank,kind,mode,dt.isoformat())
            if key in seen:
                if seen[key]!=rate:raise ValueError("conflicting CBC rates")
                continue
            seen[key]=rate
            rows.append({"bank_code":bank,"bank_name":get("金融機構名稱"),"kind":kind,"rate_mode":mode,
                         "annual_rate":str(rate),"quoted_date":dt.isoformat(),"effective_date":effective.isoformat(),"original":original})
    if not rows:raise ValueError("no ordinary deposit rate rows")
    return rows
