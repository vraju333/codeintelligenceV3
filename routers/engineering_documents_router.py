from pathlib import Path
from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Query
from database import engine
from services.project.project_registry_service import ProjectRegistryService
from services.knowledge.document_service import DocumentService
from services.knowledge.file_text_extractor import FileTextExtractor

router=APIRouter(prefix='/api/engineering-documents',tags=['Engineering Documents'])
service=DocumentService(engine)


def scope(raw):
    path=Path(raw).resolve()
    if not any(Path(p['path']).resolve()==path for p in ProjectRegistryService().list_projects()['projects']):
        raise HTTPException(400,'Register the project first')
    return str(path)


@router.post('/ingest')
def ingest(project_path: str=Form(...), version: str=Form(...,min_length=1,max_length=100), file: UploadFile=File(...)):
    project=scope(project_path)
    try:
        raw=file.file.read(10*1024*1024+1)
        if len(raw)>10*1024*1024:
            raise HTTPException(413,'File exceeds 10 MiB')
        name=Path((file.filename or '').replace('\\','/')).name
        content=FileTextExtractor().extract(name,raw)
        if len(content)>500000:
            raise HTTPException(413,'Extracted text exceeds 500000 characters')
        service.ensure_schema()
        return service.ingest(project,name,version.strip(),content)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc


@router.get('/search')
def search(project_path: str, query: str=Query(...,min_length=1,max_length=2000), limit: int=Query(10,ge=1,le=50), version: str|None=None):
    project=scope(project_path)
    service.ensure_schema()
    try:
        return {'project':project,'results':service.search(project,query,limit,version)}
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
