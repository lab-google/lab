"""Evidence-linked article references. Citation is not applicability or permission."""
import re
from collections import defaultdict, deque
from core.legal_numeric import cnint,NUM
from core.db import task

# Article numbers are identifiers: following Chinese/ASCII commas are prose delimiters.
ARTICLE_NUM=NUM.replace(",", "").replace("，", "")
ARTICLE_TAIL=ARTICLE_NUM+r"\s*(?:(?:[-之]\s*"+ARTICLE_NUM+r")\s*條|條(?:\s*之\s*"+ARTICLE_NUM+r")?)"
ARTICLE=r"第\s*"+ARTICLE_TAIL
ARTICLE_RE=re.compile(ARTICLE)
RANGE_END=re.compile(r"\s*(?:至|到|[～~－—–-])\s*(?:第\s*)?("+ARTICLE_TAIL+r")")
RANGE_REL_END=re.compile(r"\s*(?:至|到|[～~－—–-])\s*([前次]條|前\s*[一二兩三四五六七八九十百0-9]{1,6}\s*條)")
RELATIVE_REF=re.compile(r"([前次]條)(?:\s*第\s*"+ARTICLE_NUM+r"\s*[項款目]|\s*(?:之規定|規定|所定|所列|所稱))")
PREVIOUS_GROUP=re.compile(r"前\s*([一二兩三四五六七八九十百0-9]{1,6})\s*條"
                          r"(?:\s*第\s*"+ARTICLE_NUM+r"\s*[項款目])?")
RELATIVE_END=re.compile(r"\s*(?:至|到|[～~－—–-])\s*(?:第|前|次條)")
LIST_NEXT=re.compile(r"\s*(?:、|及|與|或)\s*("+ARTICLE+r")")
SELF=("本條例","本辦法","本規則","本準則","本法")
REL="CITES_ARTICLE_UNREVIEWED"
MAX_RANGE_ARTICLES=32

def article_key(value):
    m=re.fullmatch(r"\s*第\s*("+ARTICLE_NUM+r")\s*條(?:\s*之\s*("+ARTICLE_NUM+r"))?\s*",value)
    if not m:
        m=re.fullmatch(r"\s*第\s*("+ARTICLE_NUM+r")\s*[-之]\s*("+ARTICLE_NUM+r")\s*條\s*",value)
    if not m:return None
    try:return str(cnint(m.group(1)))+("-"+str(cnint(m.group(2))) if m.group(2) else "")
    except ValueError:return None

def name_index(names):
    # Reverse trie avoids scanning thousands of statute names for every article.
    root={}
    for name in names:
        if not name:continue
        node=root
        for ch in reversed(name):
            node=node.setdefault(ch,{})
        node[None]=name
    return root

def suffix_name(prefix,trie):
    node=trie;best=None
    for ch in reversed(prefix):
        if ch not in node:break
        node=node[ch]
        if None in node:best=node[None]
    return best

def references(text,name,trie):
    consumed=0
    for m in ARTICLE_RE.finditer(text):
        if m.start()<consumed:continue
        prefix=text[:m.start()].rstrip()
        target=None;start=None;local=False
        for marker in SELF:
            if prefix.endswith(marker):
                target=name;start=len(prefix)-len(marker);local=True;break
        if target is None:
            quoted=re.search(r"[《「]([^》」\n]{2,100})[》」]$",prefix)
            if quoted:
                target=quoted.group(1);start=quoted.start()
            else:
                target=suffix_name(prefix,trie)
                if target:
                    start=len(prefix)-len(target)
                    # Do not equate a known suffix of an explicitly unknown title.
                    if start and prefix[start-1] in "《「":continue
        k=article_key(m.group())
        if target and k:
            # A range must never look like a single complete citation. A
            # following bare article in the list has no independently stated
            # statute, so retain it as a gap rather than assume which law.
            pos=m.end()
            end=RANGE_END.match(text,pos)
            if end and (last:=article_key("第"+end.group(1))):
                k=f"{k}..{last}"
                pos=end.end()
            elif rel_end:=RANGE_REL_END.match(text,pos):
                k=f"{k}..{rel_end.group(1)}?"
                pos=rel_end.end()
            yield target,k,text[start:pos],local
            while nxt:=LIST_NEXT.match(text,pos):
                item=article_key(nxt.group(1))
                if item is None:break
                pos=nxt.end()
                end=RANGE_END.match(text,pos)
                if end and (last:=article_key("第"+end.group(1))):
                    item=f"{item}..{last}"
                    pos=end.end()
                yield target,item+"?",text[nxt.start(1):pos],local
            consumed=pos

