"""Explicit project-scoped evidence composition; no inferred implementation claims."""
import re
import json
import zlib
from services.agent.history_index import KEY, location, refs
from services.agent import compact_history_index as index


def parse_question(question):
    q = question.strip().rstrip('.?').strip()
    page = 1
    suffix = re.search(r'\s+page\s+(\d+)$', q, re.I)
    if suffix:
        page = int(suffix[1]); q = q[:suffix.start()]
    # Route explicit single-ticket history requests before semantic retrieval.
    # Keep implementation/gap questions on the requirements path.
    tickets = set(KEY.findall(q.upper()))
    if len(tickets) == 1 and page >= 1:
        from services.knowledge.implementation_gap import is_gap_question
        if not is_gap_question(q) and not re.search(r'\b(?:requirements?|BRD|FSD|QA|test cases?)\b', q, re.I):
            if re.search(r'\b(?:commits?|git history|commit history|code changes?|changed files|history)\b', q, re.I):
                return ('jira', next(iter(tickets)), page)
    match = re.fullmatch(r'(?:find historical jiras related to|find all historical jiras related to)\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)', q, re.I)
    if match and page >= 1:
        return ('symbol_jira', match[1], page)
    # Explicit historical-change requests are not semantic requirements queries.
    match = re.fullmatch(
        r'find historical changes to\s+(?:the\s+)?'
        r'([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)'
        r'(?:\s+attribute)?(?:\s*,?\s+excluding test-only references)?',
        q, re.I)
    if match and page >= 1:
        return ('symbol', match[1], page)
    match = re.fullmatch(r'(?:find all historical git commits related to|history of|trace attribute)\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)', q, re.I)
    if match and page >= 1:
        return ('symbol', match[1], page)
    match = re.fullmatch(r'(?:trace|show evidence for)\s+([A-Z][A-Z0-9_]*-\d+)', q, re.I)
    if match and page >= 1:
        return ('jira', match[1].upper(), page)
    return ('requirements', question, max(1,page))


def jira_history(project, jira, page=1, topic=None):
    from database import engine
    index.ensure_schema()
    from services.knowledge.business_trace import historical_topic_match
    keys = {jira} if isinstance(jira,str) else set(jira)
    key = location(project)
    with engine.begin() as db:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))', (key,))
        snapshot = refs(project)
        published = index.published_refs(db, key)
        if published is None:
            return {'status':'INDEX_REQUIRED','commits':[]}
        rows = db.exec_driver_sql('SELECT sha,subject,committed_epoch FROM ci_history_commits WHERE project_key=%s AND reachable ORDER BY committed_epoch DESC,sha',(key,))
        candidates = [dict(sha=s,subject=t,committed_epoch=e,jira_keys=sorted(set(KEY.findall(t)))) for s,t,e in rows if keys.intersection(KEY.findall(t)) or (topic and KEY.search(t) and historical_topic_match(t,topic))]
        selected = candidates[(page-1)*10:page*10]
        for commit in selected:
            files = db.exec_driver_sql('SELECT path,payload FROM ci_history_files WHERE project_key=%s AND sha=%s ORDER BY path',(key,commit['sha']))
            commit['files'] = [dict(path=p,changes=json.loads(zlib.decompress(b))[:100], truncated=len(json.loads(zlib.decompress(b)))>100) for p,b in files]
    from services.agent.source_snapshot import attach_diffs
    attach_diffs(project, selected)
    stale = published != snapshot or refs(project) != snapshot
    return dict(status='STALE' if stale else ('FOUND' if candidates else 'NOT_FOUND'), commits=selected,total_commits=len(candidates),page=page,page_size=10,has_next=page*10<len(candidates),matched_jira_keys=sorted({k for c in candidates for k in c['jira_keys'] if k in keys or topic}),scope='Exact ticket in commit subject; static evidence, not proof of implementation')
