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
    owner: str = ''
    old_value: str | None = None
    new_value: str | None = None
    def to_dict(self):
        data = asdict(self)
        if self.intent != 'historical_change':
            data.pop('old_value'); data.pop('new_value')
        return data


def compile_query(question, parsed, gap=False, project=None):
    kind,target,page=parsed
    q=question.strip().rstrip('?.').strip()
    from services.agent.history_index import KEY
    # Multi-ticket requests must reach the structured planner rather than
    # the legacy single-requirement gap shortcut. Only extract ticket entities.
    if gap and kind=='requirements' and len(set(KEY.findall(q.upper())))<2:
        return AskQuery('requirement_gap_analysis',target,page,('JIRA','DOCUMENTS','SOURCE_CODE'))
    from services.agent.historical_change import parse_change
    change = parse_change(question)
    if change:
        symbol, old, new, change_page = change
        return AskQuery('historical_change', symbol, change_page, ('GIT',), old_value=old, new_value=new)
    from services.agent.file_history import parse_file_history
    file_query = parse_file_history(question)
    if file_query and not file_query[0].lower().endswith(".py") and project is not None:
        import subprocess
        from services.agent.file_history import resolve_paths
        try:
            paths=subprocess.check_output(["git","-C",str(project),"ls-tree","-r","--name-only","HEAD"],text=True,timeout=5).splitlines()
            if not resolve_paths(file_query[0], [p for p in paths if p.endswith(".py")]): file_query=None
        except (OSError,subprocess.SubprocessError): file_query=None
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
        if m and kind=='requirements': return AskQuery(intent,m[1],page,(source,))
    if kind=='jira' and re.search(r'\b(?:git|commits?|code changes|changed files|history)\b',q,re.I):
        return AskQuery(kind,target,page,('GIT','JIRA'))
    if kind=='symbol_jira': return AskQuery(kind,target,page,('GIT','JIRA'))
    if kind=='symbol': return AskQuery(kind,target,page,('GIT',))
    if kind == 'requirements':
        from services.agent.python_intent import classify, validate, SOURCES
        try:
            intent, entity, owner = validate(classify(question), question)
            # Keep the LLM's requested operation. If it selected topic history
            # but the entire normalized target is an explicitly declared
            # identifier, ground the retrieval against the actual source.
            # No question-pattern classifier or repository vocabulary.
            if intent == 'historical_topic' and project is not None:
                from services.agent.code_evidence_queries import source_references
                from services.agent.python_history_search import variants
                candidate = '_'.join(entity.replace('-', ' ').split())
                if candidate.isidentifier():
                    names = variants(candidate)
                    candidate = next((n for n in names if n == n.lower()), candidate)
                    # A failed source lookup is not an LLM failure: retain
                    # the original topic plan rather than guessing a symbol.
                    try:
                        evidence = source_references(project, candidate, owner)
                    except (OSError, ValueError):
                        evidence = {}
                    from pathlib import PurePosixPath
                    declarations=[d for d in evidence.get('declarations',[])
                                  if not any(part.lower() in {'test','tests','testing','fixtures','mocks','benchmarks'} for part in PurePosixPath(d.get('path','')).parts[:-1])
                                  and not PurePosixPath(d.get('path','')).stem.lower().startswith('test_')]
                    if declarations:
                        intent, entity = 'symbol', candidate
            return AskQuery(intent, entity, page, SOURCES[intent], origin='LLM', owner=owner)
        except Exception:
            return AskQuery('intent_unavailable', target, page, (), origin='LLM_UNAVAILABLE')
    return AskQuery(kind,target,page,('GIT','JIRA','DOCUMENTS'))


def business_match(value, target):
    """Match meaningful topic tokens or a complete field name, not substrings."""
    from services.jira.relevance import tokens
    qualifier = {'validation', 'validations', 'mapping', 'mappings', 'test', 'tests', 'cases', 'scenario', 'scenarios'}
    query = tokens(target)
    meaningful = [w for w in query if w not in qualifier]
    if not meaningful: return False
    if len(meaningful)==len(query):
        return mentions(value,target)
    words=tokens(str(value))
    return any(words[i:i+len(meaningful)]==meaningful for i in range(len(words)))


def mapping_field_match(value, target):
    from services.jira.relevance import tokens
    if normalized(value)==normalized(target): return True
    # Broad single-word targets match identifier components; compound named
    # fields must match the full identifier, not another field with a suffix.
    query=[w for w in tokens(target) if w not in {'validation','validations','mapping','mappings'}]
    return bool(query and (normalized(value)==''.join(query) or (len(query)==1 and query[0] in tokens(str(value)))))


def normalized(value): return re.sub(r'[^a-z0-9]','',str(value).lower())

def row_match(row, target, source, linked=False):
    if not normalized(target): return None
    if source=='MAPPING':
        if not row.get('Mapping ID'): return None
        if any(mapping_field_match(row.get(k,''),target) for k in ('Source attribute','Target attribute')): return 'DIRECT'
        if business_match(row.get('Transformation / constraint',''),target): return 'DEPENDENT'
    elif source=='QA' and row.get('Test ID'):
        if any(business_match(row.get(k,''),target) for k in ('Scenario','Input','Expected result','Attribute','Test case','Preconditions','Steps','Actual result')): return 'DIRECT'
        if linked: return 'REQUIREMENT_REFERENCE'
    return None

def mentions(value,target):
    words=re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',str(value)).lower()
    parts=re.findall(r'[a-z0-9]+',re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',target).lower())
    return bool(parts and re.search(r'(?<![a-z0-9])'+r'[ _-]*'.join(map(re.escape,parts))+r'(?![a-z0-9])',words))
