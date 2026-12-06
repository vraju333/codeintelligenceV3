from types import SimpleNamespace
from services.jira.hybrid_rank import fuse, tokens


def test_hybrid():
    rows = [('1','emailAddress validation',{'id':1}),('2','postal address',{'id':2})]
    hits = [SimpleNamespace(id='2'),SimpleNamespace(id='1'),SimpleNamespace(id='foreign')]
    result = fuse('emailAddress',rows,hits,5)
    assert result[0]['id']==1
    assert {r['id'] for r in result}=={1,2}
    assert not result[0]['implementation_verified']
    assert tokens('emailAddress')==['email','address']


def test_empty():
    assert fuse('email',[],[],5)==[]
