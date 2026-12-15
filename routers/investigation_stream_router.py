"""IDE investigation transport for the existing Python evidence engine."""
import json
import logging
import uuid
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix='/api/investigations', tags=['Investigation Experience'])
logger = logging.getLogger(__name__)

class InvestigationRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    project_path: str = Field(min_length=1)


def run_investigation(payload):
    from database import SessionLocal
    from routers.python_trace_router import ask
    with SessionLocal() as db:
        result = ask(project_path=payload.project_path, question=payload.query, db=db)
    if not isinstance(result, dict):
        raise ValueError('Expected structured Python evidence')
    panels = []
    for field in ('history', 'source_evidence', 'functional_impact', 'requirements', 'business_evidence', 'mappings', 'implementation_gap', 'document_candidates', 'qa_requirements'):
        value = result.get(field)
        if value:
            panels.append({'source_field': field, 'title': field.replace('_', ' ').title(), 'classification': 'BACKEND_EVIDENCE', 'items': value})
    investigation = {'contract_version': 'codeintelligence.investigation.v1', 'query': payload.query, 'project_path': result.get('project', payload.project_path), 'status': result.get('status', 'UNKNOWN'), 'answer': result.get('answer', ''), 'source': 'PYTHON_INTELLIGENCE', 'evidence': panels, 'warnings': result.get('evidence_warnings', []), 'execution_verified': result.get('execution_verified', False)}
    return {'result': result, 'investigation': investigation}

@router.post('/analyse')
def analyse(payload: InvestigationRequest):
    return run_investigation(payload)

@router.post('/events')
def events(payload: InvestigationRequest):
    run_id = str(uuid.uuid4())
    def emit(name, data):
        return f'event: {name}\ndata: {json.dumps({"run_id": run_id, **data}, default=str, ensure_ascii=False)}\n\n'
    def generate():
        yield emit('RUN_STARTED', {'message': 'Investigation started', 'project_path': payload.project_path})
        yield emit('STEP_STARTED', {'step': 'Running project-scoped Python intelligence'})
        try:
            snapshot = run_investigation(payload)
            yield emit('STEP_FINISHED', {'step': 'Running project-scoped Python intelligence'})
            for panel in snapshot['investigation']['evidence']:
                yield emit('TOOL_EVIDENCE', {'panel': panel})
            yield emit('STATE_SNAPSHOT', snapshot)
            yield emit('RUN_FINISHED', {'status': 'completed'})
        except Exception as exc:
            logger.exception('Investigation stream failed (run_id=%s)', run_id)
            yield emit('RUN_ERROR', {'message': 'Investigation failed. See backend logs for details.', 'error_type': type(exc).__name__})
    return StreamingResponse(generate(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
