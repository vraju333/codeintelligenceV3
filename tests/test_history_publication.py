import sys
from contextlib import contextmanager
from types import SimpleNamespace
import pytest
from services.agent import compact_history_index as index
from services.agent import traceability


class FakeEngine:
    def __init__(self):
        self.committed = {'refs': 'old', 'reachable': True}
        self.rollbacks = 0

    @contextmanager
    def connect(self):
        engine = self
        class Connection:
            def exec_driver_sql(self, sql, args=()):
                if 'SELECT EXISTS' in sql:
                    return SimpleNamespace(scalar=lambda: False)
                if 'SELECT refs FROM' in sql:
                    return SimpleNamespace(scalar=lambda: engine.committed['refs'])
                if 'SELECT sha FROM' in sql:
                    return SimpleNamespace(scalars=lambda: ['oldsha'])
            def commit(self):
                pass
            def rollback(self):
                engine.rollbacks += 1
        yield Connection()

    @contextmanager
    def begin(self):
        pending = self.committed.copy()
        def execute(sql, args=()):
            if 'SELECT refs FROM' in sql:
                return SimpleNamespace(scalar=lambda: pending['refs'])
            if 'SELECT sha FROM' in sql:
                return SimpleNamespace(scalars=lambda: ['oldsha'])
            if 'SET reachable=false' in sql:
                pending['reachable'] = False
            if 'SET reachable=true' in sql:
                pending['reachable'] = True
            if 'INSERT INTO ci_history_meta' in sql:
                pending['refs'] = args[1]
            if 'SELECT sha,subject,committed_epoch' in sql:
                return [('oldsha', 'ORG-8 initial', 1)] if pending['reachable'] else []
            if 'SELECT path,payload' in sql:
                return []
            return None
        try:
            yield SimpleNamespace(exec_driver_sql=execute)
        except Exception:
            self.rollbacks += 1
            raise
        else:
            self.committed = pending


def setup(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setitem(sys.modules, 'database', SimpleNamespace(engine=engine))
    monkeypatch.setattr(index, 'ensure_schema', lambda: None)
    monkeypatch.setattr(index, 'refs', lambda p: 'new')
    monkeypatch.setattr(index, 'HistoricalSources', lambda p: fake_sources())
    return engine


@contextmanager
def fake_sources():
    yield SimpleNamespace(load=None, hits=0)


def test_failed_build_preserves_publication(monkeypatch, tmp_path):
    engine = setup(monkeypatch)
    def git(*args):
        if args[1] == 'log':
            return 'oldsha\t1\tORG-8 initial\nnewsha\t2\tORG-8 new'
        raise RuntimeError('simulated extraction failure')
    monkeypatch.setattr(index, 'git', git)
    with pytest.raises(RuntimeError):
        index.build(tmp_path)
    assert engine.committed == {'refs': 'old', 'reachable': True}
    assert engine.rollbacks == 1


def test_stale_jira_evidence_is_retained(monkeypatch, tmp_path):
    setup(monkeypatch)
    monkeypatch.setattr(traceability, 'refs', lambda p: 'new')
    result = traceability.jira_history(tmp_path, 'ORG-8')
    assert result['status'] == 'STALE'
    assert [c['sha'] for c in result['commits']] == ['oldsha']
