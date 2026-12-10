import pytest
from services.agent.change_classification import classify_owner, enrich_page, UNKNOWN

BASE = '''class QuerySet:
    def filter(self, *args, **kwargs):
        """Returns results."""
        # old comment
        return self.call('filter', *args, **kwargs)
'''

@pytest.mark.parametrize('old,new,label', [
    ("'filter'", '"filter"', 'FORMATTING_ONLY'),
    ('Returns results.', 'Return results.', 'DOCSTRING_ONLY'),
    ('# old comment', '# new comment', 'COMMENT_ONLY'),
    ('*args, **kwargs)', 'args, kwargs)', 'FUNCTIONAL_CHANGE_CANDIDATE'),
    ('def filter(self, *args, **kwargs):', 'def filter(self, *args, extra=None, **kwargs):', 'DECLARATION_CHANGE'),
])
def test_classification(old,new,label):
    # Only replace the return expression for the functional case.
    changed = BASE.replace(old,new) if label != 'FUNCTIONAL_CHANGE_CANDIDATE' else BASE.replace("self.call('filter', *args, **kwargs)", "self.call('filter', args, kwargs)")
    assert classify_owner(BASE, changed, 'QuerySet.filter') == label


def test_unknown_legacy_and_ambiguous():
    assert classify_owner(BASE, BASE+'\nraise TypeError, "old"', 'QuerySet.filter') == UNKNOWN
    assert classify_owner(BASE, BASE, 'Other.filter') == UNKNOWN
    assert classify_owner(BASE+BASE, BASE, 'QuerySet.filter') == UNKNOWN


def test_budget_preserves_evidence():
    match = {'path':'query.py','hunk':'[CI_AST_OWNER:QuerySet.filter]','line':'+ return 1','kind':'AST_METHOD_BODY_CHANGE'}
    commit = {'sha':'abc','matches':[match]}
    enrich_page('unused', [commit], budget=0)
    assert match['kind'] == 'AST_METHOD_BODY_CHANGE'
    assert match['change_classification'] == commit['change_classification'] == UNKNOWN


def test_git_snapshots(tmp_path):
    import subprocess
    def git(*args):
        return subprocess.check_output(['git','-C',str(tmp_path),*args], text=True).strip()
    git('init','-q'); git('config','user.name','Test'); git('config','user.email','test@example.com')
    path = tmp_path/'query.py'
    path.write_text(BASE); git('add','query.py'); git('commit','-qm','initial')
    path.write_text(BASE.replace('Returns results.', 'Return results.')); git('commit','-qam','docstring')
    match = {'path':'query.py','hunk':'[CI_AST_OWNER:QuerySet.filter]','line':'+ Return results.','kind':'AST_METHOD_BODY_CHANGE'}
    commit = {'sha':git('rev-parse','HEAD'),'matches':[match]}
    enrich_page(tmp_path,[commit])
    assert commit['change_classification'] == match['change_classification'] == 'DOCSTRING_ONLY'
    assert match['kind'] == 'AST_METHOD_BODY_CHANGE'
