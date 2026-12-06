"""Historical syntax ownership, based on each side of a Git patch."""
import ast
import re
import warnings
from functools import lru_cache
from pathlib import PurePosixPath


def spans(source, suffix, qualified=False):
    if suffix == '.py':
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message=r".*invalid escape sequence.*", category=SyntaxWarning)
                warnings.filterwarnings("ignore", message=r".*invalid escape sequence.*", category=DeprecationWarning)
                tree = ast.parse(source)
        except SyntaxError:
            return []
        result = []
        def visit(node, owners=()):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                identity = '.'.join((*owners, node.name))
                fields = []
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Call):
                        fn = decorator.func
                        name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ''
                        if name in {'field_validator', 'validator'}:
                            fields.extend(a.value for a in decorator.args if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.isidentifier())
                start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                result.append((node.name, start, node.end_lineno, node.body[0].lineno, identity, tuple(sorted(set(fields)))))
                owners = (*owners, node.name)
            elif isinstance(node, ast.ClassDef):
                owners = (*owners, node.name)
            for child in ast.iter_child_nodes(node):
                visit(child, owners)
        visit(tree)
        return result
    return []


def annotate(project, sha, diff, git, source_spans=None, *, qualified=False):
    """Yield existing evidence tuples with explicit syntax ownership in hunk metadata."""
    @lru_cache(maxsize=64)
    def load(revision, path):
        if source_spans is not None:
            return source_spans(revision, path)
        return spans(git(project, 'show', revision+':'+path), PurePosixPath(path).suffix, qualified)
    old = new = None
    hunk = ''
    before = after = 0
    for line in diff.splitlines():
        if line.startswith('diff --git '):
            old = new = None; hunk = ''
        elif line.startswith('rename from '):
            old = line[len('rename from '):]
        elif line.startswith('rename to '):
            new = line[len('rename to '):]
            if old and new:
                yield new, '[CI_RENAME]', '+'+old+' -> '+new
        elif line.startswith('--- '):
            old = line[6:] if line.startswith('--- a/') else None
        elif line.startswith('+++ '):
            new = line[6:] if line.startswith('+++ b/') else None
        elif line.startswith('@@'):
            hunk = line
            m = re.match(r'@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@',line)
            if m: before, after = map(int,m.groups())
        elif hunk and line.startswith(('+','-')):
            added = line[0]=='+'
            path = new if added else old
            number = after if added else before
            if added: after += 1
            else: before += 1
            if not path: continue
            revision = sha if added else sha+'^'
            candidates = [s for s in load(revision,path) if s[1]<=number<=s[2]]
            tag = ''
            if candidates:
                span = min(candidates,key=lambda s:s[2]-s[1])
                name,start,end,body = span[:4]
                tag = ' [CI_AST_'+('BODY' if number>=body and number>start else 'DECL')+':'+name+']'
                if len(span)>4: tag += ' [CI_AST_OWNER:'+span[4]+']'
                if len(span)>5:
                    tag += ''.join(' [CI_FIELD_VALIDATOR:'+field+']' for field in span[5])
            yield new or old,hunk+tag,line
