import re
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import text
from database import engine, get_db
from db_models import JiraKnowledge
from routers.engineering_documents_router import scope, service as documents
from routers.project_router import historical_search, _history_project, _historical_search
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
        rows=c.execute(text("SELECT document,version,row_number,attribute,rule FROM ci_python_mappings WHERE project=:project AND regexp_replace(lower(attribute),'[^a-z0-9]','','g')=regexp_replace(lower(:attribute),'[^a-z0-9]','','g') ORDER BY document,version,row_number"),dict(project=project,attribute=attribute)).mappings().all()
    return [dict(r) for r in rows]

@router.get('/ask')
def ask(project_path: str, question: str=Query(...,min_length=1,max_length=2000), db: Session=Depends(get_db)):
    from services.agent.jira_evidence_links import attach_links
    project=scope(project_path); kind,target,page=parse_question(question)
    result=dict(project=project,question=question,intent=kind,implementation_verified=False,execution_verified=False)
    from services.agent.python_ask_dsl import compile_query
    from services.knowledge.implementation_gap import is_gap_question
    plan=compile_query(question,(kind,target,page),is_gap_question(question))
    result['retrieval_dsl']=plan.to_dict()
    result['intent']=plan.intent
    if plan.intent == 'jira_details':
        from services.agent.git_commit_links import attach_commit_links
        from services.knowledge.cross_source_relevance import row_data
        rows = db.query(JiraKnowledge).filter_by(project_path=project,jira_id=plan.target).all()
        result['requirements'] = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['history'] = jira_history(_history_project(project),plan.target,plan.page)
        attach_commit_links(project,result['history'])
        documents.ensure_schema()
        result['business_evidence'] = []
        for item in documents.referenced_sections(project,{plan.target}):
            row = row_data(item)
            category = 'QA' if 'Test ID' in row else 'MAPPING' if 'Mapping ID' in row else 'REQUIREMENT'
            result['business_evidence'].append(dict(item,evidence_category=category))
        return attach_links(result)
    if plan.intent == 'file_history':
        from services.agent.file_history import file_history
        from services.agent.git_commit_links import attach_commit_links
        result['history'] = file_history(_history_project(project), plan.target, plan.page)
        attach_commit_links(project, result['history'])
        return attach_links(result)
    if plan.intent in ('attribute_mapping','qa_test_cases'):
        documents.ensure_schema()
        result['business_evidence']=documents.scoped_rows(project,plan.sources[0],plan.target)
        if plan.intent=='attribute_mapping': result['mappings']=mappings(project,plan.target)
        return attach_links(result)
    if plan.intent in ('literal_history','removal_reason','current_domain','symbol_references','symbol_impact','commit_comparison'):
        from services.agent.code_evidence_queries import literal_history, source_references, compare_commits
        from services.agent.git_commit_links import attach_commit_links
        from services.knowledge.implementation_gap import analyze
        repo = _history_project(project)
        if plan.intent in ('symbol_references','symbol_impact'):
            result['source_evidence'] = source_references(repo,plan.target)
            if plan.intent == 'symbol_impact':
                evidence = result['source_evidence']
                history = historical_search(project,plan.target,1,False)
                keys = {k for c in history.get('commits',[]) for k in re.findall(r'\b[A-Z][A-Z0-9_]*-\d+\b',c.get('subject',''))}
                rows = db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(keys)).all() if keys else []
                result['requirements'] = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
                result['history'] = history
                documents.ensure_schema()
                result['business_evidence'] = documents.scoped_rows(project,'MAPPING',plan.target) + documents.scoped_rows(project,'QA',plan.target)
                from services.knowledge.business_evidence import select_evidence
                result['business_evidence'] += select_evidence(plan.target, documents.referenced_sections(project,keys), result['requirements'])
                from services.knowledge.cross_source_relevance import ticket_keys
                unique = {}
                for item in result['business_evidence']:
                    unique.setdefault((item.get('document'), item.get('version'), item.get('chunk')), item)
                result['business_evidence'] = list(unique.values())
                document_keys = {key for item in unique.values() for key in ticket_keys(item)}
                additional = document_keys - keys
                if additional:
                    extra = db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(additional)).all()
                    result['requirements'] += [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement,relationship='DOCUMENT_REFERENCE') for r in extra]
                result['functional_impact'] = dict(status=evidence['status'], scope='Direct static reference candidates; ticket links are historical associations, not verified downstream impact', affected_methods=[r for r in evidence['references'] if r.get('owner_kind')=='method'], declarations=[r for r in evidence['references'] if r.get('owner_kind')=='declaration'], related_ticket_keys=sorted(keys), history_status=history.get('status'))
        elif plan.intent == 'current_domain':
            rows = db.query(JiraKnowledge).filter_by(project_path=project).all()
            requirements = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows if plan.target.lower() in (r.requirement or '').lower()]
            result['requirements'] = requirements
            result['implementation_gap'] = analyze(repo,requirements)
        elif plan.intent == 'commit_comparison':
            history = jira_history(repo,plan.target,1)
            result['history'] = compare_commits(history)
        else:
            result['history'] = literal_history(repo,plan.target)
            if plan.intent == 'removal_reason':
                result['reason_status'] = 'NOT_ESTABLISHED'
                keys = {k for c in result['history'].get('commits',[]) for k in re.findall(r'\b[A-Z][A-Z0-9_]*-\d+\b',c['subject'])}
                rows = db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(keys)).all() if keys else []
                result['requirements'] = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        if 'history' in result:
            attach_commit_links(project,result['history'])
        return attach_links(result)
    if plan.intent=='historical_change':
        result['history'] = _historical_search(project, plan.target, plan.page, logical=False, change=(plan.old_value, plan.new_value))
    elif kind=='jira':
        rows=db.query(JiraKnowledge).filter_by(project_path=project,jira_id=target).all()
        result['requirements']=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['history']=jira_history(_history_project(project),target,page)
    elif kind=='symbol_jira':
        history = historical_search(project,target,page,True)
        result['history'] = history
        keys = sorted({key for commit in history.get('commits', []) for key in commit.get('jira_keys', [])})
        rows = db.query(JiraKnowledge).filter(JiraKnowledge.project_path == project, JiraKnowledge.jira_id.in_(keys)).all() if keys else []
        result['requirements'] = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['missing_jira_keys'] = sorted(set(keys) - {r.jira_id for r in rows})
        result['requirement_scope'] = 'JIRA keys from historical commits on this page'
    elif kind=='symbol':
        result['history']=historical_search(project,target,page,False)
    else:
        from services.jira.jira_knowledge_service import jira_knowledge_service
        from services.jira.relevance import select_candidates
        target=plan.target
        ticket = target.upper()
        if plan.sources == ('JIRA',) and re.fullmatch(r'[A-Z][A-Z0-9_]*-\d+', ticket):
            rows=db.query(JiraKnowledge).filter_by(project_path=project,jira_id=ticket).all()
            result['requirements']=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
            return attach_links(result)
        candidates=jira_knowledge_service.search(db,target,10,project_path=project)
        result['requirements']=select_candidates(candidates, query=target)
        result['retrieval_candidate_count']=len(candidates)
        result['retrieval_policy']='provisional compound-term and squared L2 gate; candidates are not verified requirements' 
    if result.get("history", {}).get("commits"):
        from services.agent.git_commit_links import attach_commit_links
        attach_commit_links(project, result["history"])
    if 'DOCUMENTS' not in plan.sources:
        return attach_links(result)
    documents.ensure_schema()
    result['document_candidates']=documents.search(project,target,10)
    if kind == 'requirements':
        from services.knowledge.cross_source_relevance import linked_candidates, reconcile
        from services.knowledge.cross_source_relevance import ticket_keys
        keys={k for d in result['document_candidates'] for k in ticket_keys(d)}
        known={r['jira_id'] for r in candidates}
        if keys-known:
            rows=db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(keys-known)).all()
            candidates += [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement,evidence_type='REQUIREMENT_CANDIDATE',implementation_verified=False) for r in rows]
        selected_keys={r['jira_id'] for r in result['requirements']}
        result['requirements'] = linked_candidates(target, candidates, result['requirements'], result['document_candidates'])
        linked_keys={r['jira_id'] for r in result['requirements']}
        existing={(d['document'],d['version'],d['chunk']) for d in result['document_candidates']}
        result['document_candidates'].extend(d for d in documents.referenced_sections(project,linked_keys) if (d['document'],d['version'],d['chunk']) not in existing)
        result['requirements'], result['jira_reference_warnings'], result['qa_requirements'], result['reference_conflicts'] = reconcile(target,result['requirements'],result['document_candidates'],selected_keys)
    from services.knowledge.business_evidence import select_evidence
    result['business_evidence'] = select_evidence(target, result['document_candidates'], result.get('requirements', []) + result.get('qa_requirements', []))
    from services.knowledge.implementation_gap import is_gap_question, analyze, TICKET
    if kind == 'requirements' and is_gap_question(question):
        result['intent'] = 'requirement_gap_analysis'
        requested = set(TICKET.findall(question.upper()))
        requirements = result.get('requirements', [])
        if requested:
            rows = db.query(JiraKnowledge).filter(JiraKnowledge.project_path == project, JiraKnowledge.jira_id.in_(requested)).all()
            requirements = [dict(jira_id=r.jira_id, title=r.title, requirement=r.requirement) for r in rows]
        result['implementation_gap'] = analyze(project, requirements)
    return attach_links(result)
