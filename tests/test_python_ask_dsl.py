from services.agent.python_ask_dsl import compile_query,row_match

def test_scope():
    assert compile_query('ORG-8 git commits please',('jira','ORG-8',1)).sources==('GIT','JIRA')
    assert compile_query('mapping documents for primaryEmail please',('requirements','',1)).target=='primaryEmail'
    assert compile_query('test cases for primaryEmail please',('requirements','',1)).sources==('QA',)
    assert compile_query('historical changes',('symbol','primaryEmail',1)).sources==('GIT',)
    assert compile_query('implemented?',('requirements','ORG-8',1),True).intent=='requirement_gap_analysis'

def test_rows():
    assert row_match({'Mapping ID':'1','Source attribute':'primary_email'},'primaryEmail','MAPPING')=='DIRECT'
    assert row_match({'Mapping ID':'2','Source attribute':'secondaryEmail','Transformation / constraint':'Must differ from primaryEmail'},'primaryEmail','MAPPING')=='DEPENDENT'
    assert row_match({'Mapping ID':'3','Source attribute':'backupEmail'},'primaryEmail','MAPPING') is None
    assert row_match({'Test ID':'1','Scenario':'Missing primary'},'primaryEmail','QA',True)=='REQUIREMENT_REFERENCE'
    assert row_match({'Mapping ID':'1'},'primaryEmail','QA',True) is None

def test_mapping_paraphrases():
    for noun in ('mapping','mapping document','mapping documents','mapping rule','mapping rows','mappings'):
        for connector in ('of','for','related to'):
            for target in ('primary email','postal_code','accountType'):
                plan=compile_query(f'{noun} {connector} {target} please',('requirements','',1))
                assert (plan.intent,plan.target,plan.sources)==('attribute_mapping',target,('MAPPING',))


def test_jira_only_scope(monkeypatch):
    # Mixed and general requests use the configured LLM; isolate provider availability.
    monkeypatch.setattr("services.agent.python_intent.classify", lambda q: dict(intent="requirements", target="email domain restriction"))
    for question in ('jira details of email domain restriction', 'Show JIRAs related to email domain restriction', 'get jira tickets for email domain restriction please', 'JIRA issues about email domain restriction'):
        plan=compile_query(question,('requirements',question,1))
        assert (plan.intent,plan.target,plan.sources)==('requirements','email domain restriction',('JIRA',))
    assert compile_query('jira details of ORG-8',('requirements','',1)).target=='ORG-8'
    assert compile_query('complete details of email domain restriction',('requirements','',1)).sources==('JIRA','DOCUMENTS')
    assert compile_query('jira details of email domain restriction and QA test cases',('requirements','',1)).sources==('JIRA','DOCUMENTS')
    assert compile_query('jira details of email domain restriction',('requirements','',1),True).sources==('JIRA','DOCUMENTS','SOURCE_CODE')
    assert compile_query('mapping details of primary email',('requirements','',1)).sources==('MAPPING',)


def test_unavailable_intent_is_explicit(monkeypatch):
    def unavailable(q): raise OSError('provider unavailable')
    monkeypatch.setattr('services.agent.python_intent.classify',unavailable)
    assert compile_query('inspect field',('requirements','inspect field',1)).intent=='intent_unavailable'
