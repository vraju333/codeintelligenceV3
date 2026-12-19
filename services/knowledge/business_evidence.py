"""Keep reference-only mismatches out of supporting evidence."""
from services.knowledge.cross_source_relevance import query_relevant,ticket_keys,source_status,row_data,qa_text,terms,topical

def select_evidence(query,candidates,requirements):
    bykey={r['jira_id']:r for r in requirements}; out=[]; seen=set()
    anchors={k for d in candidates if query_relevant(query,d) and not row_data(d) and not qa_text(d["content"].splitlines()[0]) for k in ticket_keys(d)}
    for d in candidates:
        content=d['content']; ids=ticket_keys(d); row=row_data(d); label=content.splitlines()[0] if content else ''
        category='QA' if 'Test ID' in row or qa_text(label) else 'MAPPING' if row else 'REQUIREMENT'
        direct=query_relevant(query,d)
        if row and category in ('QA','MAPPING'):
            from services.agent.python_ask_dsl import row_match
            direct = direct or bool(row_match(row,query,category)) or bool(ids & set(query.upper().split()))
        matching=[bykey[k] for k in ids if k in bykey and bykey[k].get('corroboration_status')=='TOPICAL_OVERLAP_ONLY']
        if not direct:
            if category=='REQUIREMENT':
                if not any(source_status(r,d)=='TOPICAL_OVERLAP_ONLY' for r in matching): continue
            elif category=='QA':
                if not matching and not (ids & anchors and "Test ID" in row): continue
            else: continue
        identity=(d.get('document'),d.get('version'),d.get('chunk'),content)
        if identity in seen: continue
        seen.add(identity)
        item=dict(d,evidence_label=label,evidence_category=category)
        if category=="QA" and ids & anchors and not matching:
            item["corroboration_status"]="CONTENT_NOT_CORROBORATED"
        out.append(item)
    return out
