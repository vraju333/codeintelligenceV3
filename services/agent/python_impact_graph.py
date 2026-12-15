"""Graph projection of project-scoped Python evidence; no inferred call edges."""

def build_graph(result):
    plan = result.get('retrieval_dsl', {})
    target = plan.get('target', '')
    nodes, edges = {}, {}
    def node(kind, key, label, file='', line=0):
        ident = f'{kind}:{key}'
        nodes.setdefault(ident, dict(id=ident, kind=kind, label=label, file=file, line=line))
        return ident
    def edge(a,b,status,file='',line=0):
        edges.setdefault((a,b,status,file,line),dict(**{'from':a,'to':b},status=status,file=file,line=line))
    evidence = result.get('source_evidence', {})
    if plan.get('intent') not in ('symbol_impact','symbol_references','attribute_mapping','jira_details'):
        return dict(nodes=[],edges=[],status='UNSUPPORTED_QUERY')
    anchor = node('jira' if plan['intent']=='jira_details' else 'attribute',target,target)
    for ref in evidence.get('references', []):
        path, owner, line = ref['path'],ref.get('owner',''),ref['line']
        kind = 'declaration' if ref.get('reference_kind')=='DECLARATION' else 'method' if ref.get('owner_kind')=='method' else 'source'
        n=node(kind,f'{path}:{owner}:{line}',owner or path,path,line)
        edge(anchor,n,'SOURCE_REFERENCE_ONLY',path,line)
    for req in result.get('requirements', []):
        key=req.get('jira_id')
        if key:
            n=node('jira',key,key+' — '+(req.get('title') or ''))
            if n!=anchor: edge(anchor,n,'HISTORICAL_TICKET_ASSOCIATION')
    for item in result.get('business_evidence', []):
        kind={'MAPPING':'mapping','QA':'qa','REQUIREMENT':'document'}.get(item.get('evidence_category'))
        if kind and item.get('document'):
            n=node(kind,item['document']+':'+str(item.get('chunk','')),item['document'].split('/')[-1])
            edge(anchor,n,'MAPPING_DOCUMENT_REFERENCE_ONLY' if kind=='mapping' else 'DOCUMENT_REFERENCE_ONLY')
    for c in result.get('history',{}).get('commits',[]):
        if c.get('sha'):
            n=node('commit',c['sha'],c['sha'][:10]+' — '+c.get('subject',''))
            edge(anchor,n,'HISTORICAL_COMMIT_REFERENCE')
    for n in nodes.values():
        key = n["id"].removeprefix("jira:")
        if n["kind"] == "jira" and key in result.get("jira_links", {}):
            n["url"] = result["jira_links"][key]
    return dict(attribute=target,nodes=list(nodes.values()) if edges else [],edges=list(edges.values()),status='FOUND' if edges else 'NOT_FOUND',scope='Static evidence associations; no verified call or runtime dataflow')
