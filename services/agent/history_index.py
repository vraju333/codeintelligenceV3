"""Local, incremental Git evidence index. Run offline with python -m services.agent.history_index PROJECT."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import time

EXT = ('*.py',)
TOKEN = re.compile(r'[\w$]+')
KEY = re.compile(r'\b[A-Z][A-Z0-9_]*-\d+\b')


def git(project, *args):
    timeout = int(os.getenv('CI_HISTORY_GIT_TIMEOUT_SECONDS', '300'))
    attempts = int(os.getenv('CI_HISTORY_GIT_ATTEMPTS', '3'))
    if timeout <= 0 or attempts <= 0:
        raise ValueError('Git timeout and attempts must be positive')
    command = ['git', '-C', str(project), *args]
    for attempt in range(1, attempts + 1):
        try:
            return subprocess.check_output(command, encoding='utf-8', errors='replace', timeout=timeout)
        except subprocess.TimeoutExpired:
            if attempt == attempts:
                raise
            print(f'Git timeout ({attempt}/{attempts}); retrying {args[0]}: {args}', flush=True)
            time.sleep(min(2 ** attempt, 10))


def location(project):
    root = os.path.normcase(str(Path(project).expanduser().resolve()))
    return hashlib.sha256(root.encode()).hexdigest()


def refs(project):
    return git(project,'for-each-ref','--format=%(objectname) %(refname)') + git(project,'rev-parse','HEAD')


def parse(diff):
    path = None; hunk = ''
    for line in diff.splitlines():
        if line.startswith('diff --git '): path = None
        elif line.startswith(('--- a/','+++ b/')): path = line[6:]
        elif line.startswith('@@'): hunk = line
        elif path and line.startswith(('+','-')):
            yield path,hunk,line


def build(project):
    from services.agent.compact_history_index import build as compact_build
    return compact_build(project)


if __name__ == '__main__':
    p = argparse.ArgumentParser(); p.add_argument('project'); build(p.parse_args().project)
