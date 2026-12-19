"""Read-only, bounded Git evidence for displayed historical results."""
import subprocess
from time import monotonic


def attach_diffs(project, commits, limit=100000, max_paths=40, commit_budget=250000, budget=None):
    deadline = None if budget is None else monotonic()+budget
    for commit in commits:
        paths = sorted({m['path'] for m in commit.get('matches', [])} | {f['path'] for f in commit.get('files', [])})
        commit['git_diffs'] = []
        if len(paths)>max_paths:
            commit['git_diff_paths_truncated']=len(paths)-max_paths
        remaining=commit_budget
        for path in paths[:max_paths]:
            if remaining<=0:
                commit['git_diffs'].append(dict(path=path,status='UNAVAILABLE',reason='Commit diff display budget exceeded'))
                continue
            seconds = 5 if deadline is None else min(5,deadline-monotonic())
            if seconds<=0:
                commit['git_diffs'].append(dict(path=path,status='UNAVAILABLE',reason='History patch time budget exceeded'))
                continue
            try:
                raw = subprocess.check_output(['git','--literal-pathspecs','-C',str(project),'show','--format=','--no-ext-diff','--no-textconv',commit['sha'],'--',path], timeout=seconds, stderr=subprocess.DEVNULL)
                displayed=min(limit,remaining)
                commit['git_diffs'].append(dict(path=path, diff=raw[:displayed].decode('utf-8',errors='replace'), truncated=len(raw)>displayed,status='AVAILABLE'))
                remaining-=min(len(raw),displayed)
            except (OSError, subprocess.SubprocessError):
                commit['git_diffs'].append(dict(path=path,status='UNAVAILABLE',reason='Git patch retrieval failed or timed out'))
