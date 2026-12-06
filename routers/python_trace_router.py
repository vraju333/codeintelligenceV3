from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import text
from database import engine, get_db
from db_models import JiraKnowledge
from routers.engineering_documents_router import scope, service as documents
from routers.project_router import historical_search, _history_project
from services.agent.traceability import parse_question, jira_history

router=APIRouter(prefix='/api/python-intelligence',tags=['Python Intelligence'])

class Mapping(BaseModel):
    project_path: str
    document: str=Field(min_length=1,max_length=300)
    version: str=Field(min_length=1,max_length=100)
    row_number: int=Field(ge=1)
    attribute: str=Field(min_length=1,max_length=200)
    rule: str=Field(min_length=1,max_length=10000)


def mapping_schema():
    with engine.begin() as c:
        c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS ci_python_mappings (project text NOT NULL, document text NOT NULL, version text NOT NULL, row_number integer NOT NULL, attribute text NOT NULL, rule text NOT NULL, PRIMARY KEY(project,document,version,row_number))''')

@router.post('/mappings')
def save_mapping(item: Mapping):
    project=scope(item.project_path); mapping_schema()
    data=dict(project=project,document=item.document,version=item.version,row_number=item.row_number,attribute=item.attribute,rule=item.rule)
    with engine.begin() as c:
        c.execute(text('INSERT INTO ci_python_mappings VALUES (:project,:document,:version,:row_number,:attribute,:rule) ON CONFLICT DO NOTHING'),data)
        old=c.execute(text('SELECT attribute,rule FROM ci_python_mappings WHERE project=:project AND document=:document AND version=:version AND row_number=:row_number'),data).one()
        if tuple(old)!=(item.attribute,item.rule):
            raise HTTPException(409,'Mapping version is immutable; supply a new version')
    return data

@router.get('/mappings')
def mappings(project_path: str, attribute: str):
    project=scope(project_path); mapping_schema()
    with engine.begin() as c:
        rows=c.execute(text("SELECT document,version,row_number,attribute,rule FROM ci_python_mappings WHERE project=:project AND lower(replace(attribute,'_',''))=lower(replace(:attribute,'_','')) ORDER BY document,version,row_number"),dict(project=project,attribute=attribute)).mappings().all()
    return [dict(r) for r in rows]

@router.get('/ask')
def ask(project_path: str, question: str=Query(...,min_length=1,max_length=2000), db: Session=Depends(get_db)):
    project=scope(project_path); kind,target,page=parse_question(question)
    result=dict(project=project,question=question,intent=kind,implementation_verified=False,execution_verified=False)
    if kind=='jira':
        rows=db.query(JiraKnowledge).filter_by(project_path=project,jira_id=target).all()
        result['requirements']=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['history']=jira_history(_history_project(project),target,page)
    elif kind=='symbol':
        result['history']=historical_search(project,target,page,False)
        result['mappings']=mappings(project,target)
    else:
        # Explicit scope, rather than mutable active-project JIRA service.
        from services.jira.hybrid_rank import fuse
        rows=db.query(JiraKnowledge).filter_by(project_path=project).all()
        payload=[(str(r.id),f'{r.jira_id} {r.title or ""} {r.requirement}',dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement)) for r in rows]
        result['requirements']=fuse(target,payload,[],10) if payload else []
    documents.ensure_schema()
    result['document_candidates']=documents.search(project,target,10)
    return result
