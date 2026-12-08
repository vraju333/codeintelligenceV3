from services.knowledge.cross_source_relevance import linked_candidates,reconcile
from services.knowledge.business_evidence import select_evidence

def run(q,rows,selected,docs):
    rs,w,qa,c=reconcile(q,linked_candidates(q,rows,selected,docs),docs,{r['jira_id'] for r in selected})
    return rs,w,qa,c,select_evidence(q,docs,rs+qa)

def test_unrelated_ticket_is_not_corroboration():
    docs=[dict(content='REQ-2 | International postal codes (X-2)\nIndia six digits; US five digits.'),dict(content='REQ-1 | Postal code baseline (X-1)\nExactly six digits.')]
    rows=[dict(jira_id='X-2',title='email value from database',requirement='email value from database'),dict(jira_id='X-1',title='Postal code baseline',requirement='Exactly six digits')]
    rs,w,qa,c,ev=run('What are the postal code validation rules for India and the US?',rows,[],docs)
    assert [r['jira_id'] for r in rs]==['X-1']
    assert [r['jira_id'] for r in w]==['X-2']
    assert len(ev)==2
    rs,w,qa,c,ev=run('jira to retreive email from database',rows,rows[:1],docs)
    assert [r['jira_id'] for r in rs]==['X-2'] and len(c)==1 and not ev

def test_qa_category():
    rows=[dict(jira_id='X-3',title='Regression coverage',requirement='Add positive and negative email validation tests')]
    assert linked_candidates('email validation',rows,rows,[])[0]['evidence_category']=='QA'

def test_identical_rule_independent_of_query():
    row=dict(jira_id='X-3',title='Normalization',requirement='Trim whitespace and convert email addresses to lowercase before persistence.')
    docs=[dict(content='REQ-3 | Normalization (X-3)\n'+row['requirement']),dict(content='Worksheet: Mapping\n{"JIRA":"X-3", "Source attribute":"primaryEmail"}')]
    rs,w,qa,c,ev=run('primary email validation',[row],[],docs)
    assert len(rs)==1 and not w and len(ev)==2

def test_unrelated_qa_not_promoted():
    row=dict(jira_id='X-2',title='email value from database',requirement='email value from database')
    docs=[dict(content='REQ-2 | Postal codes (X-2)\nIndia six digits; US five digits.'),dict(content='Worksheet: Test Cases\n{"JIRA":"X-2", "Test ID":"T-1", "Scenario":"US ZIP code"}')]
    rs,w,qa,c,ev=run('retrieve email from database',[row],[row],docs)
    assert not ev and c

def test_strong_document_anchor_does_not_keep_unrelated_selected_ticket():
    rows=[dict(jira_id='X-1',requirement='Six digits'),dict(jira_id='X-2',requirement='Country-specific postal code')]
    docs=[dict(content='REQ-2 | International postal codes (X-2)\nIndia six digits; US five digits.')]
    assert [r['jira_id'] for r in linked_candidates('Postal code rules for India and US',rows,rows[:1],docs)]==['X-2']

def test_independently_relevant_ticket_survives_other_document_anchor():
    rows=[dict(jira_id='X-1',requirement='Retrieve email from database'),dict(jira_id='X-2',requirement='Retrieve email from database')]
    docs=[dict(content='REQ-2 | Database email (X-2)\nRetrieve email from database.')]
    assert {r['jira_id'] for r in linked_candidates('Retrieve email from database',rows,rows[:1],docs)}=={'X-1','X-2'}
