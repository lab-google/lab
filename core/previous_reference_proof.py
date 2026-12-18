"""Proof of exact ordered preceding source slots, not legal scope or applicability."""
from collections import defaultdict
import re

import z3

from core.db import canonical,digest,evidence
from core.references import article_key,name_index,previous_groups

SCOPE = ("Same-document primary numbered articles from the named archived edition. "
         "Does not determine paragraph scope, present applicability, precedence or permission.")
MAX_AUDIT_GROUPS = 16


def model(key, position, count, rows):
    """A satisfying mapping must cover every preceding slot exactly once and in order."""
    source_pos, source_article = z3.Ints("citing_source_position citing_primary_article")
    positions = [z3.Int(f"group_position_{i}") for i in range(count)]
    articles = [z3.Int(f"group_article_{i}") for i in range(count)]
    solver=z3.Solver()
    solver.set(timeout=5000)
    solver.add(source_pos==position,source_article==int(key),z3.Distinct(*positions))
    for i,(pos,article) in enumerate(zip(positions,articles,strict=True)):
        solver.add(source_pos-count<=pos,pos<source_pos,source_article-count<=article,article<source_article,
                   z3.Or(*[z3.And(pos==p,article==int(a)) for p,a,_ in rows]))
        if i:
            solver.add(positions[i-1]<pos,articles[i-1]<article)
    alternative=z3.Or(*[z3.Or(pos!=position-count+i,article!=int(key)-count+i)
                        for i,(pos,article) in enumerate(zip(positions,articles,strict=True))])
    return solver,alternative


def audit(c,run,groups):
    """Persist a bounded representative diagnostic, not a new formal gate."""
    from core.usability import record
    valid=[(sec,span,key,pos,count,targets) for (sec,span),(_,key,pos,count,targets) in sorted(groups.items())
           if targets]
    checks=[]
    for sec,span,key,pos,count,targets in valid[:MAX_AUDIT_GROUPS]:
        refs=[]
        for sid in [sec,*[v[2] for v in targets]]:
            doc,loc,body=c.execute("SELECT document_id,locator,text FROM document_sections WHERE id=?",(sid,)).fetchone()
            refs.append(evidence(c,doc,loc,canonical({"span":span if sid==sec else None,"sha256":digest(body)}),sid))
        solver,alternative=model(key,pos,count,targets)
        label=digest([sec,span])[:24]
        checks.append(record(c,run,"previous_article_group",label+":ordered_mapping",solver,"SAT",refs,SCOPE))
        solver.push()
        solver.add(alternative)
        checks.append(record(c,run,"previous_article_group",label+":different_mapping",solver,"UNSAT",refs,SCOPE))
        solver.pop()
    return {"status":"PARTIAL_Z3" if checks and all(x["matched"] for x in checks) else "FAILED" if checks else "NO_GROUP",
            "resolved_groups":len(valid),"groups_proved":len(checks)//2,
            "other_groups_not_replayed":len(valid)-len(checks)//2,"checks":checks,"scope":SCOPE}


def archived(c, result):
    """Recheck graph membership and article positions for the already raw-reconciled law."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='statute_references'").fetchone():
        return {"status":"GRAPH_VERSION_UNAVAILABLE","groups":[],"scope":SCOPE}
    root=result["section_id"];doc=result["document_id"]
    active=c.execute("""SELECT l.id,l.name FROM laws l JOIN documents d
        ON d.id=l.latest_document_id AND d.external_id=l.id AND d.source_id=l.kind
        JOIN sources s ON s.id=d.source_id AND s.status='FETCHED'
        WHERE d.id=? AND d.system_to IS NULL AND l.status='LISTED'""",(doc,)).fetchall()
    if len(active)!=1:
        return {"status":"GRAPH_VERSION_UNAVAILABLE","groups":[],"scope":SCOPE}
    lid,name=active[0]
    slots=defaultdict(list);index=defaultdict(set);pos=None
    for sid,loc,number,body in c.execute("""SELECT s.id,s.locator,a.article_no,s.text FROM law_articles a
        JOIN document_sections s ON s.id=a.section_id AND s.document_id=a.document_id
        WHERE a.law_id=? AND a.document_id=?""",(lid,doc)):
        m=re.fullmatch(r"(0|[1-9][0-9]*):(.*)",loc)
        k=article_key(number)
        if m and m[2]==number:
            slot=int(m[1])
            slots[(lid,slot)].append((k,sid) if k and body.strip() not in ("刪除","（刪除）","(刪除)") else (None,sid))
            if sid==root:
                pos=slot
        if k:
            index[(lid,k)].add(sid)
    key=article_key(result["article"])
    trie=name_index(row[0] for row in c.execute("SELECT DISTINCT name FROM laws WHERE status='LISTED'"))
    outcome={}
    for span,count,targets in previous_groups(result["text"],name,trie,lid,root,key,pos,slots,index):
        current=c.execute("""SELECT target_article,target_section,status FROM statute_references
                             WHERE source_section=? AND target_name=? AND span=?""",(root,name,span)).fetchall()
        expected={(a,s,"RESOLVED") for _,a,s in targets} or {(span+"?",None,"UNKNOWN")}
        if set(current)!=expected or len(current)!=len(expected):
            return {"status":"GRAPH_UNVERIFIED","groups":[],"scope":SCOPE}
        if targets:
            s,alternative=model(key,pos,count,targets)
            if s.check()!=z3.sat or s.check(alternative)!=z3.unsat:
                return {"status":"GRAPH_UNVERIFIED","groups":[],"scope":SCOPE}
        outcome[span]={"span":span,"requested_articles":count,"status":"RESOLVED" if targets else "UNKNOWN",
                       "members":[{"article":a,"section_id":s,"source_position":i} for i,a,s in targets]}
    return {"status":"VERIFIED_GRAPH" if outcome else "NO_GROUP","groups":list(outcome.values()),"scope":SCOPE}
