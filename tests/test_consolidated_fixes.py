import subprocess
from services.agent.python_intent import validate
from services.agent.python_ask_dsl import compile_query
from services.agent.code_evidence_queries import source_references
from services.agent.source_snapshot import attach_diffs
from services.knowledge.implementation_gap import compare_sources

def test_llm_current(monkeypatch):
    monkeypatch.setattr('services.agent.python_intent.classify',lambda q:dict(intent='current_attribute',target='Outer.Inner.item count'))
    plan=compile_query('inspect the current field',('requirements','inspect the current field',1))
    assert (plan.intent,plan.target,plan.owner)==('current_attribute','item_count','Outer.Inner')

def test_qa_and_gap_intent(monkeypatch):
    for intent in ('qa_test_cases','requirement_gap_analysis'):
        monkeypatch.setattr('services.agent.python_intent.classify',lambda q:dict(intent=intent,target='item count'))
        assert compile_query('inspect evidence',('requirements','inspect evidence',1)).intent==intent

def test_git_evidence(tmp_path):
    def git(*args): return subprocess.check_output(['git','-C',str(tmp_path),*args]).decode().strip()
    git('init');git('config','user.email','test@example.com');git('config','user.name','Test')
    p=tmp_path/'model.py';p.write_text('class Outer:\n    class Inner:\n        item_count: int = 1\nclass Other:\n    item_count = 9\n')
    git('add','.');git('commit','-m','initial');p.write_text(p.read_text().replace('int = 1','int = 2'));git('add','.');git('commit','-m','update')
    result=source_references(tmp_path,'itemCount','Outer.Inner')
    assert result['status']=='FOUND' and all(r['owner']=='Outer.Inner' for r in result['references'])
    commits=[dict(sha=git('rev-parse','HEAD'),matches=[dict(path='model.py')])];attach_diffs(tmp_path,commits)
    assert '-        item_count: int = 1' in commits[0]['git_diffs'][0]['diff']

def test_disjoint_configuration():
    req=[dict(requirement='Reject domains alpha.example.')]
    sources={'settings.py':'DENIED_DOMAINS: set = {"beta.example"}\nif domain in DENIED_DOMAINS: raise ValueError()'}
    assert compare_sources(req,sources)[0]['status']=='CONFIGURATION_GAP'
