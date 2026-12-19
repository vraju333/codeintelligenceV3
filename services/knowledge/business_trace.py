"""Read-only structured business traceability over existing indexed chunks."""
from services.agent.python_ask_dsl import business_match, row_match
from services.knowledge.cross_source_relevance import row_data, ticket_keys, substantive
from services.agent.history_index import KEY
from services.jira.relevance import tokens


def topic_keys(target, documents, requirements=(), include_mapping=True, require_doc_agreement=False):
    """Use actual ticket references and meaningful topic terms, never invented links."""
    explicit = {k for k in KEY.findall(target.upper())}
    if explicit:
        return explicit
    keys,mismatched = set(),set()
    for item in documents:
        if not substantive(item):
            continue
        row = row_data(item)
        if row:
            if include_mapping and row_match(row, target, 'MAPPING'):
                keys.update(ticket_keys(item))
        elif business_match(item['content'], target):
            keys.update(ticket_keys(item))
        else:
            mismatched.update(ticket_keys(item))
    for req in requirements:
        if business_match(' '.join((req.get('title') or '', req.get('requirement') or '')), target):
            if not require_doc_agreement or req['jira_id'] not in mismatched or req['jira_id'] in keys:
                keys.add(req['jira_id'])
    return keys



def historical_topic_match(value, target):
    """Retain qualifier evidence for unlinked JIRAs and Git subjects.

    Field-only retrieval remains broad elsewhere (mapping and QA). Here an
    unlinked candidate must support the requested business capability, not
    just mention the field. Explicit document/ticket links are handled
    separately.
    """
    query = tokens(target)
    if not query:
        return False
    if len(query) == 1:
        return business_match(value, target)
    families = (
        {'valid', 'invalid', 'validate', 'validates', 'validated', 'validating', 'validation', 'validations', 'validator', 'validators'},
        {'map', 'maps', 'mapped', 'mapping', 'mappings'},
        {'test', 'tests', 'tested', 'testing'},
        {'scenario', 'scenarios'}, {'case', 'cases'},
    )
    def canonical(word):
        return next((min(family) for family in families if word in family), word)
    return {canonical(w) for w in query} <= {canonical(w) for w in tokens(value)}


def historical_topic_keys(target, documents, requirements=()):
    """Keep traceable document associations and qualified direct JIRA matches."""
    explicit = set(KEY.findall(target.upper()))
    if explicit:
        return explicit
    keys = topic_keys(target, documents)
    for req in requirements:
        text = ' '.join((req.get('title') or '', req.get('requirement') or ''))
        if historical_topic_match(text, target):
            keys.add(req['jira_id'])
    return keys


def scoped_business_rows(project, source, target, chunks, requirements=()):
    """Preserve indexed row identities and execution status; never generate tests."""
    if target.strip() == '*':
        raise ValueError('A specific business topic or ticket is required')
    chunks=[d for d in chunks if d.get('project',project)==project]
    keys = topic_keys(target, chunks, requirements, require_doc_agreement=True) if source == 'QA' else set(KEY.findall(target.upper()))
    result = []
    for item in chunks:
        row = row_data(item)
        linked = bool(keys & ticket_keys(item))
        direct = row_match(row, target, source, linked)
        if source == 'MAPPING' and linked and row.get('Mapping ID'):
            direct = direct or 'REQUIREMENT_REFERENCE'
        if direct:
            result.append(dict(item, evidence_category=source, matched_by=direct,
                               implementation_verified=False, execution_verified=False))
    return result


def mapping_gaps(rows):
    """Report actual unresolved mapping documentation, not guessed code defects."""
    findings=[]
    for item in rows:
        row=row_data(item)
        fields=[]
        for label in ('Source attribute','Target attribute','Mandatory','Transformation / constraint'):
            value=str(row.get(label) or '').strip()
            words=value.casefold()
            if not value or words in ('unknown','unconfirmed','tbd','to be determined','not specified','?') or any(marker in words for marker in ('to verify','to be verified','not confirmed','to be confirmed')):
                fields.append(dict(field=label,value=value,status='UNCONFIRMED' if value else 'MISSING'))
        if fields:
            findings.append(dict(mapping_id=row.get('Mapping ID'),document=item['document'],
                                 version=item['version'],chunk=item['chunk'],jira_keys=sorted(ticket_keys(item)),
                                 fields=fields,status='DOCUMENTATION_GAP'))
    return dict(status='FOUND' if findings else ('NO_EXPLICIT_GAPS' if rows else 'NOT_FOUND'),
                scope='Explicit missing or unconfirmed mapping fields only; not a source-code defect determination',
                checked_rows=len(rows),findings=findings)
