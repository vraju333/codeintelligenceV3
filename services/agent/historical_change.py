"""Explicit, case-sensitive changed-line search; not runtime value tracking."""
import re

SYMBOL = r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*'


def parse_change(question):
    q = question.strip().rstrip('?').strip()
    suffix = re.search(r'\s+page\s+(\d+)$', q, re.I)
    page = int(suffix[1]) if suffix else 1
    if suffix:
        q = q[:suffix.start()]
    prefix = r'(?:show me|show|find|which|list)\s+(?:the\s+|all\s+)?commits?\s+(?:that\s+)?'
    patterns = [
        (r'(?:changed|increased|decreased)\s+('+SYMBOL+r')\s+from\s+(.+?)\s+to\s+(.+)', 'transition'),
        (r'(?:changed|replaced)\s+(.+?)\s+(?:to|with)\s+(.+?)\s+in\s+('+SYMBOL+r')', 'scoped'),
        (r'(added|removed)\s+(.+?)\s+(?:in|from|to)\s+('+SYMBOL+r')', 'single'),
    ]
    for pattern, mode in patterns:
        m = re.fullmatch(prefix+pattern, q, re.I)
        if not m:
            continue
        a,b,c = m.groups()
        if mode == 'transition': target,old,new = a,b,c
        elif mode == 'scoped': target,old,new = c,a,b
        else: target,old,new = c,b if a.lower()=='removed' else None,b if a.lower()=='added' else None
        def clean(v):
            return v.strip().removeprefix('`').removesuffix('`').strip() if v is not None else None
        old,new = clean(old),clean(new)
        if page >= 1 and (old or new) and old != new and all(v is None or 0<len(v)<=500 for v in (old,new)):
            return target,old,new,page
    return None


def contains(line, value):
    return bool(re.search(r'(?<!\w)'+re.escape(value)+r'(?!\w)', line))


def filter_matches(matches, old, new):
    # Pair only within the same diff hunk and owner; no cross-file pairing.
    buckets = {}
    for m in matches:
        if m['kind'] in ('TEST_REFERENCE','CONFIG_DEPENDENCY_CANDIDATE'):
            continue
        line = m['line']
        if line[:1] not in ('+','-') or line[1:].lstrip().startswith('#'):
            continue
        buckets.setdefault((m['path'],m['hunk']), []).append(m)
    result = []
    for group in buckets.values():
        minus = [m for m in group if m['line'].startswith('-') and old is not None and contains(m['line'][1:],old)]
        plus = [m for m in group if m['line'].startswith('+') and new is not None and contains(m['line'][1:],new)]
        # Reject unchanged occurrences on the opposite side of the same hunk.
        if old is not None and (not minus or any(m['line'].startswith('+') and contains(m['line'][1:],old) for m in group)):
            continue
        if new is not None and (not plus or any(m['line'].startswith('-') and contains(m['line'][1:],new) for m in group)):
            continue
        result.extend(minus+plus)
    return result
