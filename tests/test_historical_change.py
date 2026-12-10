from services.agent.historical_change import parse_change, filter_matches
from services.agent.python_ask_dsl import compile_query


def test_parser():
    q='Show me the commit that changed _gather to _run_parallel in Signal.send_robust'
    p=compile_query(q,('requirements',q,1))
    assert (p.intent,p.target,p.old_value,p.new_value,p.sources)==('historical_change','Signal.send_robust','_gather','_run_parallel',('GIT',))
    assert parse_change('Which commit changed timeout from 30 to 60 page 2')==('timeout','30','60',2)
    assert parse_change('Find commits that added prohibited.example in BLOCKED_DOMAINS')==('BLOCKED_DOMAINS',None,'prohibited.example',1)
    assert parse_change('Find commits that removed foo from A.method')==('A.method','foo',None,1)


def m(line,hunk='h',path='a.py',kind='AST_METHOD_BODY_CHANGE'):
    return dict(line=line,hunk=hunk,path=path,kind=kind)


def test_pair():
    a,b=m('-await _gather('),m('+await _run_parallel(')
    assert filter_matches([a,b],'_gather','_run_parallel')==[a,b]
    assert not filter_matches([a,m(b['line'],'other')],'_gather','_run_parallel')
    assert not filter_matches([a,m(b['line'],path='b.py')],'_gather','_run_parallel')
    assert not filter_matches([a,m('+await _gather('),b],'_gather','_run_parallel')
    assert not filter_matches([m('-timeout=130'),m('+timeout=60')],'30','60')
    assert filter_matches([m('-timeout=30'),m('+timeout=60')],'30','60')
    assert not filter_matches([m('-foo',kind='TEST_REFERENCE')],'foo',None)
    assert filter_matches([m('+foo')],None,'foo')
