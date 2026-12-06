from services.agent.traceability import parse_question

def test_history_intent():
    assert parse_question('Find all historical Git commits related to Person.update page 2.') == ('symbol','Person.update',2)

def test_jira_intent():
    assert parse_question('Trace org-12') == ('jira','ORG-12',1)
    assert parse_question('Trace org-12 and org-13')[0]=='requirements'
