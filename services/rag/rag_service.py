import ast
import hashlib
import json
import logging
import time
import re
from pathlib import Path
from threading import RLock, Thread
from functools import lru_cache

from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import Language, RecursiveCharacterTextSplitter
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
from config import settings
from services.retrieval.vector_store import PgVectorStore, VectorDocument, VectorHit, StaleIndexError, vector_literal


@lru_cache(maxsize=1)
def _engine():
    return create_engine(settings.POSTGRES_DATABASE_URL, poolclass=NullPool)


_lock = RLock()
_jobs = {}
_project_locks = {}
_model_lock = RLock()
log = logging.getLogger("uvicorn.error")

class SourceIndexNotReady(RuntimeError):
    pass


class RagService:
    def __init__(self):
        self.embeddings = HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")
        self.splitter = RecursiveCharacterTextSplitter.from_language(
            language=Language.PYTHON, chunk_size=1200, chunk_overlap=150)

    def _store(self, root):
        import os
        return PgVectorStore(_engine(), "source_code", os.path.normcase(str(root)).replace("\\", "/"))

    def _revision(self, fingerprint):
        return hashlib.sha256(("python-ast-v1:all-MiniLM-L6-v2:1200:150:" + fingerprint).encode()).hexdigest()

    def index_project(self, force=False, project_path=None):
        root = self._project_root(project_path)
        with _lock:
            lock = _project_locks.setdefault(self._store(root).scope['project'], RLock())
        with lock:
            return self._index(root, force)[0]

    def start_index(self, project_path=None):
        root = self._project_root(project_path)
        key = self._store(root).scope['project']
        with _lock:
            if _jobs.get(key, {}).get('status') == 'RUNNING':
                return dict(_jobs[key])
            _jobs[key] = dict(status='RUNNING', stage='queued', started=time.time())
            Thread(target=self._worker, args=(root,key), daemon=True).start()
            return dict(_jobs[key])

    def _worker(self, root, key):
        try:
            result = self.index_project(project_path=str(root))
            result = dict(result, status='READY', index_status=result['status'])
        except Exception as exc:
            log.exception('Source indexing failed: %s', root)
            result = dict(status='FAILED', error=str(exc))
        with _lock:
            _jobs[key].update(result)

    def index_status(self, project_path=None):
        root = self._project_root(project_path)
        with _lock:
            result = dict(_jobs.get(self._store(root).scope['project'], {'status':'NOT_STARTED'}))
        if 'started' in result:
            result['elapsed_seconds'] = round(time.time()-result['started'],1)
        return result

    def _progress(self, root, **values):
        key = self._store(root).scope['project']
        with _lock:
            if key in _jobs:
                _jobs[key].update(values)
        log.info('Source index %s: %s', root.name, values)

    IGNORED_DIRS = {".git", ".venv", "venv", "env", "__pycache__", "site-packages", "build", "dist"}

    def _file_documents(self, root, path, project_key):
        source = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError:
            tree = None
        metadata = dict(file_name=path.name, file_path=str(path.resolve()), relative_path=str(path.relative_to(root)), package_name=self._module_name(root,path), language="python", project_key=project_key, project_path=str(root))
        chunks = self._ast_chunks(source, tree) or [(None,None,source)]
        return [Document(page_content=body, metadata=dict(metadata,class_name=owner or path.stem,method_name=method,chunk_type="function" if method else "class" if owner else "module")) for owner,method,body in chunks if body.strip()]

    def _index(self, root, force=False):
        python_files = self._python_files(root)
        project_key = self._project_key(root)
        self._progress(root, stage='fingerprinting', total_files=len(python_files))
        fingerprint = self._project_fingerprint(root, python_files)
        revision = self._revision(fingerprint)
        store = self._store(root)
        store.ensure_schema()
        with store.engine.begin() as conn:
            actual = conn.execute(text("SELECT revision FROM ci_vector_collections WHERE collection=:collection AND project=:project"), store.scope).scalar_one_or_none()
            manifest = conn.execute(text("SELECT metadata->'source_manifest' FROM ci_vector_documents WHERE collection=:collection AND project=:project AND document_id='source:0'"), store.scope).scalar_one_or_none()
        if actual == revision and manifest is not None and not force:
            return dict(manifest,status='reused'), revision
        # Stage in a connection-local temporary table; publish only after success.
        insert = text("INSERT INTO ci_source_stage VALUES (:id,:content,CAST(:metadata AS jsonb),CAST(:embedding AS vector))")
        count = docs_count = reused = 0
        with store.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {'key':'source_code:'+store.scope['project']})
            conn.exec_driver_sql("CREATE TEMP TABLE ci_source_stage (document_id text PRIMARY KEY, content text, metadata jsonb, embedding vector(384)) ON COMMIT DROP")
            if actual and not force:
                conn.exec_driver_sql("CREATE TEMP TABLE ci_source_cache ON COMMIT DROP AS SELECT md5(content) AS digest, content, embedding FROM ci_vector_documents WHERE false")
                conn.execute(text("INSERT INTO ci_source_cache SELECT md5(content),content,embedding FROM ci_vector_documents WHERE collection=:collection AND project=:project"),store.scope)
                conn.exec_driver_sql("CREATE INDEX ON ci_source_cache(digest)")
            for n, file in enumerate(python_files,1):
                documents = self._file_documents(root,file,project_key)
                docs_count += len(documents)
                chunks = self.splitter.split_documents(documents)
                for start in range(0,len(chunks),128):
                    batch = chunks[start:start+128]
                    # Reuse exact content embeddings from the previous published index.
                    cached = {} if force or not actual else {r.content:r.embedding for r in conn.execute(text("SELECT DISTINCT ON (content) content, embedding::text AS embedding FROM ci_source_cache WHERE digest = ANY(:digests) AND content = ANY(:contents)"),dict(digests=[hashlib.md5(c.page_content.encode()).hexdigest() for c in batch],contents=[c.page_content for c in batch]))}
                    missing = list(dict.fromkeys(c.page_content for c in batch if c.page_content not in cached))
                    if missing:
                        with _model_lock:
                            vectors = self.embeddings.embed_documents(missing)
                        if len(vectors)!=len(missing): raise RuntimeError('Embedding count mismatch')
                        cached.update({c:vector_literal(v,store.dimension) for c,v in zip(missing,vectors)})
                    reused += len(batch)-len(missing)
                    rows=[]
                    for c in batch:
                        rows.append(dict(id=f'source:{count}',content=c.page_content,metadata=json.dumps(c.metadata),embedding=cached[c.page_content]))
                        count+=1
                    conn.execute(insert,rows)
                if n==1 or n%25==0 or n==len(python_files):
                    self._progress(root,stage='embedding',files_processed=n,total_files=len(python_files),chunks=count,reused_embeddings=reused)
            if not count: raise RuntimeError('No source chunks found')
            if self._project_fingerprint(root,self._python_files(root)) != fingerprint:
                raise RuntimeError('Source changed during indexing; retry')
            manifest=dict(project_key=project_key,project_name=root.name,project_path=str(root),fingerprint=fingerprint,python_files=len(python_files),documents=docs_count,chunks=count,index_path='pgvector:source_code:'+project_key,vector_provider='pgvector')
            conn.execute(text("UPDATE ci_source_stage SET metadata=metadata || CAST(:manifest AS jsonb) WHERE document_id='source:0'"),{'manifest':json.dumps({'source_manifest':manifest})})
            self._progress(root,stage='publishing',chunks=count)
            conn.execute(text("INSERT INTO ci_vector_collections VALUES (:collection,:project,:revision) ON CONFLICT(collection,project) DO UPDATE SET revision=EXCLUDED.revision"),dict(store.scope,revision=revision))
            conn.execute(text("DELETE FROM ci_vector_documents WHERE collection=:collection AND project=:project"),store.scope)
            conn.execute(text("INSERT INTO ci_vector_documents SELECT :collection,:project,document_id,content,metadata,embedding FROM ci_source_stage"),store.scope)
        return dict(manifest,status='updated' if actual else 'created'),revision

    @staticmethod
    def _ranking_terms(query):
        intents = {
            "validation": r"validat|verify|check|require|reject|assert|matcher|constraint",
            "persistence": r"persist|repository|save|insert|database|entity|mapper",
            "transformation": r"transform|normaliz|convert|trim|uppercase|lowercase|map",
            "update": r"update|modify|change|replace|set",
        }
        aliases = {"validate": "validation", "validating": "validation", "persist": "persistence",
                   "transform": "transformation", "normalize": "transformation", "updating": "update"}
        words = re.findall(r"[A-Za-z_][A-Za-z_0-9]*", query)
        active = {aliases.get(w.lower(), w.lower()) for w in words} & intents.keys()
        terms = [w.lower() for w in words if len(w) >= 3 and
                 aliases.get(w.lower(), w.lower()) not in active and
                 w.lower() not in {"the", "for", "find", "show", "code", "method", "where", "how", "does", "and", "with"}]
        return list(dict.fromkeys(terms))[:12], [intents[i] for i in sorted(active)]

    @staticmethod
    def _rank_key(hit, terms, patterns):
        name = str(hit.metadata.get("method_name") or "").lower()
        body = hit.content.lower()
        label = name + " " + str(hit.metadata.get("class_name") or "").lower()
        matches = sum(t in body or t in label for t in terms)
        exact = int(name in terms)
        accessor = bool(re.fullmatch(r"(?:public|protected|private)\s+[\w<>\[\],.?]+\s+(?:get|set|is)\w+\s*\([^)]*\)\s*\{\s*(?:return\s+[\w.]+|(?:this\.)?\w+\s*=\s*\w+)\s*;\s*\}", hit.content.strip(), re.I))
        intent = sum(bool(re.search(pattern, name + " " + body)) for pattern in patterns)
        if patterns and terms:
            return (-exact, -int(matches > 0 and intent > 0 and not accessor), -matches, hit.score, hit.id)
        return (-exact, hit.score, hit.id)

    def _hybrid_search(self, store, query, top_k, revision):
        terms, patterns = self._ranking_terms(query)
        with _model_lock:
            q = vector_literal(self.embeddings.embed_query(query), store.dimension)
        limit = max(50, top_k * 5)
        params = dict(store.scope, q=q, k=limit)
        # Both candidate channels share a locked collection revision.
        base = """SELECT document_id, content, metadata,
                    (embedding <-> CAST(:q AS vector)) ^ 2 AS score
                    FROM ci_vector_documents WHERE collection=:collection AND project=:project"""
        with store.engine.begin() as conn:
            actual = conn.execute(text("SELECT revision FROM ci_vector_collections WHERE collection=:collection AND project=:project FOR SHARE"), store.scope).scalar_one_or_none()
            if actual != revision:
                raise StaleIndexError("Collection revision missing or stale")
            rows = list(conn.execute(text(base + " ORDER BY score,document_id LIMIT :k"), params))
            if terms:
                haystack = "lower(content || ' ' || coalesce(metadata->>'method_name','') || ' ' || coalesce(metadata->>'class_name',''))"
                predicates = []
                for i, term in enumerate(terms):
                    params[f"t{i}"] = term
                    predicates.append(f"strpos({haystack}, :t{i}) > 0")
                coverage = " + ".join(f"CASE WHEN {pred} THEN 1 ELSE 0 END" for pred in predicates)
                priority = "0"
                if patterns:
                    params["intent"] = "|".join(patterns)
                    priority = f"CASE WHEN {haystack} ~ :intent THEN 1 ELSE 0 END"
                sql = base + " AND (" + " OR ".join(predicates) + ") ORDER BY " + priority + " DESC, (" + coverage + ") DESC, score,document_id LIMIT :k"
                # PostgreSQL disallows a bare integer constant as an ORDER BY expression.
                if not patterns:
                    sql = base + " AND (" + " OR ".join(predicates) + ") ORDER BY (" + coverage + ") DESC, score,document_id LIMIT :k"
                rows.extend(conn.execute(text(sql), params))
        hits = {r.document_id: VectorHit(r.document_id, r.content, r.metadata, float(r.score)) for r in rows}
        return sorted(hits.values(), key=lambda h: self._rank_key(h, terms, patterns))[:top_k]

    def search(self, query, top_k=5, project_path=None):
        if top_k < 1:
            raise ValueError("top_k must be positive")
        root = self._project_root(project_path)
        store = self._store(root)
        store.ensure_schema()
        with store.engine.begin() as conn:
            revision = conn.execute(text("SELECT revision FROM ci_vector_collections WHERE collection=:collection AND project=:project"),store.scope).scalar_one_or_none()
        if not revision:
            raise SourceIndexNotReady('Source index not ready; use Sync Project or POST /api/rag/index/start')
        matches = self._hybrid_search(store,query,top_k,revision)
        return [dict(file_name=h.metadata.get("file_name"), class_name=h.metadata.get("class_name"),
                     method_name=h.metadata.get("method_name"), chunk_type=h.metadata.get("chunk_type"),
                     file_path=h.metadata.get("file_path"), project_key=h.metadata.get("project_key"),
                     similarity_score=h.score, distance=h.score, score_type="squared_l2_distance", content=h.content, vector_provider="pgvector") for h in matches]


    def _project_root(self, project_path=None) -> Path:
        project_path = project_path or settings.PYTHON_PROJECT_PATH
        if not project_path:
            raise RuntimeError("PYTHON_PROJECT_PATH is not configured")

        root = Path(project_path).expanduser()
        if not root.exists():
            raise RuntimeError(
                f"Project path does not exist: {project_path}"
            )
        if not root.is_dir():
            raise RuntimeError(
                f"PYTHON_PROJECT_PATH must point to a directory: {project_path}"
            )
        return root.resolve()

    def _project_key(self, root: Path) -> str:
        # Folder name keeps it readable; path hash avoids collisions between
        # projects with the same directory name in different locations.
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "python-project"
        path_hash = hashlib.sha1(
            str(root.resolve()).encode("utf-8")
        ).hexdigest()[:10]
        return f"{safe_name}-{path_hash}"

    def _project_fingerprint(self, root: Path, python_files: list[Path]) -> str:
        digest = hashlib.sha256()
        for python_file in python_files:
            relative = str(python_file.relative_to(root)).replace("\\", "/")
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            try:
                digest.update(python_file.read_bytes())
            except OSError:
                # The scanner would also fail to meaningfully analyze a file that
                # cannot be read; including a marker ensures the fingerprint is
                # deterministic instead of silently matching stale content.
                digest.update(b"<unreadable>")
            digest.update(b"\0")
        return digest.hexdigest()

    def _python_files(self, root: Path) -> list[Path]:
        return sorted(p for p in root.rglob("*.py") if not any(part in self.IGNORED_DIRS for part in p.relative_to(root).parts))

    @staticmethod
    def _module_name(root: Path, path: Path) -> str:
        rel = path.relative_to(root).with_suffix("")
        parts = list(rel.parts)
        if parts and parts[-1] == "__init__": parts = parts[:-1]
        return ".".join(parts)

    @staticmethod
    def _ast_chunks(source: str, tree: ast.Module | None):
        if tree is None:
            return []
        result = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                class_text = ast.get_source_segment(source, node) or ""
                if class_text:
                    result.append((node.name, None, class_text))
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        text = ast.get_source_segment(source, child) or ""
                        if text:
                            result.append((node.name, child.name, text))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                text = ast.get_source_segment(source, node) or ""
                if text:
                    result.append((None, node.name, text))
        return result
