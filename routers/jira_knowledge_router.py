from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from services.jira.jira_knowledge_service import jira_knowledge_service


router = APIRouter(prefix="/api/jira-knowledge", tags=["JIRA Knowledge"])


class JiraKnowledgeRequest(BaseModel):
    jira_id: str = Field(min_length=2)
    title: str | None = None
    requirement: str = Field(min_length=3)


@router.post("/save-index")
def save_and_index(request: JiraKnowledgeRequest, db: Session = Depends(get_db)):
    try:
        return jira_knowledge_service.save_and_index(
            db=db,
            jira_id=request.jira_id,
            title=request.title,
            requirement=request.requirement,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("")
def list_jiras(project_path: str, db: Session = Depends(get_db)):
    from routers.engineering_documents_router import scope
    from db_models import JiraKnowledge
    return [jira_knowledge_service._to_dict(r) for r in db.query(JiraKnowledge).filter_by(project_path=scope(project_path)).all()]


@router.get("/search")
def search_jiras(query: str, project_path: str, top_k: int = 5, db: Session = Depends(get_db)):
    from routers.engineering_documents_router import scope
    return {
        "query": query,
        "results": jira_knowledge_service.search(db, query, top_k=top_k, project_path=scope(project_path)),
    }


class CloudImportRequest(BaseModel):
    project_path: str
    keys: list[str] = Field(min_length=1,max_length=100)

@router.post('/import-cloud')
def import_cloud(request: CloudImportRequest, db: Session=Depends(get_db)):
    from config import settings
    from routers.engineering_documents_router import scope
    from services.jira.cloud_import import fetch_tickets
    import httpx
    project=scope(request.project_path)
    if not settings.JIRA_LIVE_ENABLED:
        raise HTTPException(400,'Enable JIRA_LIVE_ENABLED in backend .env')
    try:
        rows=fetch_tickets(settings.JIRA_BASE_URL,settings.JIRA_EMAIL,settings.JIRA_API_TOKEN,request.keys)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502,'Jira connection failed') from exc
    results=[]
    for key,title,requirement in rows:
        results.append(jira_knowledge_service.save_and_index(db,key,requirement,title,project_path=project))
    return {'status':'INDEXED','provider':'pgvector','project':project,'imported':len(results),'tickets':results}
