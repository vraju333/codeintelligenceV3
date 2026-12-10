import sys
from contextlib import contextmanager
from types import SimpleNamespace
import pytest
from services.agent import compact_history_index as index


def test_resume_and_atomic_visibility(monkeypatch, tmp_path):
    stored = {'old': True}
    published = ['oldrefs']
    writes = []
    class Connection:
        def __init__(self):
            self.pending = stored.copy()
            self.ref = published[0]
        def exec_driver_sql(self, sql, args=()):
            if 'SELECT refs FROM' in sql:
                return SimpleNamespace(scalar=lambda: self.ref)
            if 'SELECT EXISTS' in sql:
                return SimpleNamespace(scalar=lambda: False)
            if 'SELECT sha FROM' in sql:
                return SimpleNamespace(scalars=lambda: list(self.pending))
            if 'SET reachable=' in sql:
                self.pending = {sha: sha in args[0] for sha in self.pending}
            if 'INSERT INTO ci_history_meta' in sql:
                self.ref = args[1]
        def commit(self):
            stored.clear(); stored.update(self.pending); published[0] = self.ref
        def rollback(self):
            self.pending = stored.copy(); self.ref = published[0]
    @contextmanager
    def connect():
        yield Connection()
    @contextmanager
    def sources(project):
        yield SimpleNamespace(load=None, hits=0)
    monkeypatch.setitem(sys.modules, 'database', SimpleNamespace(engine=SimpleNamespace(connect=connect)))
    monkeypatch.setattr(index, 'ensure_schema', lambda: None)
    monkeypatch.setattr(index, 'refs', lambda p: 'newrefs')
    monkeypatch.setattr(index, 'HistoricalSources', sources)
    monkeypatch.setattr(index, 'git', lambda *a: 'a\t1\tA\nb\t2\tB' if a[1]=='log' else '')
    monkeypatch.setattr(index, 'annotate', lambda *a: [])
    monkeypatch.setenv('CI_HISTORY_BATCH_SIZE', '1')
    fail = [True]
    def write(db, key, sha, *args):
        writes.append(sha)
        db.pending[sha] = False
        if sha == 'b' and fail[0]:
            raise RuntimeError('interrupted')
        return 0, 0
    monkeypatch.setattr(index, '_write_new_commit', write)
    with pytest.raises(RuntimeError):
        index.build(tmp_path)
    assert stored == {'old': True, 'a': False}
    assert published == ['oldrefs']
    fail[0] = False
    assert index.build(tmp_path) is False
    assert writes == ['a', 'b', 'b']
    assert stored == {'old': False, 'a': True, 'b': True}
    assert published == ['newrefs']
    assert index.build(tmp_path) is True
