import subprocess
from services.agent.code_evidence_queries import source_references
from services.agent.python_operation_evidence import operation_evidence


def test_route_candidates(tmp_path):
    def git(*args): subprocess.run(['git','-C',str(tmp_path),*args],check=True,capture_output=True)
    git('init'); git('config','user.email','test@example.com'); git('config','user.name','Test')
    (tmp_path/'app.py').write_text('from fastapi import APIRouter\nrouter=APIRouter(prefix="/items")\nclass Service:\n def create(self, code):\n  return code\n@router.post("")\ndef create_item(request):\n return service.create(request)\n@router.get("")\ndef unrelated():\n return []\n')
    git('add','.');git('commit','-m','fixture')
    r=operation_evidence(tmp_path,source_references(tmp_path,'code'))
    assert [(x['method'],x['path']) for x in r['operations']]==[('POST','/items')]
    assert 'matching method name' in r['operations'][0]['reason']
    assert operation_evidence(tmp_path,{})['status']=='UNAVAILABLE'
