"""Compare two exact JIRA-linked Git snapshots; no index changes."""
import subprocess
import time
from services.agent.history_index import KEY

MAX_PATCH = 150000
MAX_CANDIDATES = 100
# Additional per-ticket evidence is bounded independently of the range patch.
MAX_TICKET_PATCHES = 40
MAX_TICKET_PATCH_BYTES = 300000
MAX_FILE_PATCH = 30000
MAX_TICKET_EVIDENCE_SECONDS = 15


def name_status(raw):
    """Parse Git's NUL-separated name-status records, including rename paths."""
    parts = raw.decode('utf-8').split('\0')
    if parts[-1] == '':
        parts.pop()
    output = []
    i = 0
    while i < len(parts):
        status = parts[i]
        path = parts[i + 1]
        i += 2
        item = dict(status=status, path=path)
        if status[0] in ('R', 'C'):
            item.update(old_path=path, path=parts[i])
            i += 1
        output.append(item)
    return output


def ticket_file_comparison(git, candidates, keys, *, include_patches=True):
    """File overlap across all verified ticket candidates, not one range page.

    Use each commit's first-parent changes, with renames represented as old
    and new paths. No inference of downstream impact or test execution.
    """
    result = dict(status='UNAVAILABLE', by_jira={}, common_files=[], unique_files={})
    cache = {}
    remaining = MAX_TICKET_PATCH_BYTES
    patches = 0
    deadline = time.monotonic() + MAX_TICKET_EVIDENCE_SECONDS
    try:
        for key in keys:
            by_path = {}
            for c in candidates[key]:
                sha = c['sha']
                if sha not in cache:
                    if time.monotonic() >= deadline:
                        raise ValueError('Ticket file enumeration budget exceeded')
                    rows = name_status(git('show','--format=','--root','--diff-merges=first-parent',
                                           '--name-status','-z','--no-renames','--no-ext-diff',
                                           '--no-textconv',sha,'--',timeout=min(5,max(.01,deadline-time.monotonic()))))
                    cache[sha] = [dict(f, sha=sha, subject=c['subject']) for f in rows]
                for item in cache[sha]:
                    by_path.setdefault(item['path'], []).append(item)
            result['by_jira'][key] = by_path
        a, b = (set(result['by_jira'][k]) for k in keys)
        result.update(status='FOUND', common_files=sorted(a & b),
                      unique_files={keys[0]:sorted(a-b),keys[1]:sorted(b-a)})
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return dict(status='UNAVAILABLE', reason='Unable to establish complete ticket file membership.')

    if not include_patches:
        return result

    # Read common files first; then unique files. Each file patch is a real
    # Git show against the named commit's first parent, never a net diff.
    for path in result['common_files'] + sorted(a ^ b):
        for key in keys:
            for item in result['by_jira'][key].get(path, []):
                if 'patch_status' in item:
                    continue
                if patches >= MAX_TICKET_PATCHES or remaining <= 0 or time.monotonic() >= deadline:
                    item.update(patch_status='UNAVAILABLE', reason='Ticket patch display budget exceeded.')
                    continue
                patches += 1
                try:
                    # --literal-pathspecs protects wildcard characters in paths.
                    raw = git('--literal-pathspecs','show','--format=','--root',
                              '--diff-merges=first-parent','--no-renames','--no-ext-diff',
                              '--no-textconv','--no-color',item['sha'],'--',path,timeout=min(5,max(.01,deadline-time.monotonic())))
                    size = min(remaining, MAX_FILE_PATCH)
                    item.update(patch_status='AVAILABLE', diff=raw[:size].decode('utf-8',errors='replace'),
                                truncated=len(raw)>size)
                    remaining -= min(len(raw),size)
                except (OSError, ValueError, subprocess.SubprocessError):
                    item.update(patch_status='UNAVAILABLE', reason='Could not read commit-parent patch.')
    return result


