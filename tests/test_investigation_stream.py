import json
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routers import investigation_stream_router as stream

app = FastAPI()
app.include_router(stream.router)
client = TestClient(app)

def test_stream_preserves_result():
    result = {'history': {'commits': [{'sha': 'abc'}]}, 'execution_verified': False}
    snapshot = {'result': result, 'investigation': {'evidence': []}}
    with patch.object(stream, 'run_investigation', return_value=snapshot) as run:
        response = client.post('/api/investigations/events', json={'query': 'arbitrary question', 'project_path': '/repo'})
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert 'event: RUN_FINISHED' in response.text
    data = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert next(x['result'] for x in data if 'result' in x) == result
    assert run.call_args.args[0].project_path == '/repo'

def test_stream_error():
    with patch.object(stream, 'run_investigation', side_effect=RuntimeError('private detail')):
        response = client.post('/api/investigations/events', json={'query': 'question', 'project_path': '/repo'})
    assert 'event: RUN_ERROR' in response.text
    assert 'event: RUN_FINISHED' not in response.text
    assert 'private detail' not in response.text

def test_invalid_request():
    assert client.post('/api/investigations/events', json={'query': '', 'project_path': '/repo'}).status_code == 422
