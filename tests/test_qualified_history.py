import json
import zlib
from services.agent.python_history_search import classify, qualified_history_rows


def test_nested_owner_boundaries():
    for owner in ('Signal.send_robust.asend', 'Signal.send_robust.asend.inner'):
        hunk = f'[CI_AST_BODY:asend] [CI_AST_OWNER:{owner}]'
        assert classify('dispatcher.py', hunk, '+    await helper()', 'Signal.send_robust') == 'AST_METHOD_BODY_CHANGE'
    for owner in ('Signal.send.asend', 'Signal.send_robust_extra.asend', 'Other.send_robust.asend'):
        assert classify('dispatcher.py', f'[CI_AST_OWNER:{owner}]', '+    await helper()', 'Signal.send_robust') is None


def test_nested_only_payload_selection():
    hunk = '[CI_AST_BODY:asend] [CI_AST_OWNER:Signal.send_robust.asend]'
    other = '[CI_AST_BODY:asend] [CI_AST_OWNER:Signal.send.asend]'
    payload = zlib.compress(json.dumps([(hunk, '+ await helper()'), (other, '+ await helper()')]).encode())
    class Rows(list):
        def close(self):
            self.closed = True
    rows = Rows([('sha', 'subject', 1, 'dispatcher.py', payload)])
    class DB:
        def execution_options(self, **kwargs):
            return self
        def exec_driver_sql(self, sql, params):
            assert params == ('Signal.send_robust', 'project')
            assert 'p.owner=%s' in sql
            assert 'c.reachable' in sql
            return rows
    assert list(qualified_history_rows(DB(), 'project', 'Signal.send_robust')) == [('sha', 'subject', 1, 'dispatcher.py', hunk, '+ await helper()')]
    assert rows.closed


def test_owner_prefixes_preserve_nested_only_and_boundaries():
    from services.agent.qualified_owner_index import owner_prefixes
    evidence = [('[CI_AST_OWNER:Signal.send_robust.asend.inner]', '+ await helper()'),
                ('[CI_AST_OWNER:Other.send_robust]', '+ pass'), ('no owner', '+ pass')]
    assert owner_prefixes(evidence) == {'Signal', 'Signal.send_robust', 'Signal.send_robust.asend', 'Signal.send_robust.asend.inner', 'Other', 'Other.send_robust'}


def test_backfill_and_reuse():
    from services.agent.qualified_owner_index import ensure_ready
    from contextlib import contextmanager
    class Result:
        def __init__(self, value=None): self.value = value
        def scalar(self): return self.value
        def fetchall(self): return self.value
    class DB:
        snapshot = None
        connection = None
        def __init__(self):
            from types import SimpleNamespace
            self.connection = SimpleNamespace(driver_connection=self)
            self.writes = []
            self.scans = 0
        def execution_options(self, **kwargs): return self
        def exec_driver_sql(self, sql, params):
            if sql.startswith('SELECT refs'): return Result(self.snapshot)
            if sql.startswith('SELECT f.id'):
                self.scans += 1
                return Result([(7, zlib.compress(json.dumps([('[CI_AST_OWNER:A.b.inner]', '+ pass')]).encode()))] if params[1] == 0 else [])
            if sql.startswith('INSERT INTO ci_history_owner_meta'): self.snapshot = params[1]
            return Result()
        @contextmanager
        def cursor(self): yield self
        @contextmanager
        def copy(self, sql): yield self
        def write_row(self, row): self.writes.append(row)
    db = DB()
    ensure_ready(db, 'project', 'snapshot')
    assert db.writes == [(7,), ('A',7), ('A.b',7), ('A.b.inner',7)]
    assert db.scans == 2
    ensure_ready(db, 'project', 'snapshot')
    assert db.scans == 2
