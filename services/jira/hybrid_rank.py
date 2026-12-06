"""Rank project-scoped documents using lexical and semantic reciprocal ranks."""
import re
from rank_bm25 import BM25Okapi


def tokens(value):
    return re.findall(r'[a-z0-9]+', re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', value).lower())


def fuse(query, payload, hits, limit):
    if not payload or not tokens(query):
        return []
    corpus = [tokens(p[1]) for p in payload]
    scores = BM25Okapi(corpus).get_scores(tokens(query))
    q = set(tokens(query))
    lexical = sorted((i for i,c in enumerate(corpus) if q.intersection(c)), key=lambda i: (-scores[i], payload[i][0]))
    ranks = {}
    for ordering in ([payload[i][0] for i in lexical], [h.id for h in hits]):
        for rank, key in enumerate(dict.fromkeys(ordering), 1):
            ranks[key] = ranks.get(key, 0) + 1/(60+rank)
    metadata = {p[0]:p[2] for p in payload}
    return [dict(metadata[k], hybrid_score=ranks[k], matched_by='HYBRID_RRF', evidence_type='REQUIREMENT_CANDIDATE', implementation_verified=False) for k in sorted(ranks,key=lambda k:(-ranks[k],k)) if k in metadata][:limit]
