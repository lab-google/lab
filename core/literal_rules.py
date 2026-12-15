"""Evidence-preserving, narrow literal rule enumeration.
These are proposals about a quoted clause, not claims about complete law or applicability.
"""
import re
from core.db import digest
from core.semantic_queue import deterministic,validate

# Exclude ambiguous permission, double negatives and indirect references.
MARK=re.compile(r"不得(?!不|超過|逾|低於|少於)|應(?!依|由|於|為|有|予|不|按|經|得|該)")
AMBIGUOUS=re.compile(r"不得不|非不得|不應|無須|免予|不在此限|但書|除外|除.{0,80}外|準用|比照")
def enumerate_candidates(text,limit=32):
    found=[];seen=set()
    def add(obj):
        try:validate(obj,text)
        except (ValueError,TypeError,ZeroDivisionError):return
        key=digest(obj)
        if key not in seen:
            seen.add(key);found.append(obj)
    for obj in deterministic(text):add(obj)
    for m in re.finditer(r"[^。；\n]+[。；]?",text):
        quote=m.group().strip()
        if len(quote)>350 or len(quote)<8 or AMBIGUOUS.search(quote):continue
        matches=list(MARK.finditer(quote))
        if len(matches)!=1:continue
        mark=matches[0];subject=quote[:mark.start()].strip(" ，、：:");predicate=quote[mark.end():].strip(" 。；")
        if not 2<=len(subject)<=80 or not 2<=len(predicate)<=180:continue
        if re.search(r"[，、：:]",subject) or re.search(r"[，；：:]|不得|應|得以",predicate):continue
        if re.search(r"超過|以下|以上|至少|低於|少於|為限",predicate):continue
        effect="deny" if mark.group()=="不得" else "require"
        variable="literal_"+digest([subject,predicate])[:24]
        add({"quote":quote,"subject":subject,"effect":effect,"variable":variable,"comparison":None,
             "value":None,"unit":None,"conditions":[],"exceptions":[]})
    return found[:limit]
