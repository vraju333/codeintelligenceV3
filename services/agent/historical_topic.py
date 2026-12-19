"""Rank indexed commit subjects using lexical coverage; not semantic embeddings."""
import re
import subprocess
from time import monotonic
from services.agent.history_index import location, refs, KEY
from services.agent import compact_history_index as index

def attach_topic_patches(project, commits, max_bytes=150000, budget=20):
    """Read real commit-parent diffs only for the displayed topic candidates."""
    deadline=monotonic()+budget
    for c in commits:
        try:
            remaining=deadline-monotonic()
            if remaining<=0: raise TimeoutError('Topic patch budget exceeded')
            raw=subprocess.check_output(['git','-C',str(project),'show','--format=','--root','--diff-merges=first-parent',
                '--no-ext-diff','--no-textconv','--no-color',c['sha'],'--'],stderr=subprocess.DEVNULL,timeout=min(5,remaining))
            c['git_diffs']=[dict(path='Commit patch',status='AVAILABLE',diff=raw[:max_bytes].decode('utf-8',errors='replace'),truncated=len(raw)>max_bytes)]
        except (OSError,subprocess.SubprocessError,ValueError):
            c['git_diffs']=[dict(path='Commit patch',status='UNAVAILABLE',reason='Unable to read commit-parent patch within display budget')]


def search_topic(project, target, page=1):
    from database import engine
    terms=set(re.findall(r'[a-z0-9]+',target.lower()))
    key,snapshot=location(project),refs(project)
    index.ensure_schema()
    with engine.begin() as db:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))',(key,))
        if not index.current(db,key,snapshot): return dict(status='INDEX_REQUIRED',commits=[])
        candidates=[]
        for sha,subject,stamp in db.exec_driver_sql('SELECT sha,subject,committed_epoch FROM ci_history_commits WHERE project_key=%s AND reachable',(key,)):
            words=set(re.findall(r'[a-z0-9]+',subject.lower()))
            score=len(terms & words)
            if score and score>=min(2,len(terms)):
                candidates.append((score,stamp or 0,sha,subject))
    if refs(project)!=snapshot: return dict(status='INDEX_REQUIRED',commits=[])
    candidates.sort(reverse=True)
    commits=[dict(sha=sha,subject=subject,committed_epoch=stamp,jira_keys=KEY.findall(subject),matched_terms=score) for score,stamp,sha,subject in candidates[(page-1)*10:page*10]]
    attach_topic_patches(project,commits)
    return dict(status='FOUND' if candidates else 'NOT_FOUND',commits=commits,total_commits=len(candidates),page=page,page_size=10,has_next=page*10<len(candidates),scope='Lexical commit subject candidates; actual commit-parent patches, not verified topic-specific implementation')
