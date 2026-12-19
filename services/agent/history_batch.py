"""Bounded historical blob cache and persistent Git reader, with timed fallback."""
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from collections import OrderedDict
from pathlib import PurePosixPath
from services.agent.history_index import git
from services.agent.historical_structure import spans


class HistoricalSources:
    def __init__(self, project):
        self.project = project
        self.cache = OrderedDict()
        self.hits = 0
        self.process = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.timeout = int(os.getenv('CI_HISTORY_GIT_TIMEOUT_SECONDS', '300'))
        self.limit = max(1, int(os.getenv('CI_HISTORY_AST_CACHE_SIZE', '2048')))

    def __enter__(self):
        return self

    def _close_process(self):
        if self.process is not None:
            p, self.process = self.process, None
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()

    def __exit__(self, *args):
        self._close_process()
        self.executor.shutdown(wait=True)

    def _request(self, expression):
        if self.process is None:
            self.process = subprocess.Popen(['git', '-C', str(self.project), 'cat-file', '--batch'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p = self.process
        p.stdin.write(expression.encode('utf-8') + b'\n')
        p.stdin.flush()
        header = p.stdout.readline().split()
        if len(header) != 3 or header[1] != b'blob':
            raise ValueError('Git batch did not return a blob')
        size = int(header[2])
        data = p.stdout.read(size)
        if len(data) != size or p.stdout.read(1) != b'\n':
            raise EOFError('Incomplete Git blob')
        return header[0], data

    def read_blob(self, revision, path, *, deadline):
        """Reuse the read-only batch pipe for query-time source verification."""
        expression = revision + ':' + path
        from time import monotonic
        remaining = min(self.timeout, deadline-monotonic())
        if remaining <= 0:
            raise subprocess.TimeoutExpired("historical blob budget", remaining)
        if '\n' not in expression and '\r' not in expression:
            future = self.executor.submit(self._request, expression)
            try:
                return future.result(timeout=remaining)
            except (TimeoutError, OSError, ValueError, EOFError):
                if self.process is not None and self.process.poll() is None:
                    self.process.kill()
                try:
                    future.result()
                except Exception:
                    pass
                self._close_process()
        remaining = deadline-monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("historical blob budget", remaining)
        raw = subprocess.check_output(['git','-C',str(self.project),'show',expression],
                                      stderr=subprocess.DEVNULL,timeout=remaining)
        # Fallback cache identity is a content digest, not a Git object claim.
        import hashlib
        return hashlib.sha256(raw).hexdigest().encode(), raw

    def load(self, revision, path, *, qualified=False, deadline=None):
        from time import monotonic
        remaining = self.timeout if deadline is None else min(self.timeout, deadline-monotonic())
        if remaining < 0.1:
            raise subprocess.TimeoutExpired("historical blob budget", remaining)
        suffix = PurePosixPath(path).suffix
        expression = revision + ':' + path
        if '\n' in expression or '\r' in expression:
            return spans(git(self.project, 'show', expression), suffix, qualified) if deadline is None else spans(subprocess.run(["git", "-C", str(self.project), "show", expression], capture_output=True, check=True, timeout=max(0.001, deadline-monotonic())).stdout.decode("utf-8", "replace"), suffix, qualified)
        future = self.executor.submit(self._request, expression)
        try:
            oid, data = future.result(timeout=remaining)
        except (TimeoutError, OSError, ValueError, EOFError):
            # Kill the reader before waiting, so a blocked pipe read can exit.
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
            try:
                future.result()
            except Exception:
                pass
            self._close_process()
            return spans(git(self.project, 'show', expression), suffix, qualified) if deadline is None else spans(subprocess.run(["git", "-C", str(self.project), "show", expression], capture_output=True, check=True, timeout=max(0.001, deadline-monotonic())).stdout.decode("utf-8", "replace"), suffix, qualified)
        key = (oid, suffix, qualified)
        if key in self.cache:
            self.hits += 1
            self.cache.move_to_end(key)
            return self.cache[key]
        result = spans(data.decode('utf-8', errors='replace').replace('\r\n', '\n').replace('\r', '\n'), suffix, qualified)
        self.cache[key] = result
        if len(self.cache) > self.limit:
            self.cache.popitem(last=False)
        return result
