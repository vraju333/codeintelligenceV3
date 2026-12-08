from services.knowledge.cross_source_relevance import linked_candidates
from services.knowledge.business_evidence import select_evidence
from services.agent.config_dependencies import imported_constants
import subprocess

def test_explicit_document_links_restore_missing_ticket():
    rows=[dict(jira_id='X-1',requirement='Six digits'),dict(jira_id='X-2',requirement='Country-specific postal code')]
    docs=[dict(content='REQ-2 | International postal codes (X-2)\nIndia six digits; US five digits.')]
    assert [r['jira_id'] for r in linked_candidates('Postal code rules for India and US',rows,rows[:1],docs)]==['X-2']

def test_mapping_links_and_context_exclusion():
    docs=[dict(content='Worksheet: Mapping; Row: 2\n{"Source attribute":"primaryEmail","JIRA":"X-1, X-3"}'),dict(content='1. Scope\nPrimary email X-99')]
    rows=[dict(jira_id=k,requirement='Email rule') for k in ('X-1','X-3','X-99')]
    result=linked_candidates('Primary email validation',rows,rows[:1],docs)
    assert {r['jira_id'] for r in result}=={'X-1','X-3'}
    assert len(select_evidence('Primary email validation',docs,result))==1

def test_imported_constant(tmp_path):
    subprocess.run(['git','init','-q',str(tmp_path)],check=True)
    (tmp_path/'schema.py').write_text('from config import LIMIT\nclass Request:\n    def validate(self, value):\n        return value < LIMIT\n')
    subprocess.run(['git','-C',str(tmp_path),'add','schema.py'],check=True)
    subprocess.run(['git','-C',str(tmp_path),'-c','user.name=Test','-c','user.email=test@example.com','commit','-qm','fixture'],check=True)
    groups={'a':{'matches':[dict(path='schema.py',hunk='[CI_AST_OWNER:Request.validate]',kind='VALIDATOR_ASSOCIATION')]}}
    assert imported_constants(tmp_path,groups)==[('config.py','LIMIT','schema.py','Request.validate')]
