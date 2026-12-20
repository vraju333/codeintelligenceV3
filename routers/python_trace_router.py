import re
import logging
from time import perf_counter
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
logger=logging.getLogger('uvicorn.error')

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
    started=perf_counter()
    project=scope(project_path); kind,target,page=parse_question(question)
    result=dict(project=project,question=question,intent=kind,implementation_verified=False,execution_verified=False)
    from services.agent.python_ask_dsl import compile_query
    from services.knowledge.implementation_gap import is_gap_question
    plan=compile_query(question,(kind,target,page),is_gap_question(question), project=_history_project(project))
    result['retrieval_dsl']=plan.to_dict()
    result['intent']=plan.intent
    kind,target,page=plan.intent,plan.target,plan.page
    if kind == "requirement_gap_analysis":
        kind = "requirements"
    if kind=='intent_unavailable':
        return dict(result,status='INTENT_UNAVAILABLE',reason='Configured intent model did not return a valid response')
    if kind=='historical_topic':
        from services.agent.historical_topic import search_topic
        result['history']=search_topic(_history_project(project),target,page)
        from services.agent.git_commit_links import attach_commit_links
        attach_commit_links(project,result['history'])
        return attach_links(result)
    if plan.intent in ('jira_code_comparison','jira_regression_comparison'):
        from services.agent.jira_range import compare_jiras
        from services.agent.jira_symbol_comparison import compare_symbols
        keys=plan.target.split(',')
        repo=_history_project(project)
        # Ticket member snapshots only; do not rerun intermediate range patch retrieval.
        ticket_scope=compare_jiras(repo,*keys,ticket_scope_only=True)
        result['jira_comparison_scope']=ticket_scope
        result['jira_code_comparison']=compare_symbols(repo,ticket_scope,keys)
        rows=db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(keys)).all()
        result['requirements']=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['missing_jira_keys']=sorted(set(keys)-{r.jira_id for r in rows})
        if plan.intent=='jira_regression_comparison':
            from services.knowledge.jira_regression_comparison import compare_existing_qa
            documents.ensure_schema()
            result['jira_regression_comparison']=compare_existing_qa(project,keys,documents.business_chunks(project),result['jira_code_comparison'])
        return attach_links(result)
    if plan.intent == 'jira_comparison':
        from services.agent.jira_range import compare_jiras
        from services.agent.git_commit_links import attach_commit_links
        keys=plan.target.split(',')
        result['history']=compare_jiras(_history_project(project),*keys,page=page)
        rows=db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(keys)).all()
        result['requirements']=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        attach_commit_links(project,result['history'])
        return attach_links(result)
    if plan.intent == 'topic_jira_history':
        return topic_history(project, target, page, result, db)
    if plan.intent == 'jira_details':
        from services.agent.git_commit_links import attach_commit_links
        rows = db.query(JiraKnowledge).filter_by(project_path=project,jira_id=plan.target).all()
        result['requirements'] = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['history'] = jira_history(_history_project(project),plan.target,plan.page)
        attach_commit_links(project,result['history'])
        result['business_evidence'] = exact_ticket_evidence(project,{plan.target})
        from services.knowledge.implementation_gap import analyze, has_supported_constraints
        if has_supported_constraints(result['requirements']):
            result['implementation_gap']=analyze(_history_project(project),result['requirements'])
            result['retrieval_dsl']=dict(result['retrieval_dsl'],sources=(*plan.sources,'SOURCE_CODE'))
        return attach_links(result)
    if plan.intent == 'requirement_gap_analysis':
        from services.knowledge.implementation_gap import analyze, TICKET
        requested = set(TICKET.findall(question.upper()))
        if requested:
            rows=db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(requested)).all()
            result['requirements']=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
            result['missing_jira_keys']=sorted(requested-{r['jira_id'] for r in result['requirements']})
            result['business_evidence']=exact_ticket_evidence(project,requested)
            result['implementation_gap']=analyze(_history_project(project),result['requirements']) if result['requirements'] else dict(status='UNABLE_TO_VERIFY',scope='Committed Git HEAD; static comparison only',checks=[],reason='No indexed JIRA requirement for the requested ticket.')
            return attach_links(result)
    if plan.intent == 'file_history':
        from services.agent.file_history import file_history
        from services.agent.git_commit_links import attach_commit_links
        result['history'] = file_history(_history_project(project), plan.target, plan.page)
        from services.agent.source_snapshot import attach_diffs
        attach_diffs(_history_project(project),result['history'].get('commits',[]))
        attach_commit_links(project, result['history'])
        return attach_links(result)
    if plan.intent == 'attribute_listing':
        from services.agent.code_evidence_queries import list_attributes
        result['source_evidence'] = list_attributes(_history_project(project),plan.owner)
        return result
    if plan.intent in ('attribute_mapping','qa_test_cases','mapping_gap_analysis'):
        from services.knowledge.business_trace import mapping_gaps
        documents.ensure_schema()
        requirements=[]
        if plan.intent=='qa_test_cases':
            rows=db.query(JiraKnowledge).filter_by(project_path=project).all()
            requirements=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['business_evidence']=documents.scoped_rows(project,plan.sources[0],plan.target,requirements)
        result['evidence_status']='FOUND' if result['business_evidence'] else 'NOT_FOUND'
        if plan.intent in ('attribute_mapping','mapping_gap_analysis'):
            result['mappings']=mappings(project,plan.target)
            if result['mappings']: result['evidence_status']='FOUND'
        if plan.intent=='mapping_gap_analysis':
            result['mapping_gap']=mapping_gaps(result['business_evidence'])
        return attach_links(result)
    if plan.intent in ('literal_history','removal_reason','current_domain','symbol_references','symbol_impact','commit_comparison','current_attribute'):
        from services.agent.code_evidence_queries import literal_history, source_references, compare_commits
        from services.agent.git_commit_links import attach_commit_links
        from services.knowledge.implementation_gap import analyze
        repo = _history_project(project)
        if plan.intent in ('symbol_references','symbol_impact','current_attribute'):
            impact_started=perf_counter()
            if plan.intent=='symbol_impact':
                logger.info('CI_IMPACT start planner=%.3fs',impact_started-started)
            result['source_evidence'] = source_references(repo,plan.target,plan.owner)
            if plan.intent == 'current_attribute':
                from services.agent.configuration_defaults import resolve_configuration_defaults
                result['source_evidence']['configuration_defaults'] = resolve_configuration_defaults(repo,result['source_evidence'])
            if plan.intent == 'symbol_impact':
                evidence = result['source_evidence']
                stage=perf_counter()
                logger.info('CI_IMPACT source=%.3fs refs=%d status=%s',stage-impact_started,len(evidence['references']),evidence['status'])
                history = _historical_search(project,plan.target,1,False,owner_scope=plan.owner,diff_budget=25)
                logger.info('CI_IMPACT history=%.3fs commits=%d status=%s',perf_counter()-stage,history.get('total_commits',0),history.get('status'))
                stage=perf_counter()
                keys = {k for c in history.get('commits',[]) for k in re.findall(r'\b[A-Z][A-Z0-9_]*-\d+\b',c.get('subject',''))}
                rows = db.query(JiraKnowledge).filter(JiraKnowledge.project_path==project,JiraKnowledge.jira_id.in_(keys)).all() if keys else []
                result['requirements'] = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
                result['history'] = history
                documents.ensure_schema()
                from services.knowledge.business_trace import scoped_business_rows
                chunks=documents.business_chunks(project)
                result['business_evidence'] = scoped_business_rows(project,'MAPPING',plan.target,chunks) + scoped_business_rows(project,'QA',plan.target,chunks)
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
                from services.knowledge.impact_integrity import reconcile_impact_references
                result.update(reconcile_impact_references(plan.target, result['requirements'], result['business_evidence']))
                logger.info('CI_IMPACT business=%.3fs rows=%d',perf_counter()-stage,len(result['business_evidence']))
                stage=perf_counter()
                from services.agent.python_operation_evidence import operation_evidence
                result['operation_evidence'] = operation_evidence(repo, evidence)
                logger.info('CI_IMPACT operations=%.3fs count=%d status=%s',perf_counter()-stage,len(result['operation_evidence']['operations']),result['operation_evidence']['status'])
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
            from services.agent.source_snapshot import attach_diffs
            attach_diffs(repo,[c for c in result['history'].get('commits',[]) if 'git_diffs' not in c])
            attach_commit_links(project,result['history'])
        if plan.intent=='symbol_impact':
            logger.info('CI_IMPACT total=%.3fs',perf_counter()-started)
        return attach_links(result)
    if plan.intent=='historical_change':
        result['history'] = _historical_search(project, plan.target, plan.page, logical=False, change=(plan.old_value, plan.new_value))
    elif kind=='jira':
        rows=db.query(JiraKnowledge).filter_by(project_path=project,jira_id=target).all()
        result['requirements']=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['history']=jira_history(_history_project(project),target,page)
    elif kind=='symbol_jira':
        history = historical_search(project,target,page,True,owner_scope=plan.owner)
        result['history'] = history
        if history.get('status')=='NOT_FOUND' and not plan.owner and '.' not in target:
            # The planner may normalize a business capability into a nonexistent symbol.
            # Only promote actual document/JIRA links, and keep absence of Git explicit.
            return topic_history(project,target,page,result,db,original_symbol=True)
        keys = sorted({key for commit in history.get('commits', []) for key in commit.get('jira_keys', [])})
        rows = db.query(JiraKnowledge).filter(JiraKnowledge.project_path == project, JiraKnowledge.jira_id.in_(keys)).all() if keys else []
        result['requirements'] = [dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in rows]
        result['missing_jira_keys'] = sorted(set(keys) - {r.jira_id for r in rows})
        result['requirement_scope'] = 'JIRA keys from historical commits on this page'
    elif kind=='symbol':
        result['history']=historical_search(project,target,page,False,owner_scope=plan.owner)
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
    # For a structured field target, do not promote chunks matching only part of its name.
    if plan.origin == 'LLM' and plan.intent == 'requirements' and '_' in target and target.isidentifier():
        from services.agent.python_ask_dsl import mentions
        result['document_candidates'] = [d for d in result['document_candidates'] if mentions(d.get('content',''),target)]
        result['requirements'] = [r for r in result['requirements'] if mentions((r.get('title') or '')+' '+(r.get('requirement') or ''),target)]
        candidates = [r for r in candidates if mentions((r.get('title') or '')+' '+(r.get('requirement') or ''),target)]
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
    from services.knowledge.implementation_gap import analyze
    if kind == 'requirements' and plan.intent == 'requirement_gap_analysis':
        result['intent'] = 'requirement_gap_analysis'
        result['implementation_gap'] = analyze(_history_project(project),result.get('requirements', []))
    return attach_links(result)