def exact_range(key,lid,index,subarticles):
    """Expand only complete, bounded ranges of consecutive primary articles."""
    match=re.fullmatch(r"([1-9][0-9]*)\.\.([1-9][0-9]*)",key)
    if not match:return None
    first,last=(int(m) for m in match.groups())
    if not 1<=last-first+1<=MAX_RANGE_ARTICLES:return None
    targets={}
    for n in range(first,last+1):
        k=str(n)
        hits=index.get((lid,k),())
        # Inserted articles introduce a legal scope question; retain the range as
        # an unreviewed gap rather than silently omit or assume such articles.
        if len(hits)!=1 or (lid,k) in subarticles:return None
        targets[k]=next(iter(hits))
    return targets


def adjacent_article(current,neighbor,direction):
    """Only consecutive source slots with an unambiguous numbering transition."""
    def number(value):
        m=re.fullmatch(r"([1-9][0-9]*)(?:-([1-9][0-9]*))?",value or "")
        return (int(m[1]),int(m[2] or 0)) if m else None
    a,b=(number(current),number(neighbor)) if direction==1 else (number(neighbor),number(current))
    return bool(a and b and (b==(a[0],a[1]+1) or b==(a[0]+1,0)))


def relative_edges(text,name,trie,lid,sec,key,position,slots,index):
    """Resolve the article only, never paragraph scope, effect, or permission."""
    for match in RELATIVE_REF.finditer(text):
        term=match[1]
        prefix=text[:match.start()].rstrip()
        # A relative range endpoint never resolves as an independent reference.
        ambiguous=bool(re.search(r"(?:至|到|[～~－—–-])$",prefix) or RELATIVE_END.match(text,match.end()))
        external=suffix_name(prefix,trie)
        ambiguous|=bool((external and external!=name) or re.search(r"[》」]$",prefix))
        dest=None;dst_key=None
        step=-1 if term=="前條" else 1
        current=slots.get((lid,position),[]) if position is not None else []
        neighbor=slots.get((lid,position+step),[]) if position is not None else []
        if not ambiguous and current==[(key,sec)] and len(neighbor)==1:
            item,sid=neighbor[0]
            if adjacent_article(key,item,step) and index.get((lid,key))=={sec} and index.get((lid,item))=={sid}:
                dest=sid;dst_key=item
        yield name,dst_key or term+"?",match.group(),dest


def previous_groups(text,name,trie,lid,sec,key,position,slots,index):
    """Resolve the full explicit preceding group or retain a single UNKNOWN gap."""
    for match in PREVIOUS_GROUP.finditer(text):
        phrase=match.group()
        try:
            count=cnint(match[1].replace("兩","二"))
        except ValueError:
            count=0
        prefix=text[:match.start()].rstrip()
        external=suffix_name(prefix,trie)
        blocked=(bool(re.search(r"(?:至|到|[～~－—–-])$",prefix) or RELATIVE_END.match(text,match.end()))
                 or (external and external!=name) or bool(re.search(r"(?:[》」]|修正|增訂|刪除|公布|施行)$",prefix)))
        known=bool(not blocked and 2<=count<=MAX_RANGE_ARTICLES and position is not None
                   and re.fullmatch(r"[1-9][0-9]*",key or "") and int(key)>count
                   and slots.get((lid,position))==[(key,sec)] and index.get((lid,key))=={sec})
        targets=[]
        if known:
            for offset in range(-count,0):
                where=position+offset
                expected=str(int(key)+offset)
                row=slots.get((lid,where),[])
                if len(row)!=1 or row[0][0]!=expected or index.get((lid,expected))!={row[0][1]}:
                    targets=[]
                    break
                targets.append((where,expected,row[0][1]))
        yield phrase,count,targets


