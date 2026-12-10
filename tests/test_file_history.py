from services.agent.file_history import parse_file_history, resolve_paths
from services.agent.python_ask_dsl import compile_query
import pytest

@pytest.mark.parametrize('q,target', [('commits related to email schema','email schema'),('Show commits for email_schema.py','email_schema.py'),('History of address schema','address schema'),('Who modified email_config.py?','email_config.py'),('Show changes in schemas/email_schema.py','schemas/email_schema.py')])
def test_route(q,target):
    plan=compile_query(q,('requirements',q,1))
    assert (plan.intent,plan.target,plan.sources)==('file_history',target,('GIT',))

def test_resolution():
    paths=['schemas/email_schema.py','other/email_schema.py','schemas/address_schema.py']
    assert resolve_paths('email schema',paths)==['other/email_schema.py','schemas/email_schema.py']
    assert resolve_paths('schemas/email_schema.py',paths)==['schemas/email_schema.py']
    assert resolve_paths('address schema',paths)==['schemas/address_schema.py']
    assert resolve_paths('missing.py',paths)==[]

def test_preserve_other_routes():
    for q in ['history of prohibited.example','Find all historical Git commits related to BLOCKED_PRIMARY_EMAIL_DOMAINS','commits related to ORG-8']:
        assert parse_file_history(q) is None
    assert parse_file_history('commits for email_schema.py page 2')==('email_schema.py',2)
