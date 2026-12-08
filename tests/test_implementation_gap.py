from services.knowledge.implementation_gap import compare_sources, is_gap_question

REQ=[{'jira_id':'ABC-1','requirement':'Reject domains alpha.example, beta.example using centralized configuration.'}]

def test_missing_and_present():
    sources={'settings.py':'DENIED_DOMAINS={"alpha.example"}', 'validator.py':'from settings import DENIED_DOMAINS\nif domain in DENIED_DOMAINS: raise ValueError()'}
    result=compare_sources(REQ,sources)[0]
    assert result['status']=='CONFIGURATION_GAP' and result['missing']==['beta.example']
    sources['settings.py']='DENIED_DOMAINS={"alpha.example", "beta.example"}'
    assert compare_sources(REQ,sources)[0]['status']=='CONFIGURATION_MATCH'

def test_unlinked_and_unsupported():
    assert compare_sources(REQ,{'settings.py':'DENIED_DOMAINS={"alpha.example"}'})[0]['status']=='UNABLE_TO_VERIFY'
    assert compare_sources([{'requirement':'Postal code length 6'}],{})==[]

def test_intent():
    assert is_gap_question('Are all domains implemented? Identify requirement gaps.')
    assert not is_gap_question('Find blocked email domain requirements')


def test_sentence_final_domain_regression():
    from services.knowledge.implementation_gap import DOMAIN
    rule = "Blocked domains must include blocked.example, restricted.example and prohibited.example."
    assert DOMAIN.findall(rule) == ["blocked.example", "restricted.example", "prohibited.example"]
    sources = {"settings.py": 'DENIED_DOMAINS={"blocked.example", "restricted.example"}', "validator.py": "from settings import DENIED_DOMAINS\nif domain in DENIED_DOMAINS: raise ValueError()"}
    result = compare_sources([{"jira_id": "ORG-8", "requirement": rule}], sources)[0]
    assert result["status"] == "CONFIGURATION_GAP"
    assert result["missing"] == ["prohibited.example"]
    assert len(result["expected"]) == 3
    assert DOMAIN.findall("Reject sub.alpha.example. Then reject beta.example!") == ["sub.alpha.example", "beta.example"]
    assert DOMAIN.findall("Reject user@alpha.example.") == []
