import pytest
from services.agent.traceability import parse_question

@pytest.mark.parametrize('question, expected', [
    ('ORG-8 git commits please', ('jira', 'ORG-8', 1)),
    ('Show all commits for ABC-123', ('jira', 'ABC-123', 1)),
    ('What code changes happened for org-8?', ('jira', 'ORG-8', 1)),
    ('Git history for ORG-8 page 2', ('jira', 'ORG-8', 2)),
    ('Trace ORG-8', ('jira', 'ORG-8', 1)),
    ('Find all historical git commits related to primaryEmail', ('symbol', 'primaryEmail', 1)),
    ('Find historical JIRAs related to primaryEmail', ('symbol_jira', 'primaryEmail', 1)),
])
def test_history(question, expected):
    assert parse_question(question) == expected

@pytest.mark.parametrize('question', [
    'What are the requirements for ORG-8?',
    'Are all the blocked email domains specified in ORG-8 implemented in the current source code? Identify any requirement gaps.',
    'Are ORG-8 requirements implemented?',
    'Show requirement gaps for ORG-8 based on git commits',
    'Show commits for ORG-8 and ORG-9',
])
def test_requirements_preserved(question):
    assert parse_question(question) == ('requirements', question, 1)
