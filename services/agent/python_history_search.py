"""Project-scoped historical evidence; no LLM or runtime claims."""
import re
import json
import zlib
from pathlib import PurePosixPath
from services.agent import compact_history_index as index
from services.agent.history_index import location, refs, KEY


def classify(path, hunk, line, symbol, logical=False):
    name = symbol.rsplit('.', 1)[-1]
    owner = re.search(r'\[CI_AST_OWNER:([^\]]+)\]', hunk)
    if '.' in symbol and (not owner or owner.group(1) != symbol):
        return None
    body = line[1:].strip()
    if not body or body.startswith('#'):
        return None
    if f'[CI_AST_BODY:{name}]' in hunk:
        kind = 'AST_METHOD_BODY_CHANGE'
    elif logical and f'[CI_FIELD_VALIDATOR:{name}]' in hunk:
        kind = 'VALIDATOR_ASSOCIATION'
    elif not re.search(r'\b'+re.escape(name)+r'\b', body):
        return None
    elif re.search(r'\b'+re.escape(name)+r'\s*(?::[^=]+)?\s*=(?!=)', body):
        kind = 'ASSIGNMENT_CANDIDATE'
    elif re.search(r'\b(?:def|class)\s+'+re.escape(name)+r'\b', body):
        kind = 'DECLARATION_CANDIDATE'
    else:
        kind = 'SYMBOL_REFERENCE'
    p = PurePosixPath(path.lower())
    if any(x in {'test','tests','testing','fixtures','mocks','benchmarks'} for x in p.parts[:-1]) or p.stem.startswith('test_') or p.stem.endswith('_test') or p.stem in {'tests','conftest'}:
        return 'TEST_REFERENCE'
    return kind


def variants(symbol):
    if '.' in symbol:
        return [symbol]
    snake = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', symbol).lower()
    parts = snake.split('_')
    camel = parts[0] + ''.join(p.capitalize() for p in parts[1:])
    return list(dict.fromkeys([symbol, snake, camel]))


def mark_incidental(matches):
    # Retain raw evidence; only flag paired trailing-comma edits in same owner/hunk.
    buckets = {}
    for m in matches:
        line = m['line']
        if line[:1] not in ('+', '-'):
            continue
        key = (m['path'], m['hunk'], line[1:].rstrip().removesuffix(',').rstrip())
        buckets.setdefault(key, []).append(m)
    for group in buckets.values():
        if len(group) == 2 and {m['line'][0] for m in group} == {'+', '-'} and len({m['line'].rstrip().endswith(',') for m in group}) == 2:
            for m in group:
                m['change_note'] = 'TRAILING_COMMA_ONLY_CANDIDATE'


def file_history_rows(db, key, module):
    rows=db.execution_options(stream_results=True).exec_driver_sql(
        'SELECT c.sha,c.subject,c.committed_epoch,f.path,f.payload FROM ci_history_files f JOIN ci_history_commits c ON c.project_key=f.project_key AND c.sha=f.sha WHERE f.project_key=%s AND f.path=%s AND c.reachable ORDER BY c.committed_epoch DESC,c.sha,f.id',(key,module))
    try:
        for sha,subject,stamp,path,payload in rows:
            for hunk,line in json.loads(zlib.decompress(payload)):
                yield sha,subject,stamp,path,hunk,line
    finally:
        rows.close()

def search(project, symbol, page=1, jira_only=False, logical=True):
    from database import engine
    index.ensure_schema()
    key, snapshot = location(project), refs(project)
    groups = {}
    with engine.begin() as db:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))', (key,))
        if not index.current(db, key, snapshot):
            return {'status':'INDEX_REQUIRED', 'commits':[]}
        # Name variants are candidates, not proof of cross-class data flow.
        seen = set()
        for query in variants(symbol) if logical else [symbol]:
            occurrences = {}
            for sha, subject, stamp, path, hunk, line in index.git_matching_rows(db, query.rsplit('.',1)[-1], key):
                if jira_only and not KEY.search(subject):
                    continue
                kind = classify(path,hunk,line,query,logical and '.' not in symbol)
                if kind:
                    identity = (sha,path,hunk,line)
                    occurrences[identity] = occurrences.get(identity,0)+1
                    unique = (*identity,occurrences[identity])
                    if unique in seen:
                        continue
                    seen.add(unique)
                    entry = groups.setdefault(sha, {'sha':sha,'subject':subject,'committed_epoch':stamp,'jira_keys':KEY.findall(subject),'matches':[]})
                    entry['matches'].append({'path':path,'hunk':hunk,'line':line,'kind':kind,'matched_symbol':query,'name_variant_candidate':query != symbol})
        if logical and '.' not in symbol:
            from services.agent.config_dependencies import imported_constants
            for module,constant,source_path,owner in imported_constants(project,groups):
                for sha,subject,stamp,path,hunk,line in file_history_rows(db,key,module):
                    if path != module or (jira_only and not KEY.search(subject)):
                        continue
                    if not line[1:].strip():
                        continue
                    entry=groups.setdefault(sha,{'sha':sha,'subject':subject,'committed_epoch':stamp,'jira_keys':KEY.findall(subject),'matches':[]})
                    if any((m['path'],m['hunk'],m['line'])==(path,hunk,line) for m in entry['matches']): continue
                    entry['matches'].append(dict(path=path,hunk=hunk,line=line,kind='CONFIG_DEPENDENCY_CANDIDATE',matched_symbol=constant,name_variant_candidate=False,change_note='COMMENT_LINE_ONLY' if line[1:].lstrip().startswith('#') else 'FUNCTIONAL_CHANGE_CANDIDATE',dependency_owner=owner,dependency_source=source_path,dependency_basis='HEAD imported constant; file-level historical candidate, not proven constant change'))
    if refs(project) != snapshot:
        return {'status':'INDEX_REQUIRED','commits':[]}
    production = [c for c in groups.values() if any(m['kind']!='TEST_REFERENCE' for m in c['matches'])]
    ranks = {'AST_METHOD_BODY_CHANGE':0,'ASSIGNMENT_CANDIDATE':1,'DECLARATION_CANDIDATE':2,'SYMBOL_REFERENCE':3,'TEST_REFERENCE':4,'VALIDATOR_ASSOCIATION':2,'CONFIG_DEPENDENCY_CANDIDATE':3}
    production.sort(key=lambda c:(min(ranks[m['kind']] for m in c['matches']), -(c['committed_epoch'] or 0), c['sha']))
    for c in production:
        mark_incidental(c['matches'])
        c['matches'].sort(key=lambda m:ranks[m['kind']])
        c['match_count']=len(c['matches'])
        c['matches']=c['matches'][:500]
    return {'status':'FOUND' if production else 'NOT_FOUND','symbol':symbol,'page':page,'page_size':50,'total_commits':len(production),'test_only_commit_count':len(groups)-len(production),'has_next':page*50<len(production),'commits':production[(page-1)*50:page*50], 'search_mode':'logical_candidates' if logical else 'exact', 'scope':'Non-merge commits reachable from local refs; static changed-line evidence only'}
