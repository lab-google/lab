"""Bound the court's expressly classified references to the public judgment, not its summary."""
from datetime import date,datetime
import json,re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import z3

from core.db import canonical,digest,document,section

KEY="constitutional_111_13"
URL="https://cons.judicial.gov.tw/docdata.aspx?fid=52&id=309956"
CASE="111年憲判字第13號【健保資料庫案】"
BLOCKS={"ruling":("主文",4,5),"reasons":("理由",6,72)}
SCOPE=("Exact paragraphs and explicit review relationships of this published decision. "
       "Not all referenced statutes, later case law, current legal effect or advice.")


def compressed(s):return re.sub(r"\s+","",s)


def extract_html(raw):
    if len(raw)>5_000_000:raise ValueError("judgment HTML exceeds bounds")
    dom=BeautifulSoup(raw.decode("utf-8-sig"),"html.parser")
    areas=dom.select("div.article-lawPage")
    if len(areas)!=1:raise ValueError("public decision text area missing")
    root=areas[0]
    def block(n,title):
        nodes=root.find_all(id=f"ContentPlaceHolder_innerMain_ctl00_ul_col_2_{n}")
        if len(nodes)!=1:raise ValueError("duplicate or missing judgment block")
        columns=nodes[0].find_all("li",recursive=False)
        if len(columns)!=2 or columns[0].get_text(strip=True)!=title:
            raise ValueError("unexpected judgment block")
        return columns[1]
    if block(1,"判決字號").get_text(strip=True)!=CASE:
        raise ValueError("wrong judgment identity")
    when=re.fullmatch(r"([0-9]{1,3})年([0-9]{1,2})月([0-9]{1,2})日",block(2,"判決日期").get_text(strip=True))
    if not when:raise ValueError("missing official case date")
    y,m,d=map(int,when.groups())
    entries=[{"loc":"official:decision:header","date":date(y+1911,m,d).isoformat(),"case":CASE}]
    for name,(title,number,count) in BLOCKS.items():
        found=block(number,title).select("ul.paragraphs")
        if len(found)!=1:raise ValueError("missing canonical paragraph list")
        rows=found[0].find_all("li",recursive=False)
        if len(rows)!=count:raise ValueError("incomplete judgment section")
        for i,li in enumerate(rows,1):
            labels=li.find_all("label",recursive=False); paragraphs=li.find_all("pre",recursive=False)
            if len(labels)!=1 or labels[0].get_text(strip=True)!=str(i) or len(paragraphs)!=1:
                raise ValueError("unverified judgment paragraph")
            text=paragraphs[0].get_text("",strip=True)
            if not text or (name=="reasons" and not text.endswith(f"【{i}】")):
                raise ValueError("missing official paragraph label")
            entries.append({"loc":f"official:{name}:{i}","section":name,"paragraph":i,"text":text})
    if not review_links({x["loc"]:x for x in entries}):
        raise ValueError("official review-scope wording no longer matches the verified case")
    return entries


def review_links(rows):
    try:
        def text(loc):return compressed(rows[loc]["text"])
        a,b,c,d,e=(text(x) for x in ("official:reasons:17","official:reasons:18","official:reasons:19",
                                     "official:reasons:22","official:ruling:5"))
        if not ("個資法第6條第1項但書第4款規定" in a and "為確定終局判決所適用" in a and "決議受理" in a
                and "審查核心範圍" in b and "醫療、衛生目的相關者為限" in b
                and "健保法第79條及第80條規定納入審查範圍" in c
                and "雖然未經確定終局判決所適用" in c and "本庭爰將系爭規定二納入審查範圍" in c
                and "個資法第6條第1項但書第2款及第5款" in d and "均應不受理" in d and "其餘聲請部分，不受理" in e):
            return None
    except (AttributeError,KeyError,TypeError):
        return None
    return [
      {"statute":"個人資料保護法","reference":"第6條第1項但書第4款（本案審查範圍見理由18）",
       "relation":"REVIEWED_APPLIED_IN_FINAL_JUDGMENT","locators":["official:reasons:17","official:reasons:18"]},
      {"statute":"全民健康保險法","reference":"第79條及第80條",
       "relation":"REVIEWED_AS_RELATED_NOT_APPLIED_IN_FINAL_JUDGMENT","locators":["official:reasons:19"]},
      {"statute":"個人資料保護法","reference":"第6條第1項但書第2款及第5款",
       "relation":"CLAIM_NOT_ADMITTED","locators":["official:reasons:22","official:ruling:5"]},
    ]


def payload(sha,rows):return ["constitutional_citations_v1",sha,rows]


