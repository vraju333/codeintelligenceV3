from services.agent.historical_structure import spans, annotate
from services.agent.python_history_search import classify
from services.agent.history_batch import HistoricalSources
from services.agent.history_index import git
import subprocess


def test_nested_owner():
    source='class A:\n    async def update(self):\n        return 1\nclass B:\n    def update(self):\n        return 2\n'
    assert [s[4] for s in spans(source,'.py')]==['A.update','B.update']
    assert classify('models.py','[CI_AST_BODY:update] [CI_AST_OWNER:A.update]','+ return 1','A.update')=='AST_METHOD_BODY_CHANGE'
    assert classify('models.py','[CI_AST_BODY:update] [CI_AST_OWNER:B.update]','+ return 2','A.update') is None
    assert classify('tests/test_models.py','[CI_AST_BODY:update]','+ return 1','update')=='TEST_REFERENCE'


def test_real_git(tmp_path):
    def run(*args):
        subprocess.run(['git','-C',str(tmp_path),*args],check=True,capture_output=True)
    run('init');run('config','user.email','test@example.com');run('config','user.name','Test')
    p=tmp_path/'models.py';p.write_text('class A:\n    def update(self):\n        return 1\n')
    run('add','.');run('commit','-m','ORG-1 initial')
    p.write_text('class A:\n    def update(self):\n        return 2\n');run('commit','-am','ORG-2 change')
    sha=git(tmp_path,'rev-parse','HEAD').strip()
    with HistoricalSources(tmp_path) as sources:
        rows=list(annotate(tmp_path,sha,git(tmp_path,'show','--format=','--unified=0',sha),git,sources.load))
        assert len(rows)==2
        assert all('[CI_AST_OWNER:A.update]' in h for _,h,_ in rows)
        assert all(classify(p,h,l,'A.update')=='AST_METHOD_BODY_CHANGE' for p,h,l in rows)
