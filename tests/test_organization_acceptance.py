"""Optional real repository acceptance checks; no index writes or external LLM calls."""
import os
import subprocess
import pytest
from services.agent.code_evidence_queries import list_attributes, source_references
from services.agent.python_ask_dsl import compile_query, row_match
from services.agent.source_snapshot import attach_diffs
from services.agent.python_intent import validate

@pytest.fixture
def repo():
    path=os.environ.get('CI_ACCEPTANCE_REPO')
    if not path: pytest.skip('Set CI_ACCEPTANCE_REPO to Organization Details Git repository')
    return path

@pytest.mark.parametrize('question,output,expected',[
    ('What are the attributes available in Organization Details?',dict(intent='attribute_listing',target='*'),'attribute_listing'),
    ('Is organization code available in Organization Details?',dict(intent='current_attribute',target='organization code'),'current_attribute'),
    ('Is organization_code available in Organization Details?',dict(intent='current_attribute',target='organization_code'),'current_attribute'),
    ('Is organizationCode available in Organization Details?',dict(intent='current_attribute',target='organizationCode'),'current_attribute'),
    ('Is organization risk category available in Organization Details?',dict(intent='current_attribute',target='organization_risk_category'),'current_attribute'),
    ('What changes were made to organization code historically?',dict(intent='symbol',target='organization code'),'symbol'),
    ('When was organization code introduced?',dict(intent='symbol',target='organization code'),'symbol'),
    ('Which methods are using organization code?',dict(intent='symbol_references',target='organization code'),'symbol_references'),
    ('What is the impact if I modify organization code?',dict(intent='symbol_impact',target='organization code'),'symbol_impact'),
    ('What are the historical QA scenarios related to organization code?',dict(intent='qa_test_cases',target='organization code'),'qa_test_cases'),
    ('Are there any differences between Organization Details requirements and current implementation?',dict(intent='requirement_gap_analysis',target='Organization Details'),'requirement_gap_analysis'),
    ('Show me the source code evidence for organization code.',dict(intent='current_attribute',target='organization code'),'current_attribute'),
])
def test_mocked_routing(question,output,expected,monkeypatch):
    monkeypatch.setattr('services.agent.python_intent.classify',lambda q:output)
    plan=compile_query(question,('requirements',question,1))
    assert plan.intent==expected
    if expected in ('current_attribute','symbol','symbol_references','symbol_impact') and 'risk' not in question:
        assert plan.target=='organization_code'

def test_listing(repo):
    result=list_attributes(repo,'Organization')
    assert result['status']=='FOUND'
    assert 'organization_code' in {r['symbol'] for r in result['references']}
    assert all(r['owner']=='Organization' for r in result['references'])

@pytest.mark.parametrize('name',['organization code','organization_code','organizationCode'])
def test_current(repo,name):
    target=validate(dict(intent='current_attribute',target=name))[1]
    result=source_references(repo,target)
    assert result['status']=='FOUND'
    assert any(r['owner']=='Organization' and r['reference_kind']=='ASSIGNMENT' for r in result['references'])
    assert any(r['owner_kind']=='method' for r in result['references'])

def test_absent(repo):
    assert source_references(repo,'organization_risk_category')['status']=='NOT_FOUND'

def test_actual_git_diff(repo):
    raw=subprocess.check_output(['git','-C',repo,'log','--format=%H','-G','organization_code|organizationCode','--','models/organization.py'],text=True)
    commits=[dict(sha=sha,matches=[dict(path='models/organization.py')]) for sha in raw.splitlines()]
    assert commits
    attach_diffs(repo,commits)
    assert all(c['git_diffs'][0]['status']=='AVAILABLE' for c in commits)
    assert any('+    organization_code' in c['git_diffs'][0]['diff'] for c in commits)

def test_qa_filter():
    assert row_match({'Test ID':'1','Scenario':'Validate organization code'},'organization_code','QA')=='DIRECT'
    assert row_match({'Test ID':'2','Scenario':'Validate postal code'},'organization_code','QA') is None
