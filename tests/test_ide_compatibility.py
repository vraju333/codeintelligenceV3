import importlib.util
import sys
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_discovery_contract(tmp_path):
    settings = SimpleNamespace(PYTHON_PROJECT_PATH=str(tmp_path))
    spec = importlib.util.spec_from_file_location('ide_contract_test', Path(__file__).resolve().parents[1] / 'routers/ide_compatibility_router.py')
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {'config': SimpleNamespace(settings=settings)}):
        spec.loader.exec_module(module)
    def handler(req):
        if req.url.path.endswith('/project/search'):
            start = req.url.params['startAt']
            return httpx.Response(200, json={'values': [{'key': 'ABC' if start == '0' else 'XYZ', 'name': 'Example'}], 'total': 2})
        if req.url.path.endswith('/search/jql'):
            import json
            body = json.loads(req.content)
            second = 'nextPageToken' in body
            return httpx.Response(200, json={'issues': [{'key': 'ABC-2' if second else 'ABC-1', 'fields': {'summary': 'Example'}}], 'isLast': second, 'nextPageToken': None if second else 'next'})
        return httpx.Response(200, json={'fields': {'attachment': [{'id': '1', 'filename': 'test.xlsx'}]}})
    module.jira_client = lambda: httpx.Client(base_url='https://example.atlassian.net', transport=httpx.MockTransport(handler))
    app = FastAPI(); app.include_router(module.router); client = TestClient(app)
    assert len(client.get('/api/knowledge-sync/jira/projects').json()['projects']) == 2
    assert len(client.get('/api/knowledge-sync/jira/issues?project_key=ABC').json()['issues']) == 2
    assert client.get('/api/knowledge-sync/jira/issues?project_key=bad-key').status_code == 400
    assert client.get('/api/knowledge-sync/jira/issues/ABC-1/attachments').json()['attachments'][0]['supported'] is False
    assert client.get('/api/engineering-assistant/status').json()['project_path'] == tmp_path.as_posix()
