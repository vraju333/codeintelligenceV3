from services.agent.traceability import parse_question

def test_history_intent():
    assert parse_question('Find all historical Git commits related to Person.update page 2.') == ('symbol','Person.update',2)

def test_jira_intent():
    assert parse_question('Trace org-12') == ('jira','ORG-12',1)
    assert parse_question('Trace org-12 and org-13')[0]=='requirements'

def test_historical_attribute_intent():
    for question in (
        'Find historical changes to the primaryEmail attribute, excluding test-only references',
        'Find historical changes to the primaryEmail attribute',
        'Find historical changes to primaryEmail, excluding test-only references',
        'Find historical changes to primaryEmail',
    ):
        assert parse_question(question) == ('symbol', 'primaryEmail', 1)
    assert parse_question('Find historical changes to Person.update page 2.') == ('symbol', 'Person.update', 2)

def test_history_routing_regression():
    assert parse_question('Find historical JIRAs related to primaryEmail') == ('symbol_jira', 'primaryEmail', 1)
    assert parse_question('Find all historical Git commits related to primaryEmail') == ('symbol', 'primaryEmail', 1)
    assert parse_question('Trace ORG-6') == ('jira', 'ORG-6', 1)
    assert parse_question('Find requirements related to primary email validation')[0] == 'requirements'
    assert parse_question('Find historical changes to primaryEmail page 0')[0] == 'requirements'
