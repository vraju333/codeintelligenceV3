from services.jira.relevance import select_candidates
from services.agent.traceability import parse_question

def test_historical_jira_intent():
    assert parse_question('Find historical JIRAs related to primaryEmail page 2') == ('symbol_jira','primaryEmail',2)

def test_distance_gate():
    rows=[dict(id=4,distance=.8558),dict(id=1,distance=1.2077),dict(id=5,distance=1.7009)]
    assert [r['id'] for r in select_candidates(rows)] == [4]
    assert select_candidates([dict(distance=1.7)]) == []
    assert select_candidates([dict(distance=None)]) == []


def test_compound_scope():
    rows = [dict(id=1,title='Primary email validation',distance=.6736),
            dict(id=8,title='Primary email domain restriction',distance=.8794),
            dict(id=2,title='Secondary email validation',distance=.783),
            dict(id=4,requirement='Reject duplicate primary email addresses',distance=1.0068)]
    assert [r['id'] for r in select_candidates(rows,query='What are the validation requirements for primaryEmail?')] == [1,8,4]


def test_vector_project_key():
    from services.retrieval.vector_store import canonical_project
    assert canonical_project(r'D:\AIlearning\organization-details') == 'd:/ailearning/organization-details'
    assert canonical_project('/Repo/A') == '/Repo/A'
