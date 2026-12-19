"""Project-scoped historical evidence; no LLM or runtime claims."""
import re
import json
import zlib
import logging
from time import perf_counter
from contextlib import nullcontext

logger = logging.getLogger("uvicorn.error")
from pathlib import PurePosixPath
from services.agent import compact_history_index as index
from services.agent.history_index import location, refs, KEY


def classify(path, hunk, line, symbol, logical=False):
    name = symbol.rsplit('.', 1)[-1]
    owner = re.search(r'\[CI_AST_OWNER:([^\]]+)\]', hunk)
    qualified = '.' in symbol
    if qualified and (not owner or not (owner.group(1) == symbol or owner.group(1).startswith(symbol + '.'))):
        return None
    nested = qualified and owner.group(1) != symbol
    body = line[1:].strip()
    if not body or body.startswith(('#', ':param ', ':return', '```', '``')):
        return None
    if nested or f'[CI_AST_BODY:{name}]' in hunk:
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
    symbol = re.sub(r'[\s-]+', '_', symbol.strip())
    snake = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1_\2', symbol)
    snake = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', snake).lower()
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

def qualified_history_rows(db, key, symbol):
    # Exact ancestor postings select files; verify owner boundaries in payload.
    started = perf_counter()
    rows = db.execution_options(stream_results=True).exec_driver_sql(
        'SELECT c.sha,c.subject,c.committed_epoch,f.path,f.payload FROM ci_history_owner_postings p JOIN ci_history_files f ON f.id=p.file_id JOIN ci_history_commits c ON c.project_key=f.project_key AND c.sha=f.sha WHERE p.owner=%s AND f.project_key=%s AND c.reachable ORDER BY f.id', (symbol,key))
    execute_seconds = perf_counter() - started
    files = lines = matched = compressed_bytes = 0
    decode_seconds = filter_seconds = fetch_seconds = consumer_seconds = 0.0
    try:
        iterator = iter(rows)
        while True:
            tick = perf_counter()
            try:
                sha, subject, stamp, path, payload = next(iterator)
            except StopIteration:
                fetch_seconds += perf_counter() - tick
                break
            fetch_seconds += perf_counter() - tick
            files += 1
            compressed_bytes += len(payload)
            tick = perf_counter()
            evidence = json.loads(zlib.decompress(payload))
            decode_seconds += perf_counter() - tick
            lines += len(evidence)
            tick = perf_counter()
            selected = [(hunk, line) for hunk, line in evidence
                        if f'[CI_AST_OWNER:{symbol}]' in hunk or f'[CI_AST_OWNER:{symbol}.' in hunk]
            filter_seconds += perf_counter() - tick
            matched += len(selected)
            for hunk, line in selected:
                tick = perf_counter()
                yield sha, subject, stamp, path, hunk, line
                consumer_seconds += perf_counter() - tick
    finally:
        rows.close()
        logger.info("CI_PROFILE qualified files=%d lines=%d matched=%d bytes=%d execute=%.3fs fetch=%.3fs decode=%.3fs filter=%.3fs consumer=%.3fs total=%.3fs", files, lines, matched, compressed_bytes, execute_seconds, fetch_seconds, decode_seconds, filter_seconds, consumer_seconds, perf_counter()-started)


