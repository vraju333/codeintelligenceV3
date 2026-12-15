"""Validated source scope, adapted from the Java edition's immutable ASK contract."""
from dataclasses import dataclass, asdict
import re

@dataclass(frozen=True)
class AskQuery:
    intent: str
    target: str
    page: int
    sources: tuple[str, ...]
    origin: str = 'RULES'
    old_value: str | None = None
    new_value: str | None = None
    def to_dict(self):
        data = asdict(self)
        if self.intent != 'historical_change':
            data.pop('old_value'); data.pop('new_value')
        return data


def compile_query(question, parsed, gap=False):
    kind,target,page=parsed
    q=question.strip().rstrip('?.').strip()
    if gap and kind=='requirements':
        return AskQuery('requirement_gap_analysis',target,page,('JIRA','DOCUMENTS','SOURCE_CODE'))
    from services.agent.historical_change import parse_change
    change = parse_change(question)
    if change:
        symbol, old, new, change_page = change
        return AskQuery('historical_change', symbol, change_page, ('GIT',), old_value=old, new_value=new)
    from services.agent.file_history import parse_file_history
    file_query = parse_file_history(question)
    if file_query and kind != "jira":
        return AskQuery("file_history", file_query[0], file_query[1], ("GIT",))
    from services.agent.code_evidence_queries import special_route
    special = special_route(q)
    if special:
        intent, target, sources = special
        return AskQuery(intent, target, 1, sources)
    # Generic explicit operation grammar; no repository-specific vocabulary.
    identifier = r'([A-Za-z_]\w*)'
    for pattern, intent, sources in (
        (r'(?:which|what|list|show) (?:python )?(?:methods|functions|source references) (?:reference|references|use|are using|for) '+identifier, 'symbol_references', ('SOURCE_CODE',)),
        (r'(?:what is the |show |analyze )?impact of (?:changing|modifying|updating) '+identifier, 'symbol_impact', ('SOURCE_CODE','GIT','JIRA','DOCUMENTS','MAPPING','QA')),
        (r'(?:show |give me )?([A-Z][A-Z0-9_]*-\d+) details(?: please)?', 'jira_details', ('GIT','JIRA','DOCUMENTS')),
    ):
        match = re.fullmatch(pattern, q, re.I)
        if match:
            return AskQuery(intent, match[1].upper() if intent == 'jira_details' else match[1], page, sources)
    # Explicit JIRA-only requests must not fall through to cross-source retrieval.
    # Keep historical, gap and mixed-source requests on their existing paths.
    if kind == 'requirements':
        m = re.fullmatch(r'(?:show |find |list |get |give me )?(?:all )?(?:jira (?:details|tickets?|issues?)|jiras?)(?:\s+(?:for|of|about|related to|on))?\s+(.+?)(?:\s+please)?', q, re.I)
        if m and not re.search(r'\b(?:and|with|along with)\s+(?:the\s+)?(?:git|commits?|history|code|documents?|brd|fsd|mappings?|qa|test cases?)\b|\b(?:git history|historical|commits?|code changes)\b', m[1], re.I):
            return AskQuery('requirements', m[1], page, ('JIRA',))
    for pattern,intent,source in [(r'(?:attribute )?mappings?(?: documents?| rules?| rows?| details)?', 'attribute_mapping','MAPPING'),(r'(?:qa )?test cases?|qa documents?','qa_test_cases','QA')]:
        m=re.fullmatch(r'(?:show |find |list |get )?(?:all )?(?:'+pattern+r')\s+(?:for|of|related to)\s+([\w.]+(?:[ -][\w.]+)*?)(?:\s+please)?',q,re.I)
        if m and kind=='requirements': return AskQuery(intent,m[1],1,(source,))
    if kind=='jira' and re.search(r'\b(?:git|commits?|code changes|changed files|history)\b',q,re.I):
        return AskQuery(kind,target,page,('GIT','JIRA'))
    if kind=='symbol_jira': return AskQuery(kind,target,page,('GIT','JIRA'))
    if kind=='symbol': return AskQuery(kind,target,page,('GIT',))
    return AskQuery(kind,target,page,('JIRA','DOCUMENTS') if kind=='requirements' else ('GIT','JIRA','DOCUMENTS'))


def normalized(value): return re.sub(r'[^a-z0-9]','',str(value).lower())

def row_match(row, target, source, linked=False):
    if source=='MAPPING':
        if not row.get('Mapping ID'): return None
        if normalized(target) in (normalized(row.get('Source attribute','')),normalized(row.get('Target attribute',''))): return 'DIRECT'
        if mentions(row.get('Transformation / constraint',''),target): return 'DEPENDENT'
    elif source=='QA' and row.get('Test ID'):
        if any(mentions(row.get(k,''),target) for k in ('Scenario','Input','Expected result','Attribute')): return 'DIRECT'
        if linked: return 'REQUIREMENT_REFERENCE'
    return None

def mentions(value,target):
    words=re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',str(value)).lower()
    parts=re.findall(r'[a-z0-9]+',re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',target).lower())
    return bool(parts and re.search(r'(?<![a-z0-9])'+r'[ _-]*'.join(map(re.escape,parts))+r'(?![a-z0-9])',words))
