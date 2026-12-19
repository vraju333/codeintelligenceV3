"""Conservative, owner-scoped classification of immutable Git snapshots."""
import ast
import copy
import io
import re
import subprocess
import tokenize
import warnings
from time import monotonic

UNKNOWN = 'UNCLASSIFIED_CHANGE'


def owners(source):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        warnings.simplefilter('ignore', DeprecationWarning)
        tree = ast.parse(source, type_comments=True)
    result = {}
    def visit(node, prefix=()):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = (*prefix, node.name)
            if not isinstance(node, ast.ClassDef):
                result.setdefault('.'.join(prefix), []).append(node)
        for child in ast.iter_child_nodes(node):
            visit(child, prefix)
    visit(tree)
    return result


def dump(node):
    return ast.dump(node, include_attributes=False)


def without_docs(node):
    node = copy.deepcopy(node)
    for item in ast.walk(node):
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and ast.get_docstring(item, clean=False) is not None:
            item.body.pop(0)
    return dump(node)


def header(node):
    node = copy.deepcopy(node)
    node.body = []
    return dump(node)


def tokens(source, node):
    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
    # Tokenize the entire file to preserve multiline string and indentation context.
    selected = [t for t in tokenize.generate_tokens(io.StringIO(source).readline)
                if start <= t.start[0] <= node.end_lineno]
    comments = [t.string for t in selected if t.type == tokenize.COMMENT]
    code = [(t.type, t.string) for t in selected if t.type not in
            {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}]
    return comments, code


def classify_owner(old, new, owner):
    try:
        a, b = owners(old).get(owner, []), owners(new).get(owner, [])
        if len(a) > 1 or len(b) > 1 or not (a or b):
            return UNKNOWN
        if not a or not b:
            return 'DECLARATION_CHANGE'
        a, b = a[0], b[0]
        ac, at = tokens(old, a)
        bc, bt = tokens(new, b)
        if dump(a) == dump(b):
            if ac != bc:
                return 'COMMENT_ONLY' if at == bt else UNKNOWN
            start_a = min([a.lineno] + [d.lineno for d in a.decorator_list])
            start_b = min([b.lineno] + [d.lineno for d in b.decorator_list])
            return 'FORMATTING_ONLY' if old.splitlines()[start_a-1:a.end_lineno] != new.splitlines()[start_b-1:b.end_lineno] else UNKNOWN
        if without_docs(a) == without_docs(b):
            return 'DOCSTRING_ONLY' if ac == bc else UNKNOWN
        if header(a) != header(b) and [dump(x) for x in a.body] == [dump(x) for x in b.body]:
            return 'DECLARATION_CHANGE'
        return 'FUNCTIONAL_CHANGE_CANDIDATE'
    except (SyntaxError, ValueError, tokenize.TokenError, RecursionError):
        return UNKNOWN


def enrich_page(project, commits, budget=2.0):
    """Read only displayed commits; never modify index or suppress evidence."""
    deadline = monotonic() + budget
    cache = {}
    def read(revision, path):
        key = revision, path
        if key not in cache:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return None
            try:
                result = subprocess.run(['git', '-C', str(project), 'show', revision + ':' + path],
                                        capture_output=True, timeout=remaining, check=True)
                cache[key] = result.stdout.decode('utf-8') if len(result.stdout) <= 1000000 else None
            except (OSError, subprocess.SubprocessError, UnicodeError):
                cache[key] = None
        return cache[key]
    for commit in commits:
        classified = {}
        root = False
        if monotonic() < deadline:
            try:
                parents=subprocess.check_output(['git','-C',str(project),'rev-list','--parents','-n','1',commit['sha']],stderr=subprocess.DEVNULL,timeout=max(.001,deadline-monotonic())).split()
                root=len(parents)==1
            except (OSError,subprocess.SubprocessError):
                pass
        for match in commit['matches']:
            match['change_classification'] = UNKNOWN
            if root and match.get('line','').startswith('+') and match.get('path','').endswith('.py'):
                match['change_classification']='ROOT_SNAPSHOT_ADDITION'
                continue
            owner = re.search(r'\[CI_AST_OWNER:([^\]]+)\]', match['hunk'])
            path = match['path']
            if not owner or not path.endswith('.py') or monotonic() >= deadline:
                continue
            key = path, owner.group(1)
            if key not in classified:
                old = read(commit['sha'] + '^', path)
                new = read(commit['sha'], path)
                classified[key] = classify_owner(old, new, key[1]) if old is not None and new is not None else UNKNOWN
            match['change_classification'] = classified[key]
        labels = {m['change_classification'] for m in commit['matches']}
        commit['change_classification'] = next(iter(labels)) if len(labels) == 1 and commit.get('match_count', len(commit['matches'])) == len(commit['matches']) else UNKNOWN
