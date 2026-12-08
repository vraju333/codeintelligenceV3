"""Conservative static comparison of explicit domain restrictions against Git HEAD."""
import ast
import re
import subprocess

DOMAIN = re.compile(r'(?<![\w.@-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}(?![\w-]|\.[\w.-])', re.I)
TICKET = re.compile(r'\b[A-Z][A-Z0-9_]*-\d+\b')


def is_gap_question(question):
    return bool(re.search(r'\b(?:requirement gaps?|implementation gaps?|implemented|missing requirements?|requirement.to.code)\b', question, re.I))


def compare_sources(requirements, sources):
    # Only explicit domain restriction requirements are supported in this release.
    results = []
    trees = {}
    for path, source in sources.items():
        try:
            trees[path] = ast.parse(source)
        except (SyntaxError, ValueError):
            continue
    for req in requirements:
        rule = req.get('requirement') or ''
        if not (re.search(r'\bdomains?\b', rule, re.I) and re.search(r'\b(?:reject|block|blocked|prohibit)\b', rule, re.I)):
            continue
        expected = sorted({x.lower() for x in DOMAIN.findall(rule)})
        if not expected:
            continue
        candidates = []
        for path, tree in trees.items():
            for node in tree.body:
                if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
                    continue
                name = node.targets[0].id
                if not re.search(r'domain', name, re.I) or not re.search(r'block|reject|den[yi]|prohibit', name, re.I):
                    continue
                if not isinstance(node.value, (ast.Set, ast.List, ast.Tuple)) or not all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in node.value.elts):
                    continue
                values = {v.value for v in node.value.elts}
                if not values.intersection(expected):
                    continue
                # Require a direct imported membership check; do not infer runtime rejection.
                module = path.removesuffix('.py').replace('/', '.')
                uses = []
                for consumer, ct in trees.items():
                    aliases = {a.asname or a.name for imp in ct.body if isinstance(imp, ast.ImportFrom) and imp.level == 0 and imp.module == module for a in imp.names if a.name == name}
                    if consumer == path:
                        aliases.add(name)
                    for cmp in ast.walk(ct):
                        if isinstance(cmp, ast.Compare) and any(isinstance(op, ast.In) and isinstance(rhs, ast.Name) and rhs.id in aliases for op, rhs in zip(cmp.ops, cmp.comparators)):
                            uses.append({'path': consumer, 'line': cmp.lineno})
                candidates.append((path, node.lineno, name, values, uses))
        item = {'jira_id': req.get('jira_id'), 'constraint': 'DOMAIN_CONFIGURATION', 'expected': expected, 'status': 'UNABLE_TO_VERIFY'}
        if len(candidates) == 1 and candidates[0][4]:
            path, line, name, values, uses = candidates[0]
            item.update(status='CONFIGURATION_GAP' if set(expected)-values else 'CONFIGURATION_MATCH', path=path, line=line, symbol=name, configured=sorted(values), missing=sorted(set(expected)-values), membership_evidence=uses)
        else:
            item['reason'] = 'No unique literal restriction collection with direct membership evidence.'
        results.append(item)
    return results


def analyze(project, requirements):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(project), *args], timeout=20, stderr=subprocess.DEVNULL)
    result = {'status':'UNABLE_TO_VERIFY', 'scope':'Committed Git HEAD; static configuration only, not runtime behavior', 'checks':[]}
    try:
        sha = git('rev-parse', 'HEAD').decode().strip()
        paths = [p.decode('utf-8') for p in git('ls-tree','-r','--name-only','-z',sha).split(b'\0') if p.endswith(b'.py')]
        if len(paths) > 500:
            result['reason'] = 'Repository exceeds initial static comparison limit (500 Python files).'
            return result
        sources = {}
        for path in paths:
            if int(git('cat-file','-s',f'{sha}:{path}')) > 500000:
                result['reason'] = 'Python source exceeds comparison size limit.'
                return result
            sources[path] = git('show',f'{sha}:{path}').decode('utf-8-sig')
        result.update(commit=sha, checks=compare_sources(requirements,sources))
        if result['checks']:
            result['status'] = 'STATIC_COMPARISON_COMPLETED'
        else:
            result['reason'] = 'No supported explicit domain restriction requirement found.'
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        result['reason'] = 'Unable to read committed source snapshot.'
    return result
