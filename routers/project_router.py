from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db

from routers.rag_router import rag_service
from routers.scanner_router import service as scanner_service
from services.project.project_registry_service import ProjectRegistryService
from services.scenario.scenario_service import ScenarioService


router = APIRouter(prefix="/api/projects", tags=["Projects"])
service = ProjectRegistryService()
scenario_service = ScenarioService()


class ProjectPathRequest(BaseModel):
    project_path: str


@router.get("")
def get_projects():
    return service.list_projects()


@router.post("/register")
def register_project(request: ProjectPathRequest, db: Session = Depends(get_db)):
    try:
        selected = service.select(request.project_path)
        scan = scanner_service.scan()
        rag = rag_service.index_project()
        scenario_sync = scenario_service.sync_discovered_operations(db)
        project = {
            "name": __import__("pathlib").Path(selected).name,
            "path": selected
        }
        return {
            "status": "READY",
            "project": project,
            "total_java_files": scan.total_java_files,
            "total_classes": len(scan.classes),
            "rag": rag,
            "scenario_sync": scenario_sync,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/select")
def select_project(request: ProjectPathRequest, db: Session = Depends(get_db)):
    try:
        selected = service.select(request.project_path)
        scan = scanner_service.scan()
        rag = rag_service.index_project()
        scenario_sync = scenario_service.sync_discovered_operations(db)
        return {
            "status": "READY",
            "project_path": selected,
            "project_name": __import__("pathlib").Path(selected).name,
            "total_java_files": scan.total_java_files,
            "total_classes": len(scan.classes),
            "rag": rag,
            "scenario_sync": scenario_sync,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# Python historical evidence endpoints; independent of the active scanner state.
import threading
import re
from pathlib import Path
from services.agent import compact_history_index as history
from services.agent.history_index import git, refs
from services.agent.python_history_search import search as search_history

_history_jobs = {}
_history_lock = threading.Lock()


def _history_project(raw):
    path = Path(raw).resolve()
    registered = service.list_projects()['projects']
    if not any(Path(p['path']).resolve() == path for p in registered):
        raise HTTPException(400, 'Register the project first')
    try:
        if Path(git(path, 'rev-parse', '--show-toplevel').strip()).resolve() != path:
            raise ValueError('Not repository root')
    except Exception:
        raise HTTPException(400, 'Project must be a Git repository root')
    return path


def _history_worker(project, key):
    try:
        def report(info):
            with _history_lock:
                _history_jobs[key] = {'status':'RUNNING','provider':history.PROVIDER, **info}
        reused = history.build(project, progress=report)
        result = {'status':'READY','provider':history.PROVIDER,'reused':reused}
    except Exception as exc:
        import logging
        logging.exception('Python history sync failed')
        result = {'status':'FAILED','error_type':type(exc).__name__}
    with _history_lock:
        _history_jobs[key] = result


@router.post('/history-sync')
def start_history_sync(request: ProjectPathRequest):
    project = _history_project(request.project_path)
    key = history.selected_location(project)
    with _history_lock:
        if _history_jobs.get(key, {}).get('status') == 'RUNNING':
            return dict(_history_jobs[key])
        _history_jobs[key] = {'status':'RUNNING','provider':history.PROVIDER}
        threading.Thread(target=_history_worker,args=(project,key),daemon=True).start()
        return dict(_history_jobs[key])


@router.get('/history-sync')
def history_sync_status(project_path: str):
    project = _history_project(project_path)
    key = history.selected_location(project)
    with _history_lock:
        job = dict(_history_jobs.get(key, {}))
    if job.get('status') in ('RUNNING', 'FAILED'):
        return job
    from database import engine
    history.ensure_schema()
    with engine.begin() as db:
        published = history.published_refs(db, key)
    if published is None:
        return {'status':'NOT_STARTED', 'provider':history.PROVIDER}
    if published != refs(project):
        return {'status':'STALE', 'provider':history.PROVIDER}
    return {**job, 'status':'READY', 'provider':history.PROVIDER}


@router.get('/history-search')
def historical_search(project_path: str, symbol: str, page: int = 1, jira_only: bool = False, logical: bool = True, owner_scope: str = ""):
    return _historical_search(project_path, symbol, page, jira_only, logical, owner_scope=owner_scope)

def _historical_search(project_path, symbol, page=1, jira_only=False, logical=True, change=None, owner_scope="", diff_budget=None):
    project = _history_project(project_path)
    if page < 1 or len(symbol)>200 or not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*',symbol):
        raise HTTPException(400,'Invalid symbol or page')
    with _history_lock:
        if _history_jobs.get(history.selected_location(project),{}).get('status')=='RUNNING':
            raise HTTPException(409,'History indexing is running')
    return search_history(project,symbol,page,jira_only,logical,change=change,owner_scope=owner_scope,diff_budget=diff_budget)
