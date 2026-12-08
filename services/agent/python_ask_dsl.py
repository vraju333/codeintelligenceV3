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
    def to_dict(self): return asdict(self)


def compile_query(question, parsed, gap=False):
    kind,target,page=parsed
    q=question.strip().rstrip('?.').strip()
    if gap and kind=='requirements':
        return AskQuery('requirement_gap_analysis',target,page,('JIRA','DOCUMENTS','SOURCE_CODE'))
    for pattern,intent,source in [(r'(?:attribute )?mappings?(?: documents?| rules?| rows?)?', 'attribute_mapping','MAPPING'),(r'(?:qa )?test cases?|qa documents?','qa_test_cases','QA')]:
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