def search(project, symbol, page=1, jira_only=False, logical=True, change=None, owner_scope="", diff_budget=None):
    from database import engine
    started = perf_counter()
    index.ensure_schema()
    schema_seconds = perf_counter() - started
    tick = perf_counter()
    key, snapshot = location(project), refs(project)
    refs_seconds = perf_counter() - tick
    groups = {}
    assignment_complete = True
    from services.agent.scoped_history import ScopedHistory
    scoped_context = ScopedHistory(project,owner_scope) if owner_scope else nullcontext(None)
    tick = perf_counter()
    with engine.begin() as db, scoped_context as scoped:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))', (key,))
        if not index.current(db, key, snapshot):
            return {'status':'INDEX_REQUIRED', 'commits':[]}
        if '.' in symbol:
            from services.agent.qualified_owner_index import ensure_ready
            ensure_ready(db, key, snapshot)
        # Name variants are candidates, not proof of cross-class data flow.
        seen = set()
        for query in variants(symbol) if logical else [symbol]:
            occurrences = {}
            rows = qualified_history_rows(db, key, query) if '.' in query else index.git_matching_rows(db, query, key)
            for sha, subject, stamp, path, hunk, line in rows:
                if jira_only and not KEY.search(subject):
                    continue
                kind = classify(path,hunk,line,query,logical and '.' not in symbol)
                if kind:
                    record=dict(path=path,hunk=hunk,line=line,kind=kind,matched_symbol=query,name_variant_candidate=query!=symbol)
                    if scoped and not scoped.verify_record(sha,record):continue
                    identity = (sha,path,hunk,line)
                    occurrences[identity] = occurrences.get(identity,0)+1
                    unique = (*identity,occurrences[identity])
                    if unique in seen:
                        continue
                    seen.add(unique)
                    entry = groups.setdefault(sha, {'sha':sha,'subject':subject,'committed_epoch':stamp,'jira_keys':KEY.findall(subject),'matches':[]})
                    entry['matches'].append(record)
        if '.' not in symbol:
            from services.agent.assignment_history import recover, recover_scoped
            if scoped:
                assignment_complete = recover_scoped(db,key,groups,variants(symbol) if logical else [symbol],file_history_rows,jira_only,KEY,scoped)
                groups={sha:entry for sha,entry in groups.items() if entry['matches']}
            else:
                assignment_complete = recover(project, db, key, groups, variants(symbol) if logical else [symbol], file_history_rows, jira_only, KEY)
        if logical and '.' not in symbol and not owner_scope:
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
    search_complete=assignment_complete and (scoped.complete if scoped else True)
    retrieval_seconds = perf_counter() - tick
    tick = perf_counter()
    if refs(project) != snapshot:
        return {'status':'INDEX_REQUIRED','commits':[]}
    verify_seconds = perf_counter() - tick
    tick = perf_counter()
    if change is not None:
        from services.agent.historical_change import filter_matches
        for entry in groups.values():
            entry['matches'] = filter_matches(entry['matches'], *change)
        groups = {sha: entry for sha, entry in groups.items() if entry['matches']}
    production = [c for c in groups.values() if any(m['kind']!='TEST_REFERENCE' for m in c['matches'])]
    ranks = {'AST_METHOD_BODY_CHANGE':0,'ASSIGNMENT_CANDIDATE':1,'DECLARATION_CANDIDATE':2,'SYMBOL_REFERENCE':3,'TEST_REFERENCE':4,'VALIDATOR_ASSOCIATION':2,'CONFIG_DEPENDENCY_CANDIDATE':3}
    production.sort(key=lambda c:(-(c['committed_epoch'] or 0), c['sha']))
    for c in production:
        mark_incidental(c['matches'])
        c['matches'].sort(key=lambda m:ranks[m['kind']])
        c['match_count']=len(c['matches'])
        c['matches']=c['matches'][:500]
    page_commits = production[(page-1)*10:page*10]
    from services.agent.change_classification import enrich_page
    enrich_page(project, page_commits)
    from services.agent.source_snapshot import attach_diffs
    attach_diffs(project, page_commits, budget=diff_budget)
    logger.info('CI_PROFILE search page=%d schema=%.3fs refs=%.3fs retrieval=%.3fs verify=%.3fs finalize=%.3fs total=%.3fs commits=%d', page, schema_seconds, refs_seconds, retrieval_seconds, verify_seconds, perf_counter()-tick, perf_counter()-started, len(production))
    return {'status':'FOUND' if production else ('NOT_FOUND' if search_complete else 'SEARCH_INCOMPLETE'),'symbol':symbol,'page':page,'page_size':10,'total_commits':len(production),'test_only_commit_count':len(groups)-len(production),'has_next':page*10<len(production),'commits':page_commits, 'search_mode':'historical_change_candidates' if change is not None else ('logical_candidates' if logical else 'exact'), 'assignment_search_complete':assignment_complete, 'owner_scope_verified': scoped.complete if scoped else None, 'owner_verification_issues': scoped.reason_counts if scoped else {}, 'scope':'Non-merge commits reachable from local refs; static changed-line evidence only'}
