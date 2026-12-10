"""Project-scoped file history from the published Python Git index."""
import json
import re
import zlib
from pathlib import PurePosixPath


def parse_file_history(question):
    q = question.strip().rstrip('?.').strip()
    page = 1
    suffix = re.search(r'\s+page\s+(\d+)$', q, re.I)
    if suffix:
        page = max(1, int(suffix[1])); q = q[:suffix.start()]
    patterns = [
        r'(?:show me |show |find |list |get )?(?:all )?(?:historical )?(?:git )?commits?\s+(?:related to|for|in|of|on|touching)\s+(.+)',
        r'(?:show me |show |find |list )?(?:the )?(?:complete |full )?(?:git )?history of\s+(.+)',
        r'(?:show me |show |find |list )?(?:code )?changes in\s+(.+)',
        r'who modified\s+(.+)',
    ]
    for pattern in patterns:
        m = re.fullmatch(pattern, q, re.I)
        if not m: continue
        target = m[1].strip().strip('`"\'')
        if re.fullmatch(r'[A-Z][A-Z0-9_]*-\d+', target, re.I): return None
        if re.fullmatch(r'[\w./\\ -]+', target) and (target.lower().endswith('.py') or (' ' in target and '.' not in target)):
            return target, page
    return None


def resolve_paths(target, paths):
    target = target.replace('\\', '/').removeprefix('./')
    paths = sorted(set(paths))
    if '/' in target:
        return [p for p in paths if p == target] or [p for p in paths if p.casefold() == target.casefold()]
    exact = [p for p in paths if PurePosixPath(p).name == target]
    if exact: return exact
    def norm(s): return re.sub(r'[^a-z0-9]', '', s.lower().removesuffix('.py'))
    return [p for p in paths if norm(PurePosixPath(p).name) == norm(target)]


def file_history(project, target, page=1):
    from database import engine
    from services.agent import compact_history_index as index
    from services.agent.history_index import location, refs, KEY
    key, snapshot = location(project), refs(project)
    index.ensure_schema()
    result = dict(status='INDEX_REQUIRED', commits=[], target=target, page=page, page_size=10, total_commits=0, has_next=False, scope='Indexed Python changed-file paths across reachable local refs; no rename following or runtime verification')
    with engine.begin() as db:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))', (key,))
        if not index.current(db, key, snapshot): return result
        paths = resolve_paths(target, [r[0] for r in db.exec_driver_sql('SELECT DISTINCT f.path FROM ci_history_files f JOIN ci_history_commits c ON c.project_key=f.project_key AND c.sha=f.sha WHERE f.project_key=%s AND c.reachable', (key,))])
        result.update(candidate_paths=paths)
        if len(paths) != 1:
            result['status'] = 'AMBIGUOUS' if paths else 'NOT_FOUND'
        else:
            path = paths[0]
            where = ' FROM ci_history_files f JOIN ci_history_commits c ON c.project_key=f.project_key AND c.sha=f.sha WHERE f.project_key=%s AND f.path=%s AND c.reachable'
            total = db.exec_driver_sql('SELECT count(DISTINCT c.sha)'+where, (key,path)).scalar()
            rows = db.exec_driver_sql('SELECT c.sha,c.subject,c.committed_epoch,f.payload'+where+' ORDER BY c.committed_epoch DESC,c.sha LIMIT %s OFFSET %s', (key,path,10,(page-1)*10))
            for sha, subject, stamp, payload in rows:
                changes = json.loads(zlib.decompress(payload))
                result['commits'].append(dict(sha=sha,subject=subject,committed_epoch=stamp,jira_keys=sorted(set(KEY.findall(subject))),files=[dict(path=path,changes=changes[:100],truncated=len(changes)>100)]))
            result.update(status='FOUND' if total else 'NOT_FOUND',resolved_path=path,total_commits=total,has_next=page*10<total)
    if refs(project)!=snapshot:
        return dict(status='INDEX_REQUIRED',commits=[],target=target,reason='Git refs changed during retrieval')
    return result
