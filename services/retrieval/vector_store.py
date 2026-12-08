"""Project-scoped PostgreSQL pgvector storage."""
from dataclasses import dataclass
from typing import Protocol, Sequence
import json
import math
import ntpath
import re


@dataclass(frozen=True)
class VectorDocument:
    id: str
    content: str
    metadata: dict
    embedding: Sequence[float]


@dataclass(frozen=True)
class VectorHit:
    id: str
    content: str
    metadata: dict
    score: float  # squared Euclidean distance; smaller is better


class VectorStore(Protocol):
    def replace(self, documents: Sequence[VectorDocument], revision: str) -> None: ...
    def search(self, embedding: Sequence[float], k: int, revision: str) -> list[VectorHit]: ...


class StaleIndexError(RuntimeError):
    pass


def vector_literal(values, dimension):
    values = [float(x) for x in values]
    if len(values) != dimension or not all(math.isfinite(x) for x in values):
        raise ValueError('Invalid embedding dimension or non-finite value')
    return json.dumps(values, allow_nan=False)


def validate_scope(collection, project):
    if not collection.strip() or not project.strip():
        raise ValueError('Explicit collection and project scope required')


def canonical_project(project):
    # Windows paths are case insensitive; POSIX paths are not.
    if re.match(r'^[A-Za-z]:[\\/]', project) or project.startswith('\\\\'):
        return ntpath.normcase(ntpath.normpath(project)).replace('\\', '/')
    return project


class PgVectorStore:
    """Separate table from enterprise RAG; atomic scoped replacement."""
    def __init__(self, engine, collection: str, project: str, dimension: int = 384):
        validate_scope(collection, project)
        if dimension != 384:
            raise ValueError('This schema supports 384-dimensional embeddings only')
        self.engine, self.dimension = engine, dimension
        self.legacy_project = project
        self.scope = dict(collection=collection, project=canonical_project(project))

    def ensure_schema(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql('CREATE EXTENSION IF NOT EXISTS vector')
            conn.exec_driver_sql('''CREATE TABLE IF NOT EXISTS ci_vector_collections (
                collection TEXT NOT NULL, project TEXT NOT NULL, revision TEXT NOT NULL,
                PRIMARY KEY(collection, project))''')
            conn.exec_driver_sql('''CREATE TABLE IF NOT EXISTS ci_vector_documents (
                collection TEXT NOT NULL, project TEXT NOT NULL, document_id TEXT NOT NULL,
                content TEXT NOT NULL, metadata JSONB NOT NULL, embedding vector(384) NOT NULL,
                PRIMARY KEY(collection, project, document_id),
                FOREIGN KEY(collection, project) REFERENCES ci_vector_collections(collection, project))''')

            if self.legacy_project != self.scope['project']:
                from sqlalchemy import text
                params = dict(self.scope, legacy=self.legacy_project)
                conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                             {'key': self.scope['collection'] + ':' + self.scope['project']})
                old = conn.execute(text('SELECT revision FROM ci_vector_collections WHERE collection=:collection AND project=:legacy FOR UPDATE'), params).scalar_one_or_none()
                if old is not None:
                    existing = conn.execute(text('SELECT revision FROM ci_vector_collections WHERE collection=:collection AND project=:project FOR UPDATE'), params).scalar_one_or_none()
                    if existing is not None:
                        raise RuntimeError('Conflicting legacy and canonical vector collections; manual reconciliation required')
                    conn.execute(text('INSERT INTO ci_vector_collections VALUES (:collection,:project,:revision)'), dict(params, revision=old))
                    conn.execute(text('UPDATE ci_vector_documents SET project=:project WHERE collection=:collection AND project=:legacy'), params)
                    conn.execute(text('DELETE FROM ci_vector_collections WHERE collection=:collection AND project=:legacy'), params)

    def replace(self, documents, revision):
        from sqlalchemy import text
        if not revision:
            raise ValueError('Revision required')
        rows = [dict(self.scope, id=d.id, content=d.content, metadata=json.dumps(d.metadata, allow_nan=False),
                     embedding=vector_literal(d.embedding, self.dimension)) for d in documents]
        if len({r['id'] for r in rows}) != len(rows):
            raise ValueError('Duplicate document IDs')
        with self.engine.begin() as conn:
            conn.execute(text('''INSERT INTO ci_vector_collections VALUES (:collection,:project,:revision)
                ON CONFLICT(collection,project) DO UPDATE SET revision=EXCLUDED.revision'''), dict(self.scope, revision=revision))
            conn.execute(text('DELETE FROM ci_vector_documents WHERE collection=:collection AND project=:project'), self.scope)
            if rows:
                conn.execute(text('''INSERT INTO ci_vector_documents VALUES
                    (:collection,:project,:id,:content,CAST(:metadata AS jsonb),CAST(:embedding AS vector))'''), rows)

    def search(self, embedding, k, revision):
        from sqlalchemy import text
        if k < 1 or not revision:
            raise ValueError('Positive k and revision required')
        q = vector_literal(embedding, self.dimension)
        with self.engine.begin() as conn:
            actual = conn.execute(text('SELECT revision FROM ci_vector_collections WHERE collection=:collection AND project=:project FOR SHARE'), self.scope).scalar_one_or_none()
            if actual != revision:
                raise StaleIndexError('Collection revision missing or stale')
            rows = conn.execute(text('''SELECT document_id,content,metadata,
                (embedding <-> CAST(:q AS vector)) ^ 2 AS score FROM ci_vector_documents
                WHERE collection=:collection AND project=:project ORDER BY score,document_id LIMIT :k'''), dict(self.scope,q=q,k=k)).all()
            return [VectorHit(r.document_id,r.content,r.metadata,float(r.score)) for r in rows]
