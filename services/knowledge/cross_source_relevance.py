"""Separate query relevance from source-to-source reference integrity."""
import re,json
from services.jira.relevance import tokens
STOP=set('what are the for and or of to in is a an which rules rule validation requirements requirement business how must should be code find trace attribute related jira from'.split())
TICKET=re.compile(r'\b[A-Z][A-Z0-9_]*-\d+\b')
def terms(s):
    return {w[:-1] if w.endswith('s') and len(w)>4 else w for w in tokens(s) if w not in STOP}
def substantive(d):
    lines=d.get('content','').strip().splitlines()
    return len(lines)>1 and not re.match(r'^\d+(?:\.\d+)*\.\s',lines[0])
def row_data(d):
    try: return json.loads(d['content'].split('\n',1)[1]) if d['content'].startswith('Worksheet:') else {}
    except (ValueError,IndexError): return {}
def ticket_keys(d):
    s=d.get('content',''); lines=s.splitlines()
    if s.startswith('Worksheet:'):
        return set(TICKET.findall(str(row_data(d).get('JIRA',''))))
    if not lines: return set()
    # A leading section locator before a pipe is not itself an explicit
    # ticket reference when the heading supplies a separate referenced key.
    heading,sep,body=lines[0].partition('|')
    body_keys=set(TICKET.findall(body))
    return body_keys if sep and body_keys else set(TICKET.findall(lines[0]))
def qa_text(s):
    return bool(re.search(r'\b(?:regression (?:test|coverage)|test cases?|(?:positive and negative|add|write)\s+.*?tests?)\b',s or '',re.I))
def topical(q,words):
    return bool(q and (q <= words or (len(q & words)>=2 and len(q & words)>=len(q)/2)))
def historical_match(query,content):
    if not re.search(r'\b(?:historical|baseline)\b',content,re.I): return False
    q=tokens(query); w=tokens(content)
    return any(a not in STOP and (a,b) in set(zip(w,w[1:])) for a,b in zip(q,q[1:]))
def query_relevant(query,d):
    explicit=set(TICKET.findall(query.upper()))
    return substantive(d) and (bool(explicit & ticket_keys(d)) if explicit else topical(terms(query),terms(d['content'])) or historical_match(query,d['content']))
def jira_text(r): return (r.get('title') or '')+' '+(r.get('requirement') or '')
def source_status(r,d):
    # Compare rule bodies, not the user's query or shared identifiers.
    if not substantive(d) or d['content'].startswith('Worksheet:'): return 'INSUFFICIENT_CONTENT'
    body=d['content'].split('\n',1)[1].split('Acceptance example:',1)[0]
    a=terms(TICKET.sub('',jira_text(r))); b=terms(TICKET.sub('',body))
    if not a or not b: return 'INSUFFICIENT_CONTENT'
    if len(a&b)>=2 and len(a&b)/min(len(a),len(b))>=0.4: return 'TOPICAL_OVERLAP_ONLY'
    return 'CONTENT_NOT_CORROBORATED'
def linked_candidates(query,candidates,selected,documents):
    strong={k for d in documents if query_relevant(query,d) for k in ticket_keys(d)}
    # A strong document anchor must not promote unrelated semantic candidates.
    # Preserve independently relevant tickets even when their linked documents disagree.
    explicit=set(TICKET.findall(query.upper()))
    result={r['jira_id']:dict(r) for r in selected
            if not strong or r['jira_id'] in strong or r['jira_id'] in explicit
            or topical(terms(query),terms(jira_text(r)))}
    for r in candidates:
        if r['jira_id'] in strong: result[r['jira_id']]=dict(r)
    for r in result.values():
        if qa_text(jira_text(r)): r['evidence_category']='QA'
    return sorted(result.values(),key=lambda r:(- (r.get('hybrid_score') or 0),r['jira_id']))
def reconcile(query,rows,documents,selected_keys):
    requirements=[]; warnings=[]; qa=[]; conflicts=[]
    for original in rows:
        r=dict(original); k=r['jira_id']; linked=[d for d in documents if k in ticket_keys(d) and substantive(d) and not d['content'].startswith('Worksheet:') and not qa_text(d['content'].splitlines()[0])]
        statuses=[source_status(r,d) for d in linked]
        if linked:
            r['cross_source_match']='EXPLICIT_DOCUMENT_REFERENCE'
            r['corroboration_status']='TOPICAL_OVERLAP_ONLY' if 'TOPICAL_OVERLAP_ONLY' in statuses else 'CONTENT_NOT_CORROBORATED' if 'CONTENT_NOT_CORROBORATED' in statuses else 'INSUFFICIENT_CONTENT'
            for d,status in zip(linked,statuses):
                if status=='CONTENT_NOT_CORROBORATED': conflicts.append(dict(d,jira_id=k,corroboration_status=status))
            if r['corroboration_status']=='CONTENT_NOT_CORROBORATED': warnings.append(r)
        if r.get('evidence_category')=='QA': qa.append(r)
        elif k in selected_keys or r.get('corroboration_status')=='TOPICAL_OVERLAP_ONLY' or (not linked and topical(terms(query),terms(jira_text(r)))): requirements.append(r)
    return requirements,warnings,qa,conflicts
