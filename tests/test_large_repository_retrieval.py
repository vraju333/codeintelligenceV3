import subprocess
from services.agent.python_ask_dsl import compile_query
from services.agent.code_evidence_queries import source_references
from services.agent import python_intent

def test_fallback(monkeypatch):
    monkeypatch.setattr(python_intent,'classify',lambda q: dict(intent='symbol',target='retry_delay',owner='Task'))
    plan=compile_query('How did this field evolve?',('requirements','',1))
    assert (plan.intent,plan.target,plan.owner,plan.origin)==('symbol','retry_delay','Task','LLM')

def test_unavailable(monkeypatch):
    def fail(q): raise TimeoutError()
    monkeypatch.setattr(python_intent,'classify',fail)
    assert compile_query('unknown',('requirements','unknown',1)).intent=='intent_unavailable'

def test_large_repo(tmp_path):
    def git(*args): subprocess.check_call(['git','-C',str(tmp_path),*args],stdout=subprocess.DEVNULL)
    git('init'); git('config','user.email','test@example.com'); git('config','user.name','Test')
    for i in range(501): (tmp_path/f'a{i:04}.py').write_text('x=1\n')
    (tmp_path/'z.py').write_text('class Task:\n    def run(self):\n        return self.retry_delay\nclass Other:\n    def run(self):\n        return self.retry_delay\n')
    git('add','.'); git('commit','-m','fixture')
    result=source_references(tmp_path,'retry_delay','Task')
    assert result['status']=='FOUND' and result['candidate_files']==1
    assert [r['owner'] for r in result['references']]==['Task.run']
