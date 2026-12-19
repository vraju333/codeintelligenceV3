"""Conservative static checks for explicit exact-digit business requirements.

Inspect literal Pydantic Field patterns in source; never execute project code
or infer validation from database storage, comments, tests or field names alone.
"""
import ast
import re
from services.agent.python_ask_dsl import normalized

_NUMBER_WORDS = {
    word: i for i, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen "
        "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
}
_RULE = re.compile(
    r'^(?:the\s+)?(?P<field>[a-zA-Z][a-zA-Z0-9_]*(?:[ -][a-zA-Z][a-zA-Z0-9_]*){0,7})'
    r'\s+(?:must|shall)\s+(?:contain|have|be|consist\s+of)\s+exactly\s+'
    r'(?P<count>[0-9]{1,4}|[a-zA-Z]+)\s+(?:numeric\s+|decimal\s+)?digits?$',
    re.I,
)


def digit_rules(requirement):
    """Only accept explicit, unqualified exact-length statements."""
    result = []
    for sentence in re.split(r'[.\n;]+', requirement or ''):
        match = _RULE.fullmatch(sentence.strip())
        if not match:
            continue
        field = match['field']
        # Do not misread negative or conditional subjects as a field name.
        if set(field.lower().split()) & {'if', 'unless', 'when', 'not', 'except', 'and', 'or'}:
            continue
        count = match['count'].lower()
        length = int(count) if count.isdecimal() else _NUMBER_WORDS.get(count)
        if length is not None and 0 < length <= 9999:
            entry = (field, length)
            if entry not in result:
                result.append(entry)
    return result


def exact_digit_count(pattern):
    if not isinstance(pattern, str):
        return None
    if pattern.startswith('^') and pattern.endswith('$'):
        body = pattern[1:-1]
    elif pattern.startswith(r'\A') and pattern.endswith(r'\Z'):
        body = pattern[2:-2]
    else:
        return None
    match = re.fullmatch(r'(?:\[0-9\]|\\d)\{([1-9][0-9]{0,3})\}', body)
    return int(match[1]) if match else None


def _qualified(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _qualified(node.value)
        return prefix + '.' + node.attr if prefix else ''
    return ''


def _pydantic_names(tree):
    fields, bases = set(), set()
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom) and statement.level == 0 and statement.module == 'pydantic':
            for name in statement.names:
                if name.name == 'Field':
                    fields.add(name.asname or name.name)
                if name.name == 'BaseModel':
                    bases.add(name.asname or name.name)
        elif isinstance(statement, ast.Import):
            for name in statement.names:
                if name.name == 'pydantic':
                    alias = name.asname or name.name
                    fields.add(alias + '.Field')
                    bases.add(alias + '.BaseModel')
    return fields, bases


def _fields(path, tree, field):
    field_names, bases = _pydantic_names(tree)
    # Include local subclasses only; do not guess at imported custom models.
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    model_names = set(bases)
    for _ in classes:
        previous = len(model_names)
        model_names.update(c.name for c in classes if any(_qualified(b) in model_names for b in c.bases))
        if previous == len(model_names):
            break
    for cls in classes:
        if cls.name not in model_names:
            continue
        for statement in cls.body:
            if not isinstance(statement, ast.AnnAssign) or not isinstance(statement.target, ast.Name):
                continue
            call = statement.value
            if not isinstance(call, ast.Call) or _qualified(call.func) not in field_names:
                continue
            options = {k.arg: k.value for k in call.keywords}
            aliases = [options[k].value for k in ('alias', 'validation_alias') if isinstance(options.get(k), ast.Constant) and isinstance(options[k].value, str)]
            if normalized(field) not in {normalized(x) for x in [statement.target.id, *aliases]}:
                continue
            patterns = [options[k] for k in ('pattern', 'regex') if k in options]
            if not patterns:
                continue
            pattern = patterns[0].value if len(patterns) == 1 and isinstance(patterns[0], ast.Constant) else None
            length = exact_digit_count(pattern)
            yield dict(path=path,line=statement.lineno,symbol=cls.name+'.'+statement.target.id,
                       pattern=pattern if isinstance(pattern,str) else None,implemented_length=length)


def compare_digit_rules(requirement, trees):
    checks = []
    for field, expected in digit_rules(requirement.get('requirement')):
        matches = [candidate for path, tree in trees.items() for candidate in _fields(path,tree,field)]
        item = dict(jira_id=requirement.get('jira_id'),constraint='EXACT_DIGIT_COUNT',
                    field=field,expected_length=expected,status='UNABLE_TO_VERIFY')
        if len(matches) != 1 or matches[0]['implemented_length'] is None:
            item.update(candidates=matches,reason='No unique literal exact-digit pattern for the requested field; static comparison is inconclusive.')
        else:
            match = matches[0]
            item.update(match,status='CONSTRAINT_MATCH' if match['implemented_length']==expected else 'REQUIREMENT_CONFLICT')
        checks.append(item)
    return checks