def scan(c,run=None):

    rows=c.execute("""SELECT l.name,l.id,a.section_id,a.article_no,s.locator,s.text FROM laws l
    JOIN documents d ON d.id=l.latest_document_id AND d.source_id=l.kind AND d.external_id=l.id AND d.system_to IS NULL
    JOIN sources x ON x.id=d.source_id AND x.status='FETCHED'
    JOIN law_articles a ON a.document_id=d.id AND a.law_id=l.id
    JOIN document_sections s ON s.id=a.section_id AND s.document_id=d.id
    WHERE l.status='LISTED'""").fetchall()
    index=defaultdict(set);slots=defaultdict(list);positions={};names=defaultdict(set);subarticles=set()
    # Keep explicit names recognizable even when their bodies cannot be trusted.
    for name,lid in c.execute("SELECT name,id FROM laws WHERE status='LISTED'"):
        names[name].add(lid)
    for name,lid,sec,no,loc,text in rows:
        k=article_key(no)
        m=re.fullmatch(r"(0|[1-9][0-9]*):(.*)",loc)
        if m and m[2]==no:
            pos=int(m[1]);positions[sec]=pos
            slots[(lid,pos)].append((k,sec) if k and text.strip() not in ("刪除","（刪除）","(刪除)") else (None,sec))
        if k:
            index[(lid,k)].add(sec)
            if "-" in k:subarticles.add((lid,k.split("-",1)[0]))
    trie=name_index(names)
    # Rebuild the derived reference graph from current listed versions only.
    # Historical original articles and rules are preserved independently.
    c.execute("DELETE FROM statute_references")
    edges={};expanded=set();relative_count=0;relative_unknown=0;numbered={}
    for name,lid,sec,no,loc,text in rows:
        for target,k,span,local in references(text,name,trie):
            targets={lid} if local else names.get(target,set())
            if len(targets)==1 and ".." in k and (members:=exact_range(k,next(iter(targets)),index,subarticles)):
                expanded.add((sec,target,k,span))
                for article,dest in members.items():
                    edges[(sec,target,article,span)]=dest
                continue
            hits={x for l in targets for x in index.get((l,k),())} if len(targets)==1 and '..' not in k else set()
            dest=next(iter(hits)) if len(hits)==1 else None
            edges[(sec,target,k,span)]=dest
        if "前條" in text or "次條" in text:
            for target,article,span,dest in relative_edges(text,name,trie,lid,sec,article_key(no),positions.get(sec),slots,index):
                edge=(sec,target,article,span)
                if edge not in edges:
                    relative_count+=bool(dest);relative_unknown+=not dest
                edges[edge]=dest
        if "前" in text:
            pos=positions.get(sec);key=article_key(no)
            for span,count,targets in previous_groups(text,name,trie,lid,sec,key,pos,slots,index):
                group=(sec,span)
                numbered[group]=(name,key,pos,count,targets)
                if targets:
                    for _,article,dest in targets:
                        edges[(sec,name,article,span)]=dest
                else:
                    edges[(sec,name,span+"?",span)]=None
    c.executemany("INSERT INTO statute_references VALUES(?,?,?,?,?,?)",
        [(sec,name,k,dest,span,"RESOLVED" if dest else "UNKNOWN") for (sec,name,k,span),dest in edges.items()])
    resolved=sum(v is not None for v in edges.values())
    from core.previous_reference_proof import audit
    group_proof=audit(c,run,numbered) if run is not None else {}
    return {"resolved":resolved,"unknown":len(edges)-resolved,"articles_scanned":len(rows),
            "complete_ranges_expanded":len(expanded),"relative_articles_resolved":relative_count,
            "relative_articles_unknown":relative_unknown,
            "previous_groups_resolved":sum(bool(x[4]) for x in numbered.values()),
            "previous_groups_unknown":sum(not x[4] for x in numbered.values()),
            "previous_group_checks":group_proof,
            "scope":"explicit references and verified adjacent same-document relative articles or complete preceding groups; unreviewed citation only, not paragraph scope, applicability, or legal precedence"}

