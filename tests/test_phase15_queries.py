from services.agent.python_ask_dsl import compile_query
from services.agent.phase15_queries import source_references
import subprocess

def test_routes():
    for q, expected in [
        ('Show me the complete history of prohibited.example','literal_history'),
        ('Why was prohibited.example removed?','removal_reason'),
        ('Is prohibited.example currently blocked?','current_domain'),
        ('Which methods are using BLOCKED_PRIMARY_EMAIL_DOMAINS?','symbol_references'),
        ('What functionality is impacted if I modify BLOCKED_PRIMARY_EMAIL_DOMAINS?','symbol_impact'),
        ('What is the difference between the two latest ORG-8 commits?','commit_comparison')]:
        assert compile_query(q,('requirements',q,1)).intent==expected

def test_head_reference(tmp_path):
    def git(*args): subprocess.check_call(['git','-C',str(tmp_path),*args])
    git('init'); git('config','user.email','test@example.com'); git('config','user.name','Test')
    (tmp_path/'schema.py').write_text('from config import BLOCKED as domains\nclass Validator:\n    def check(self, value):\n        return value in domains\n')
    git('add','.'); git('commit','-m','fixture')
    result=source_references(tmp_path,'BLOCKED')
    assert result['status']=='FOUND'
    assert result['references'][0]['owner']=='Validator.check'
