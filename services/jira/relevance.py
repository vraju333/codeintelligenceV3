"""Conservative candidate gate; explicit compound terms can override relative distance."""
import re
from collections import Counter


def tokens(value):
    value = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', value or '')
    return re.findall(r'[a-z0-9]+', value.lower())


def phrases(value):
    words = tokens(value)
    return set(zip(words, words[1:]))


def select_candidates(rows, *, query='', max_distance=1.15, relative_margin=0.25):
    distances = [r['distance'] for r in rows if r.get('distance') is not None]
    if not distances:
        return []
    # A repeated exact compound term in the corpus is stronger evidence than
    # proximity alone. Require a contrasting compound with the same head noun.
    row_phrases = [phrases(r.get('title')) | phrases(r.get('requirement')) for r in rows]
    counts = Counter(p for ps in row_phrases for p in ps)
    query_phrases = phrases(query)
    scoped = {p for p in query_phrases if counts[p] >= 2 and any(
        other[1] == p[1] and other[0] != p[0] and other not in query_phrases
        for other in counts)}
    if len(scoped) == 1:
        term = next(iter(scoped))
        matches = [r for r, ps in zip(rows, row_phrases) if term in ps and
                   r.get('distance') is not None and r['distance'] <= max_distance]
        if matches:
            return matches
    cutoff = min(max_distance, min(distances) + relative_margin)
    return [r for r in rows if r.get('distance') is not None and r['distance'] <= cutoff]
