"""Project-scoped Knowledge Hub connections for Python edition."""
import re
import hashlib
from pathlib import Path
from services.knowledge.folder_records import records, row_text
from services.knowledge.file_text_extractor import FileTextExtractor
from routers.engineering_documents_router import service as documents
import httpx
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session
from database import engine, get_db
from db_models import JiraKnowledge
from config import settings
from routers.engineering_documents_router import scope
from services.jira.cloud_import import description_text
from services.jira.jira_knowledge_service import jira_knowledge_service as jira
from urllib.parse import urlsplit
router=APIRouter(prefix='/api/knowledge-sync')

def schema():
    with engine.begin() as c:
        c.exec_driver_sql('CREATE TABLE IF NOT EXISTS ci_python_hub (id bigserial PRIMARY KEY, project_path text NOT NULL, name text NOT NULL, project_key text NOT NULL, enabled boolean NOT NULL DEFAULT true, last_status text, last_error text, last_sync_at timestamptz, UNIQUE(project_path,project_key))')
        c.exec_driver_sql("ALTER TABLE ci_python_hub ADD COLUMN IF NOT EXISTS source_type text NOT NULL DEFAULT 'JIRA'")
        c.exec_driver_sql("ALTER TABLE ci_python_hub ADD COLUMN IF NOT EXISTS folder_path text")
        c.exec_driver_sql("CREATE TABLE IF NOT EXISTS ci_python_hub_files (source_id bigint NOT NULL, path text NOT NULL, version text NOT NULL, row_count integer NOT NULL, PRIMARY KEY(source_id,path))")

def rows(project):
    schema()
    with engine.begin() as c:
        return [dict(r,location=settings.JIRA_BASE_URL if r['source_type']=='JIRA' else r['folder_path'],config={'project_key':r['project_key'],'base_url':settings.JIRA_BASE_URL} if r['source_type']=='JIRA' else {}) for r in c.execute(text('SELECT * FROM ci_python_hub WHERE project_path=:p ORDER BY id'),{'p':project}).mappings()]

@router.get('/status')
def status(project_path:str):
    return {'sources':rows(scope(project_path)),'auto_sync_enabled':False,'interval_seconds':0}

def fetch_project(key):
    u=urlsplit(settings.JIRA_BASE_URL)
    if not settings.JIRA_LIVE_ENABLED or not settings.JIRA_EMAIL or not settings.JIRA_API_TOKEN or u.scheme!='https' or not u.hostname or not u.hostname.endswith('.atlassian.net') or u.username or u.password or u.path not in ('','/') or u.query or u.fragment or u.port not in (None,443):
        raise ValueError('Configure Jira Cloud credentials in backend .env')
    issues=[]; token=None; seen=set()
    with httpx.Client(auth=(settings.JIRA_EMAIL,settings.JIRA_API_TOKEN),timeout=30,follow_redirects=False) as client:
        while True:
            body={'jql':f'project = "{key}" ORDER BY key ASC','fields':['summary','description'],'maxResults':100}
            if token: body['nextPageToken']=token
            r=client.post(settings.JIRA_BASE_URL.rstrip('/')+'/rest/api/3/search/jql',json=body)
            if r.status_code!=200: raise ValueError(f'Jira search HTTP {r.status_code}')
            data=r.json()
            for issue in data['issues']:
                k=issue['key']; f=issue['fields']; title=f.get('summary') or ''
                if not k.startswith(key+'-'): raise ValueError('Unexpected Jira project')
                requirement=description_text(f.get('description')).strip() or title
                if len(requirement)>=3: issues.append((k,title,requirement))
            token=data.get('nextPageToken')
            if data.get('isLast') is True or not token: break
            if token in seen: raise ValueError('Repeated Jira pagination token')
            seen.add(token)
    return issues

@router.post('/sources/{id}/sync')
def sync(id:int,project_path:str,db:Session=Depends(get_db)):
    p=scope(project_path); source=next((r for r in rows(p) if r['id']==id and r['enabled']),None)
    if not source: raise HTTPException(404,'Enabled source not found')
    try:
        if source['source_type']!='JIRA':
            result=sync_folder(p,source); error=None
        else:
            issues=fetch_project(source['project_key']); changed=0
            for key,title,requirement in issues:
                old=db.query(JiraKnowledge).filter_by(project_path=p,jira_id=key).first()
                if old and old.title==title and old.requirement==requirement: continue
                if old: old.title=title; old.requirement=requirement
                else: db.add(JiraKnowledge(project_path=p,jira_id=key,title=title,requirement=requirement))
                changed+=1
            db.commit(); store,payload,revision=jira._snapshot(db,p)
            # Publish once per sync; existing vectors are reused by store where supported.
            jira._publish(store,payload,revision)
            result={'status':'INDEXED','provider':'pgvector','fetched':len(issues),'changed':changed}
            error=None
    except Exception as exc:
        db.rollback(); result={'status':'FAILED'}; error=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
    with engine.begin() as c:
        c.execute(text('UPDATE ci_python_hub SET last_status=:s,last_error=:e,last_sync_at=now() WHERE id=:id AND project_path=:p'),dict(s=result['status'],e=error,id=id,p=p))
    if error: raise HTTPException(502,error)
    return result