def link_rules(c,run):
    # Only active rules, exact source and target article IDs. Rebuild our own
    # relation type; preserve other relation types. Never infer implication.
    c.execute("DELETE FROM rule_relations WHERE relation=?",(REL,))
    c.execute("""INSERT INTO rule_relations(rule_id,related_rule_id,relation)
        SELECT DISTINCT a.id,b.id,? FROM statute_references x
        JOIN evidence ea ON ea.section_id=x.source_section JOIN rules a ON a.evidence_id=ea.id
        JOIN evidence eb ON eb.section_id=x.target_section JOIN rules b ON b.evidence_id=eb.id
        WHERE x.status='RESOLVED' AND a.system_to IS NULL AND b.system_to IS NULL AND a.id<>b.id""",(REL,))
    counts=c.execute("""SELECT count(*),count(DISTINCT rule_id) FROM rule_relations WHERE relation=?""",(REL,)).fetchone()
    missing=c.execute("""SELECT count(DISTINCT r.id) FROM rules r JOIN evidence e ON e.id=r.evidence_id
        JOIN statute_references x ON x.source_section=e.section_id
        WHERE r.system_to IS NULL AND (x.target_section IS NULL OR NOT EXISTS(
          SELECT 1 FROM evidence te JOIN rules tr ON tr.evidence_id=te.id
          WHERE te.section_id=x.target_section AND tr.system_to IS NULL))""").fetchone()[0]
    result={"status":"PARTIAL" if counts[0] else "NO_RULE_LINKS","rule_edges":counts[0],
        "rules_with_links":counts[1],"rules_with_unresolved_or_uncompiled_targets":missing,
        "scope":"unreviewed citation graph; does not resolve applicability or legal effect"}
    task(c,run,"statutory_rule_links",result["status"],result)
    return result

def dependency_context(c,section_id,max_depth=4,max_nodes=128):
    """Bounded transitive citation context. Cycles terminate; gaps remain visible."""
    if max_depth<0 or max_nodes<1:raise ValueError("invalid traversal bound")
    seen={section_id};q=deque([(section_id,0)]);edges=[];gaps=[];truncated=False
    while q:
        sec,depth=q.popleft()
        for name,article,dest,span,status in c.execute("""SELECT target_name,target_article,target_section,span,status
            FROM statute_references WHERE source_section=? ORDER BY target_name,target_article,span""",(sec,)):
            edge={"source":sec,"target":dest,"name":name,"article":article,"span":span}
            if status!="RESOLVED" or not dest:
                gaps.append(edge);continue
            edges.append(edge)
            if dest not in seen:
                if depth>=max_depth or len(seen)>=max_nodes:truncated=True;continue
                seen.add(dest);q.append((dest,depth+1))
    return {"sections":sorted(seen),"edges":edges,"unresolved":gaps,"truncated":truncated,
            "applicability":"UNKNOWN"}

def evidence_dependencies(c,evidence_ids):
    """Versioned closure of explicitly identified citations of supplied evidence."""
    from core.db import digest
    roots=set()
    for eid in sorted(set(evidence_ids)):
        row=c.execute("SELECT section_id FROM evidence WHERE id=?",(eid,)).fetchone()
        if row and row[0]:roots.add(row[0])
    required=set();edges=[];gaps=[];truncated=False
    for sec in sorted(roots):
        ctx=dependency_context(c,sec)
        required.update(ctx["sections"])
        edges.extend(ctx["edges"]);gaps.extend(ctx["unresolved"])
        truncated=truncated or ctx["truncated"]
    required-=roots
    versions=[]
    for sec in sorted(roots|required):
        row=c.execute("""SELECT d.id,d.sha256,d.system_to,x.status,
          EXISTS(SELECT 1 FROM laws l WHERE l.latest_document_id=d.id AND l.status='LISTED'),
          d.source_id
          FROM document_sections s JOIN documents d ON d.id=s.document_id
          JOIN sources x ON x.id=d.source_id WHERE s.id=?""",(sec,)).fetchone()
        current=bool(row and row[2] is None and row[3]=="FETCHED" and (row[5] not in ("law","order") or row[4]))
        versions.append([sec,list(row) if row else None,current])
    signature={"versions":versions,"edges":edges,"unresolved":gaps,"truncated":truncated}
    return {"required_sections":sorted(required),"unresolved":len(gaps),
            "truncated":truncated,"stale_sections":[r[0] for r in versions if not r[2]],
            "hash":digest(signature)}