def store(c,raw,sha):
    if digest(raw)!=sha:raise ValueError("judgment raw hash mismatch")
    rows=extract_html(raw)
    doc,new=document(c,KEY,"snapshot",payload(sha,rows),sha,{"rows":len(rows),"source_url":URL})
    if new:
        for r in rows:section(c,doc,r["loc"],canonical(r))
    return {"status":"OBSERVED","raw_sha256":sha,"document_id":doc,"rows":len(rows),"judgment_date":rows[0]["date"]}


def archive(c,sha):
    result=c.execute("""SELECT d.id,d.sha256,d.metadata,d.fetched_at FROM documents d JOIN sources s ON s.id=d.source_id
       WHERE d.source_id=? AND d.external_id='snapshot' AND d.raw_sha256=? AND s.url=?
       ORDER BY d.fetched_at DESC,d.id LIMIT 1""",(KEY,sha,URL)).fetchone()
    if result is None:return None
    doc,version,meta,stamp=result
    try:
        md=json.loads(meta);stamp=datetime.fromisoformat(stamp)
        if md.get("source_url")!=URL or md.get("rows")!=78 or stamp.utcoffset() is None:return None
        rows={}
        for sec,loc,raw in c.execute("SELECT id,locator,text FROM document_sections WHERE document_id=?",(doc,)):
            row=json.loads(raw)
            if row["loc"]!=loc or sec!=digest([doc,loc]) or loc in rows:return None
            rows[loc]=(row,sec)
        order=["official:decision:header",*
               [f"official:{section}:{i}" for section,(_,_,n) in BLOCKS.items() for i in range(1,n+1)]]
        if len(rows)!=len(order) or digest(payload(sha,[rows[k][0] for k in order]))!=version:return None
        return doc,stamp.astimezone(ZoneInfo("Asia/Taipei")).date(),rows
    except (AttributeError,ValueError,KeyError,TypeError,OverflowError):
        return None


def proof_model(judgment_date,cutoff,links,reported):
    court_day,as_of=z3.Ints("decision_date citation_query_date")
    solver=z3.Solver();solver.set(timeout=5000)
    solver.add(court_day==judgment_date.toordinal(),as_of==cutoff.toordinal())
    roles={"REVIEWED_APPLIED_IN_FINAL_JUDGMENT":0,"REVIEWED_AS_RELATED_NOT_APPLIED_IN_FINAL_JUDGMENT":1,
           "CLAIM_NOT_ADMITTED":2}
    def key(row):return (row["statute"],row["reference"],tuple(row["locators"]))
    grouped={key(row):row for row in reported}
    wrong=[court_day>as_of,z3.BoolVal(len(grouped)!=len(reported) or set(grouped)!={key(x) for x in links})]
    for i,row in enumerate(links):
        if key(row) not in grouped:continue
        role=z3.Int(f"verified_citation_role_{i}")
        solver.add(role==roles[row["relation"]])
        wrong.append(role!=roles[grouped[key(row)]["relation"]])
    return solver,z3.Or(*wrong)


def lookup(c,sha,as_of,*,block=None,paragraph=None):
    if not isinstance(sha,str) or not re.fullmatch(r"[0-9a-f]{64}",sha):raise ValueError("exact court snapshot required")
    if not isinstance(as_of,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",as_of):raise ValueError("as-of must be YYYY-MM-DD")
    cutoff=date.fromisoformat(as_of)
    if (block is not None or paragraph is not None) and (block not in BLOCKS or type(paragraph) is not int
                                                         or not 1<=paragraph<=BLOCKS[block][2]):
        raise ValueError("specify an exact section and paragraph number together")
    source=archive(c,sha)
    if source is None:return {"status":"SNAPSHOT_UNAVAILABLE"}
    doc,captured,rows=source
    header=rows["official:decision:header"][0]
    decided=date.fromisoformat(header["date"])
    if cutoff>captured:return {"status":"CUTOFF_AFTER_CAPTURE"}
    if cutoff<decided:return {"status":"BEFORE_DECISION_DATE"}
    links=review_links({loc:r for loc,(r,_) in rows.items()})
    if not links:return {"status":"REVIEW_SCOPE_UNVERIFIED"}
    solver,wrong=proof_model(decided,cutoff,links,links)
    if solver.check()!=z3.sat or solver.check(wrong)!=z3.unsat:return {"status":"REVIEW_SCOPE_UNVERIFIED"}
    def ref(loc):return {"locator":loc,"section_id":rows[loc][1]}
    result={"status":"VERIFIED_ARCHIVED_REVIEW_SCOPE","case":CASE,"judgment_date":header["date"],"as_of":as_of,
            "source_sections":{"ruling":5,"reasons":72},
            "references":[{**row,"evidence":[ref(loc) for loc in row["locators"]]} for row in links],
            "provenance":{"url":URL,"document_id":doc,"raw_sha256":sha},"scope":SCOPE}
    if block is not None:
        loc=f"official:{block}:{paragraph}"
        result["paragraph"]={**rows[loc][0],**ref(loc)}
    return result