def exact_ticket_evidence(project, keys):
    from services.knowledge.cross_source_relevance import row_data
    documents.ensure_schema()
    evidence=[]
    for item in documents.referenced_sections(project,keys):
        row=row_data(item)
        category='QA' if 'Test ID' in row else 'MAPPING' if 'Mapping ID' in row else 'REQUIREMENT'
        evidence.append(dict(item,evidence_category=category))
    return evidence


def topic_history(project, target, page, result, db, original_symbol=False):
    from services.knowledge.business_trace import historical_topic_keys, scoped_business_rows
    from services.agent.git_commit_links import attach_commit_links
    from services.agent.jira_evidence_links import attach_links
    from services.knowledge.cross_source_relevance import ticket_keys
    documents.ensure_schema()
    chunks=documents.business_chunks(project)
    records=db.query(JiraKnowledge).filter_by(project_path=project).all()
    requirements=[dict(jira_id=r.jira_id,title=r.title,requirement=r.requirement) for r in records]
    keys=historical_topic_keys(target,chunks,requirements)
    # Existing index is queried for exact linked ticket subjects; no rebuilding or new embeddings.
    history=jira_history(_history_project(project),keys,page,topic=target)
    matched=set(history.get('matched_jira_keys',[]))
    result['history']=history
    result['requirements']=[dict(r,relationship='HISTORICAL_TICKET_COMMIT') for r in requirements if r['jira_id'] in matched]
    result['missing_jira_keys']=sorted(matched-{r['jira_id'] for r in requirements})
    result['requirements_without_confirmed_history']=[dict(r,relationship='BUSINESS_TOPIC_REFERENCE_ONLY') for r in requirements if r['jira_id'] in keys-matched]
    result['requirement_scope']='Document-linked or qualifier-matched JIRAs with exact indexed commit-subject evidence; other relevant tickets are listed separately without confirmed history.'
    result['business_evidence']=[d for source in ('MAPPING','QA') for d in scoped_business_rows(project,source,target,chunks,requirements) if ticket_keys(d)&keys]
    if original_symbol:
        result['fallback_scope']='Business-topic associations after no historical symbol match'
        # Expose expanded scope in the result so the UI does not hide it.
        result['retrieval_dsl']=dict(result['retrieval_dsl'],sources=('JIRA','GIT','DOCUMENTS'),fallback='topic_jira_history')
    attach_commit_links(project,history)
    return attach_links(result)
