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

def decode_csv(raw):
    # Strict decoding keeps all published cell text intact.
    for codec in ("utf-8-sig","cp950"):
        try:return raw.decode(codec)
        except UnicodeDecodeError:continue
    else:raise ValueError("unknown CSV encoding")


def parse(raw,*,include_terms=False):
    reader=csv.reader(io.StringIO(decode_csv(raw),newline=""),strict=True)
    header=next(reader,None)
    def name(k):return re.sub(r"^\d+\s*[.、:]?\s*","",unicodedata.normalize("NFKC",k).strip())
    if not header or len(set(header))!=len(header):raise ValueError("invalid CBC header")
    names=[name(k) for k in header]
    if len(set(names))!=len(names):raise ValueError("ambiguous CBC column names")
    fields=dict(zip(names,header))
    required=("資料日期","金融機構代號","金融機構名稱","牌告利率名稱","額度代碼","生效日期")
    if include_terms:required+=("牌告利率項目","存期起日","存期迄日","存期中文","額度代碼中文","生效時間")
    if not all(k in fields for k in required):raise ValueError("unknown CBC header")
    rates={}
    for kind,label in (("fixed","固定利率"),("floating","機動利率")):
        matches=[original for key,original in fields.items() if key.startswith(label)]
        if len(matches)>1:raise ValueError("ambiguous CBC rate columns")
        if not matches:raise ValueError("missing rate fields")
        rates[kind]=matches[0]
    rows=[];seen={};paired_rows=set()
    while True:
        first_line=reader.line_num+1
        cells=next(reader,None)
        if cells is None:break
        if not cells:continue
        if len(cells)!=len(header):raise ValueError("invalid CBC row width")
        original=dict(zip(header,cells))
        def get(k):return unicodedata.normalize("NFKC",str(original[fields[k]] or "")).strip()
        label=get("牌告利率名稱")
        kind={"活期存款":"demand","活期儲蓄存款":"savings"}.get(label)
        term=None
        if include_terms and label in ("定期存款","定期儲蓄存款"):
            kind,item={"定期存款":("term","30"),"定期儲蓄存款":("term_savings","40")}[label]
            lo,hi,term_label=get("存期起日"),get("存期迄日"),get("存期中文")
            if (get("牌告利率項目")!=item or get("額度代碼中文")!="一般"
                or not all(re.fullmatch(r"[0-9]{5}",x) for x in (lo,hi))
                or not 0<int(lo)<=int(hi) or not term_label):
                continue
            term={"item_code":item,"term_start_field":int(lo),"term_end_field":int(hi),
                  "term_label":term_label,"tier_code":get("額度代碼"),
                  "effective_time_field":get("生效時間")}
        if not kind or get("額度代碼") not in ("00","00000"):continue
        bank=get("金融機構代號")
        bank_name=get("金融機構名稱")
        if not bank or not bank_name:continue
        try:
            dt=date_value(get("資料日期"));effective=date_value(get("生效日期"))
        except ValueError:continue
        if effective>dt:continue
        values={mode:rate_value(unicodedata.normalize("NFKC",str(original.get(col) or "")).strip())
                for mode,col in rates.items()}
        valid={mode:value for mode,value in values.items() if value is not None and 0<value<=1}
        paired=term is not None and len(valid)==2
        for mode,rate in valid.items():
            key=(bank,kind,mode,dt.isoformat())
            if term:key+=(term["term_start_field"],term["term_end_field"])
            # Equal percentages still need matching effective dates and institutions.
            identity=(rate,effective,bank_name,term)
            item={"bank_code":bank,"bank_name":bank_name,"kind":kind,"rate_mode":mode,
                  "annual_rate":str(rate),"quoted_date":dt.isoformat(),"effective_date":effective.isoformat(),
                  "source_lines":[first_line,reader.line_num],"original":original,**(term or {})}
            if key in seen:
                old_identity,i=seen[key]
                if old_identity!=identity:raise ValueError("conflicting CBC rates")
                # Prefer a physical row containing both equivalent rates; never
                # manufacture a pair by joining values from separate rows.
                if paired and key not in paired_rows:
                    rows[i]=item
                    paired_rows.add(key)
                continue
            seen[key]=identity,len(rows)
            rows.append(item)
            if paired:paired_rows.add(key)
    if not rows:raise ValueError("no ordinary deposit rate rows")
    return rows


def locator(row):
    """Zero inference: a fixed/floating cell is pinned to the original CSV span."""
    first,last=row["source_lines"]
    return f"csv:lines:{first}-{last}:{row['rate_mode']}"

def resolve_row(raw,expected_sha256,section_locator):
    """Return raw cells at an indexed locator, only after the archive digest matches."""
    import hashlib
    if hashlib.sha256(raw).hexdigest()!=expected_sha256:
        raise ValueError("CBC archive checksum mismatch")
    m=re.fullmatch(r"csv:lines:([1-9][0-9]*)-([1-9][0-9]*):(fixed|floating)",section_locator)
    if not m:raise ValueError("invalid CBC locator")
    lo,hi=int(m[1]),int(m[2])
    for row in parse(raw,include_terms=True):
        if row["source_lines"]==[lo,hi] and row["rate_mode"]==m[3]:
            return row
    raise ValueError("CBC locator not present")


def snapshot_version(raw_sha, rows):
    """Bind the exact parsed CSV rows, not only the source file identifier."""
    from core.db import canonical
    return {"raw_sha256":raw_sha,"parser":"cbc-term-snapshot-v3",
            "rows":sorted(canonical(row) for row in rows)}
