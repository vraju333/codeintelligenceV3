"""Compatibility endpoint for the shared IDE graph explorer."""
from fastapi import APIRouter
from routers.investigation_stream_router import InvestigationRequest, run_investigation
from services.agent.python_impact_graph import build_graph

router = APIRouter(prefix='/api/knowledge-agent', tags=['Python Impact Graph'])

@router.post('/graph')
def graph(payload: InvestigationRequest):
    result = run_investigation(payload)['result']
    return {'predictive_impact_graph': build_graph(result), 'implementation_verified': False, 'execution_verified': False}
