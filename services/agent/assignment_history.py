"""Verify assignment-owned changes against immutable Git snapshots, without reindexing."""
import ast
import re
import subprocess
from time import monotonic
from pathlib import PurePosixPath


def assignment_lines(source, names):
    result = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in names:
                for number in range(node.lineno, node.end_lineno + 1):
                    result.setdefault(number, set()).add(target.id)
    return result


def owned_diff(diff, before, after, names):
    old, new = assignment_lines(before, names), assignment_lines(after, names)
    hunk = None
    for line in diff.splitlines():
        match = re.match(r'@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@', line)
        if match:
            hunk = line
            a, b = map(int, match.groups())
        elif hunk and line.startswith(('+', '-')):
            added = line.startswith('+')
            owners = (new if added else old).get(b if added else a, set())
            if added: b += 1
            else: a += 1
            if not line[1:].strip() or line[1:].lstrip().startswith('#'):
                continue
            for name in sorted(owners):
                yield hunk + ' [CI_ASSIGNMENT_OWNER:' + name + ']', line, name
        elif hunk and line.startswith(' '):
            a += 1; b += 1


def recover(project, db, key, groups, names, file_rows, jira_only, key_pattern, budget=8, limit=200):
    # Seed only paths with indexed assignment declarations, not arbitrary references.
    paths = sorted({m['path'] for c in groups.values() for m in c['matches']
                    if m['kind'] == 'ASSIGNMENT_CANDIDATE' and m['path'].endswith('.py')})
    deadline = monotonic() + budget
    examined = 0
    incomplete = False
    def run(*args):
        remaining = deadline - monotonic()
        if remaining <= 0: raise TimeoutError()
        return subprocess.check_output(['git','-C',str(project),*args], stderr=subprocess.DEVNULL,
                                       timeout=remaining).decode('utf-8')
    def source(rev, path):
        try: return run('show',rev+':'+path)
        except subprocess.CalledProcessError: return ''
    for path in paths:
        rows = file_rows(db,key,path)
        seen = set()
        try:
            for sha,subject,stamp,_,_,_ in rows:
                if sha in seen or (jira_only and not key_pattern.search(subject)): continue
                seen.add(sha)
                if examined >= limit or monotonic() >= deadline:
                    return False
                examined += 1
                try:
                    diff = run('show','--format=','--no-renames','--no-ext-diff','--no-textconv','-U0',sha,'--',path)
                    matches = list(owned_diff(diff,source(sha+'^',path),source(sha,path),names))
                except (TimeoutError, subprocess.TimeoutExpired): return False
                except (OSError, subprocess.SubprocessError, UnicodeError, SyntaxError, ValueError):
                    incomplete = True
                    continue
                if not matches: continue
                entry = groups.setdefault(sha,dict(sha=sha,subject=subject,committed_epoch=stamp,jira_keys=key_pattern.findall(subject),matches=[]))
                # Replace duplicate lexical evidence with assignment-owned evidence so
                # both sides of a transition share the same verified hunk identity.
                for hunk,line,name in matches:
                    base = hunk.split(' [CI_ASSIGNMENT_OWNER:',1)[0]
                    entry['matches'] = [m for m in entry['matches'] if not (m['path']==path and m['line']==line and m['hunk'].split(' [CI_',1)[0]==base and m['matched_symbol']==name)]
                    p = PurePosixPath(path.lower())
                    is_test = any(x in {'test','tests','testing','fixtures','mocks','benchmarks'} for x in p.parts[:-1]) or p.stem.startswith('test_') or p.stem.endswith('_test') or p.stem in {'tests','conftest'}
                    entry['matches'].append(dict(path=path,hunk=hunk,line=line,kind='TEST_REFERENCE' if is_test else 'ASSIGNMENT_CANDIDATE',matched_symbol=name,name_variant_candidate=name!=names[0]))
        finally:
            rows.close()
    return not incomplete


def recover_scoped(db,key,groups,names,file_rows,jira_only,key_pattern,scoped,budget=20,max_commits=1500,max_rows=500000):
    """Recover class-owned multiline assignments from existing indexed hunks.

    Seed only proven assignment declarations; keyword arguments and references
    do not cause whole-file history scans. Reuse the class verifier's batched
    blob cache; no Git diff subprocess for each historical file.
    """
    canonical=names[0] if names else ''
    names=set(names)
    deadline=monotonic()+budget
    incomplete=False
    paths=set()
    for sha,c in groups.items():
        for m in c['matches']:
            if m['kind']!='ASSIGNMENT_CANDIDATE' or m['path'] in paths or not m['path'].endswith('.py'): continue
            if monotonic()>=deadline or scoped.remaining<=0:return False
            try:
                if scoped.assignment_names(sha,m['path'],m['hunk'],m['line'],names):
                    paths.add(m['path'])
            except (OSError,subprocess.SubprocessError,UnicodeError,SyntaxError,ValueError,RecursionError):
                incomplete=True
    examined=rows_examined=0
    for path in sorted(paths):
        rows=file_rows(db,key,path)
        seen=set()
        try:
            for sha,subject,stamp,_,hunk,line in rows:
                if jira_only and not key_pattern.search(subject):continue
                rows_examined+=1
                if sha not in seen:
                    seen.add(sha);examined+=1
                if examined>max_commits or rows_examined>max_rows or monotonic()>=deadline or scoped.remaining<=0:return False
                try:
                    owned=scoped.assignment_names(sha,path,hunk,line,names)
                except (OSError,subprocess.SubprocessError,UnicodeError,SyntaxError,ValueError,RecursionError):
                    incomplete=True;continue
                for name in sorted(owned):
                    c=groups.setdefault(sha,dict(sha=sha,subject=subject,committed_epoch=stamp,jira_keys=key_pattern.findall(subject),matches=[]))
                    base=hunk.split(' [CI_',1)[0]
                    if any(m['path']==path and m['line']==line and m['hunk'].split(' [CI_',1)[0]==base and m['matched_symbol']==name for m in c['matches']):continue
                    p=PurePosixPath(path.lower())
                    test=any(x in {'test','tests','testing','fixtures','mocks','benchmarks'} for x in p.parts[:-1]) or p.stem.startswith('test_') or p.stem.endswith('_test') or p.stem in {'tests','conftest'}
                    m=dict(path=path,hunk=hunk+' [CI_ASSIGNMENT_OWNER:'+name+']',line=line,kind='TEST_REFERENCE' if test else 'ASSIGNMENT_CANDIDATE',matched_symbol=name,name_variant_candidate=name!=canonical)
                    if scoped.verify_record(sha,m):
                        c['matches'].append(m)
        finally:
            rows.close()
    return not incomplete
