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
    match = re.fullmatch(r'(?:find all historical git commits related to|history of|trace attribute)\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)', q, re.I)
    if match and page >= 1:
        return ('symbol', match[1], page)
    match = re.fullmatch(r'(?:trace|show evidence for)\s+([A-Z][A-Z0-9_]*-\d+)', q, re.I)
    if match and page >= 1:
        return ('jira', match[1].upper(), page)
    return ('requirements', question, 1)


def jira_history(project, jira, page=1):
    from database import engine
    index.ensure_schema()
    key, snapshot = location(project), refs(project)
    with engine.begin() as db:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))', (key,))
        if not index.current(db,key,snapshot):
            return {'status':'INDEX_REQUIRED','commits':[]}
        rows = db.exec_driver_sql('SELECT sha,subject,committed_epoch FROM ci_history_commits WHERE project_key=%s AND reachable ORDER BY committed_epoch DESC,sha',(key,))
        candidates = [dict(sha=s,subject=t,committed_epoch=e) for s,t,e in rows if jira in KEY.findall(t)]
        selected = candidates[(page-1)*50:page*50]
        for commit in selected:
            files = db.exec_driver_sql('SELECT path,payload FROM ci_history_files WHERE project_key=%s AND sha=%s ORDER BY path',(key,commit['sha']))
            commit['files'] = [dict(path=p,changes=json.loads(zlib.decompress(b))[:100], truncated=len(json.loads(zlib.decompress(b)))>100) for p,b in files]
    if refs(project)!=snapshot:
        return {'status':'INDEX_REQUIRED','commits':[]}
    return dict(status='FOUND' if candidates else 'NOT_FOUND', commits=selected,total_commits=len(candidates),page=page,has_next=page*50<len(candidates),scope='Exact ticket in commit subject; static evidence, not proof of implementation')
