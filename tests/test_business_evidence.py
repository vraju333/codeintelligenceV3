from services.knowledge.document_chunks import structured_chunks
from services.knowledge.business_evidence import select_evidence

def test_requirement_boundaries():
    source='REQ-01 | Email\nValidate email.\nREQ-02 | Postal\nSix digits.'
    parts=list(structured_chunks(source))
    assert len(parts)==2
    assert all(source[a:b]==s for a,b,s in parts)
    assert 'Postal' not in parts[0][2]

def test_ticket_and_query_filter():
    docs=[{'content':'REQ-08 | Domain restriction (ORG-8)\nReject prohibited domains.'},{'content':'REQ-10 | Postal code (ORG-10)\nSix digits.'}]
    assert len(select_evidence('Which email domains are prohibited?',docs,[{'jira_id':'ORG-8'}]))==1
    assert len(select_evidence('ORG-10',docs,[]))==1

def test_row_atomic():
    source='Worksheet: Mapping; Row: 2\n'+ 'x'*1500
    assert list(structured_chunks(source))==[(0,len(source),source)]
