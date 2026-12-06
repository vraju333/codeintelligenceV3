from services.agent.historical_structure import annotate
from services.agent.history_batch import HistoricalSources
from services.agent.history_index import git
from services.agent.python_history_search import classify, variants, mark_incidental
import subprocess


def test_validator_history(tmp_path):
    def run(*args):
        subprocess.run(['git','-C',str(tmp_path),*args],check=True,capture_output=True)
    run('init'); run('config','user.email','test@example.com'); run('config','user.name','Test')
    p=tmp_path/'schema.py'
    source='class Request:\n    @field_validator("primaryEmail")\n    @classmethod\n    def validate_primary(cls, value):\n        return value\n'
    p.write_text(source); run('add','.'); run('commit','-m','ORG-1 initial')
    p.write_text(source.replace('return value','return value.lower()')); run('commit','-am','ORG-8 change')
    sha=git(tmp_path,'rev-parse','HEAD').strip()
    with HistoricalSources(tmp_path) as sources:
        rows=list(annotate(tmp_path,sha,git(tmp_path,'show','--format=','--unified=0',sha),git,sources.load))
    assert len(rows)==2
    for path,hunk,line in rows:
        assert classify(path,hunk,line,'primaryEmail',True)=='VALIDATOR_ASSOCIATION'
        assert classify(path,hunk,line,'primaryEmail') is None
        assert classify(path,hunk,line,'secondaryEmail',True) is None
        assert classify(path,hunk,line,'Request.validate_primary')=='AST_METHOD_BODY_CHANGE'


def test_variants_and_incidental():
    assert set(variants('primary_email'))==set(variants('primaryEmail'))=={'primary_email','primaryEmail'}
    assert variants('Mapper.to_entity')==['Mapper.to_entity']
    matches=[dict(path='mapper.py',hunk='same',line='-    secondary_email=value'),dict(path='mapper.py',hunk='same',line='+    secondary_email=value,')]
    mark_incidental(matches)
    assert all(m['change_note']=='TRAILING_COMMA_ONLY_CANDIDATE' for m in matches)
