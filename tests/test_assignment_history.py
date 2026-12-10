from services.agent.assignment_history import owned_diff, recover
from services.agent.historical_change import filter_matches
import re


def test_multiline_assignment():
    before='BLOCKED = {\n    "a",\n}\nOTHER = {\n    "a",\n}\n'
    after='BLOCKED = {\n    "a",\n    "b",\n}\nOTHER = {\n    "a",\n    "b",\n}\n'
    diff='@@ -2,0 +3 @@\n+    "b",\n@@ -5,0 +7 @@\n+    "b",'
    rows=list(owned_diff(diff,before,after,['BLOCKED']))
    assert len(rows)==1 and rows[0][1]=='+    "b",'
    matches=[dict(path='config.py',hunk=h,line=l,kind='ASSIGNMENT_CANDIDATE') for h,l,n in rows]
    assert filter_matches(matches,None,'b')==matches
    assert not filter_matches(matches,'b',None)


def test_numeric_assignment():
    rows=list(owned_diff('@@ -1 +1 @@\n-timeout = 30\n+timeout = 60','timeout = 30','timeout = 60',['timeout']))
    matches=[dict(path='config.py',hunk=h,line=l,kind='ASSIGNMENT_CANDIDATE') for h,l,n in rows]
    assert len(filter_matches(matches,'30','60'))==2


def test_real_git_recovery(tmp_path):
    import subprocess
    def git(*args):
        return subprocess.check_output(['git','-C',str(tmp_path),*args],text=True).strip()
    git('init'); git('config','user.email','test@example.invalid'); git('config','user.name','Test')
    p=tmp_path/'config.py'; p.write_text('BLOCKED = {\n    "a",\n}\n'); git('add','.'); git('commit','-m','initial'); a=git('rev-parse','HEAD')
    p.write_text('BLOCKED = {\n    "a",\n    "b",\n}\n'); git('commit','-am','addition'); b=git('rev-parse','HEAD')
    groups={a:dict(matches=[dict(path='config.py',hunk='@@ -0,0 +1,3 @@',line='+BLOCKED = {',kind='ASSIGNMENT_CANDIDATE',matched_symbol='BLOCKED')])}
    def rows(*args):
        yield b,'addition',2,'config.py','h','+    "b",'
        yield a,'initial',1,'config.py','h','+BLOCKED = {'
    assert recover(tmp_path,None,'key',groups,['BLOCKED'],rows,False,re.compile('ORG-\\d+'))
    assert b in groups
    assert len(filter_matches(groups[b]['matches'],None,'b'))==1