def compare_jiras(repo, first, second, page=1, *, ticket_scope_only=False):
    keys = (first, second)
    result=dict(status='UNAVAILABLE',commits=[],total_commits=0,page=page,page_size=10,has_next=False,
                comparison_scope='Latest unambiguous ticket commits reachable from committed HEAD. Range excludes the earlier endpoint and includes the later endpoint; net diff compares their trees.',
                comparison=dict(requested_jira_keys=list(keys)))
    comparison=result['comparison']
    def git(*args, timeout=25):
        return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.DEVNULL,timeout=timeout)
    def ancestor(a,b):
        run=subprocess.run(['git','-C',str(repo),'merge-base','--is-ancestor',a,b],capture_output=True,timeout=10)
        if run.returncode not in (0,1): raise ValueError('Unable to establish ancestry')
        return run.returncode==0
    def rows(raw):
        for line in raw.decode('utf-8',errors='replace').splitlines():
            sha,stamp,subject=line.split('\0',2)
            yield dict(sha=sha,committed_epoch=int(stamp),subject=subject,jira_keys=KEY.findall(subject))
    if first==second or not all(KEY.fullmatch(k) for k in keys):
        result['status']='INVALID_TICKETS'
        return result
    try:
        head=git('rev-parse','HEAD').decode().strip()
        comparison['head']=head
        # Use explicit subject key boundaries, not accidental prefixes or commit dates.
        raw=git('log','--topo-order','--format=%H%x00%ct%x00%s','--fixed-strings','--grep='+first,'--grep='+second,head,'--')
        candidates={k:[] for k in keys}
        for commit in rows(raw):
            for key in keys:
                if key in commit['jira_keys']: candidates[key].append(commit)
        comparison['ticket_commits']={k:dict(count=len(v),candidates=v[:MAX_CANDIDATES],truncated=len(v)>MAX_CANDIDATES) for k,v in candidates.items()}
        if any(not v for v in candidates.values()):
            result['status']='TICKET_COMMITS_NOT_FOUND'
            comparison['missing_jira_keys']=[k for k,v in candidates.items() if not v]
            return result
        if any(len(v)>MAX_CANDIDATES for v in candidates.values()):
            result['status']='AMBIGUOUS_BOUNDARY'
            comparison['reason']='Ticket has too many candidate commits to verify a unique latest boundary.'
            return result
        if ticket_scope_only:
            # New symbol/QA comparison needs ticket membership, not an expensive
            # interval scan or display patches. Existing range API is unchanged.
            comparison['ticket_file_comparison']=ticket_file_comparison(git,candidates,keys,include_patches=False)
            result.update(status='FOUND',comparison_scope='Verified exact ticket commit membership from committed HEAD; no intervening range requested.')
            return result
        endpoints=[]
        for key, commits in candidates.items():
            latest=commits[0]  # topological order, verify all other candidates are ancestors
            if not all(ancestor(c['sha'],latest['sha']) for c in commits[1:]):
                result['status']='AMBIGUOUS_BOUNDARY'
                comparison['reason']='Ticket '+key+' has incomparable commits on merged branches.'
                return result
            endpoints.append(dict(latest,jira_id=key))
        a,b=endpoints
        if ancestor(a['sha'],b['sha']):
            older,newer=a,b
        elif ancestor(b['sha'],a['sha']):
            older,newer=b,a
        else:
            result['status']='AMBIGUOUS_BOUNDARY'
            comparison['reason']='Ticket boundaries are on incomparable branches; no single chronological range.'
            return result
        comparison.update(start=older,end=newer,reversed_order=older['jira_id']!=first)
        interval=older['sha']+'..'+newer['sha']
        commits=list(rows(git('log','--topo-order','--format=%H%x00%ct%x00%s',interval,'--')))
        selected=commits[(page-1)*10:page*10]
        for commit in selected:
            # Real per-commit patch against first parent (root handled by --root).
            patch=git('show','--format=','--root','--diff-merges=first-parent','--no-ext-diff','--no-textconv',commit['sha'],'--')
            commit['git_diffs']=[dict(path='Commit patch',status='AVAILABLE',diff=patch[:MAX_PATCH].decode('utf-8',errors='replace'),truncated=len(patch)>MAX_PATCH)]
        patch=git('diff','--no-ext-diff','--no-textconv','--find-renames',older['sha'],newer['sha'],'--')
        comparison.update(diff=patch[:MAX_PATCH].decode('utf-8',errors='replace'),truncated=len(patch)>MAX_PATCH,
                          changed_files=git('diff','--name-status','--find-renames',older['sha'],newer['sha'],'--').decode('utf-8',errors='replace').splitlines())
        result.update(status='FOUND',commits=selected,total_commits=len(commits),has_next=page*10<len(commits))
        # Supplemental grouping must not invalidate already-established range evidence.
        try:
            comparison['file_changes'] = name_status(git('diff','--name-status','-z','--find-renames',older['sha'],newer['sha'],'--'))
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            comparison['file_changes_status'] = 'UNAVAILABLE'
        comparison['ticket_file_comparison'] = ticket_file_comparison(git,candidates,keys)
    except (OSError,ValueError,subprocess.SubprocessError):
        result['status']='UNAVAILABLE'
        comparison['reason']='Could not read complete Git boundary evidence.'
    return result