@router.post('/connect')
def connect(body:dict,db:Session=Depends(get_db)):
    p=scope(body['project_path']); key=str(body.get('config',{}).get('project_key','')).upper(); name=str(body.get('name','')).strip()
    kind=body.get('source_type'); folder=None
    if not name: raise HTTPException(400,'Source name required')
    if kind=='JIRA':
        if not re.fullmatch('[A-Z][A-Z0-9_]*',key): raise HTTPException(400,'Valid JIRA project key required')
    elif kind in FORMATS:
        folder=Path(str(body.get('location') or '')).resolve()
        if not body.get('location') or not folder.is_dir(): raise HTTPException(400,'Existing folder required')
        key=kind+':'+str(folder)
        folder=str(folder)
    else: raise HTTPException(400,'Unsupported source type')
    schema()
    with engine.begin() as c:
        id=c.execute(text('INSERT INTO ci_python_hub(project_path,name,project_key,source_type,folder_path) VALUES (:p,:n,:k,:t,:f) ON CONFLICT(project_path,project_key) DO UPDATE SET name=excluded.name,enabled=true RETURNING id'),dict(p=p,n=name,k=key,t=kind,f=folder)).scalar_one()
    return sync(id,p,db)

@router.post('/sources/{id}/disable')
@router.patch('/sources/{id}')
def toggle(id:int,project_path:str,body:dict|None=None):
    p=scope(project_path); schema()
    with engine.begin() as c:
        r=c.execute(text('UPDATE ci_python_hub SET enabled=:e WHERE id=:id AND project_path=:p'),dict(e=bool((body or {}).get('enabled',False)),id=id,p=p))
        if not r.rowcount: raise HTTPException(404,'Source not found')
    return {'status':'OK'}


FORMATS={'DOCUMENT_FOLDER':FileTextExtractor.SUPPORTED_EXTENSIONS,'MAPPING_FOLDER':{'.xlsx','.csv'},'TEST_SUITE_FOLDER':{'.xlsx','.csv','.docx','.pdf'}}

def sync_folder(project,source):
    root=Path(source['folder_path']); kind=source['source_type']
    if not root.is_dir(): raise ValueError('Source folder unavailable')
    documents.ensure_schema()
    created=updated=skipped=0
    with engine.begin() as c:
        c.execute(text('SELECT pg_advisory_xact_lock(:id)'),{'id':source['id']})
        for path in sorted(root.rglob('*')):
            if not path.is_file() or path.is_symlink() or path.name.startswith('~$') or path.suffix.lower() not in FORMATS[kind]: continue
            if not path.resolve().is_relative_to(root.resolve()): continue
            with path.open('rb') as f: raw=f.read(10*1024*1024+1)
            if len(raw)>10*1024*1024: raise ValueError('File exceeds 10 MiB: '+path.name)
            version=hashlib.sha256(raw).hexdigest(); rel=path.relative_to(root).as_posix()
            old=c.execute(text('SELECT version FROM ci_python_hub_files WHERE source_id=:id AND path=:p'),dict(id=source['id'],p=rel)).scalar_one_or_none()
            if old==version and path.suffix.lower() in {'.xlsx','.csv'}: skipped+=1; continue
            name=f"hub/{source['id']}/{rel}"
            count=0
            if path.suffix.lower() in {'.xlsx','.csv'}:
                from routers.python_trace_router import Mapping,save_mapping
                for sheet,number,row in records(path.name,raw):
                    content=row_text(sheet,number,row)
                    documents.ingest(project,f'{name}#{sheet}:{number}',version,content)
                    if kind=='MAPPING_FOLDER':
                        attribute=row.get('Source attribute') or row.get('Target attribute')
                        if not attribute: raise ValueError('Mapping requires Source attribute or Target attribute header')
                        save_mapping(Mapping(project_path=project,document=f'{name}#{sheet}',version=version,row_number=number,attribute=attribute,rule=content))
                    count+=1
                if not count: raise ValueError('No spreadsheet data rows: '+rel)
            else:
                content=FileTextExtractor().extract(path.name,raw)
                if len(content)>500000: raise ValueError('Extracted text exceeds limit')
                outcome=documents.ingest(project,name,version,content)
                if old==version and outcome['status']=='UNCHANGED': skipped+=1; continue
            c.execute(text('INSERT INTO ci_python_hub_files VALUES (:id,:p,:v,:n) ON CONFLICT(source_id,path) DO UPDATE SET version=excluded.version,row_count=excluded.row_count'),dict(id=source['id'],p=rel,v=version,n=count))
            if old: updated+=1
            else: created+=1
    return dict(status='INDEXED',provider='pgvector',created=created,updated=updated,skipped=skipped)

@router.get('/inventory')
def inventory(project_path:str):
    p=scope(project_path); schema()
    with engine.begin() as c:
        result=c.execute(text('SELECT h.source_type,f.path AS filename,f.version,f.row_count,h.folder_path AS source_ref,h.enabled FROM ci_python_hub_files f JOIN ci_python_hub h ON h.id=f.source_id WHERE h.project_path=:p ORDER BY h.id,f.path'),{'p':p}).mappings()
        return {'documents':[dict(r,project_path=p) for r in result]}
