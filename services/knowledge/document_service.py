from functools import lru_cache
import json
from sqlalchemy import text
from services.knowledge.document_chunks import chunks, digest, structured_chunks
from services.retrieval.vector_store import vector_literal
from services.jira.hybrid_rank import fuse
from types import SimpleNamespace


@lru_cache(maxsize=1)
def embeddings():
    from langchain_huggingface import HuggingFaceEmbeddings
    return HuggingFaceEmbeddings(model_name='sentence-transformers/all-MiniLM-L6-v2')


class DocumentService:
    def __init__(self, engine):
        self.engine = engine

    def ensure_schema(self):
        with self.engine.begin() as c:
            c.exec_driver_sql('CREATE EXTENSION IF NOT EXISTS vector')
            c.exec_driver_sql('''CREATE TABLE IF NOT EXISTS ci_python_knowledge_chunks (
                project TEXT NOT NULL, document TEXT NOT NULL, version TEXT NOT NULL,
                ordinal INTEGER NOT NULL, fingerprint TEXT NOT NULL, content TEXT NOT NULL,
                start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL, embedding vector(384) NOT NULL,
                PRIMARY KEY(project,document,version,ordinal))''')
            c.exec_driver_sql('ALTER TABLE ci_python_knowledge_chunks ADD COLUMN IF NOT EXISTS chunk_schema integer NOT NULL DEFAULT 1')

    def ingest(self, project, document, version, content):
        if not all(x.strip() for x in (project,document,version,content)):
            raise ValueError('Project, document, version and text required')
        fingerprint = digest(content)
        scope = dict(project=project, document=document, version=version)
        with self.engine.begin() as c:
            # Serialize publication of the same immutable document version.
            c.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'), {'key':json.dumps([project,document,version])})
            old = c.execute(text('SELECT fingerprint,chunk_schema,count(*) AS n FROM ci_python_knowledge_chunks WHERE project=:project AND document=:document AND version=:version GROUP BY fingerprint,chunk_schema'),scope).all()
            if old:
                if len(old)!=1 or old[0].fingerprint != fingerprint:
                    raise ValueError('Version already exists with different content; supply a new version')
                if old[0].chunk_schema == 2:
                    return dict(scope,status='UNCHANGED',chunks=old[0].n)
                c.execute(text('DELETE FROM ci_python_knowledge_chunks WHERE project=:project AND document=:document AND version=:version'),scope)
            parts = list(structured_chunks(content))
            vectors = embeddings().embed_documents([p[2] for p in parts])
            if len(vectors)!=len(parts):
                raise RuntimeError('Embedding count mismatch')
            rows = [dict(scope,ordinal=i,fingerprint=fingerprint,content=p[2],start=p[0],end=p[1],embedding=vector_literal(v,384)) for i,(p,v) in enumerate(zip(parts,vectors))]
            c.execute(text('''INSERT INTO ci_python_knowledge_chunks (project,document,version,ordinal,fingerprint,content,start_offset,end_offset,embedding,chunk_schema) VALUES (:project,:document,:version,:ordinal,:fingerprint,:content,:start,:end,CAST(:embedding AS vector),2)'''),rows)
        return dict(scope,status='INDEXED',chunks=len(rows))

    def search(self, project, query, limit=10, version=None):
        if not query.strip() or not project.strip() or not 1<=limit<=50:
            raise ValueError('Invalid search scope, query or limit')
        q = vector_literal(embeddings().embed_query(query),384)
        with self.engine.begin() as c:
            rows = c.execute(text('''SELECT document,version,ordinal,content,start_offset,end_offset,
                embedding <-> CAST(:q AS vector) AS distance FROM ci_python_knowledge_chunks
                WHERE project=:project AND (CAST(:version AS text) IS NULL OR version=:version)'''),dict(project=project,version=version,q=q)).all()
        payload=[]
        for r in rows:
            key=json.dumps([r.document,r.version,r.ordinal])
            payload.append((key,r.content,dict(project=project,document=r.document,version=r.version,chunk=r.ordinal,content=r.content,start_offset=r.start_offset,end_offset=r.end_offset)))
        ranked=sorted(zip(rows,payload),key=lambda pair:(pair[0].distance,pair[1][0]))[:max(20,limit)]
        results=fuse(query,payload,[SimpleNamespace(id=p[0]) for _,p in ranked],limit)
        for result in results:
            result['evidence_type']='DOCUMENT_CANDIDATE'
        from services.knowledge.cross_source_relevance import terms, substantive
        query_terms=terms(query)
        existing={(r['document'],r['version'],r['chunk']) for r in results}
        supplemental=[p[2] for p in payload if query_terms and substantive(p[2]) and query_terms <= terms(p[1]) and (p[2]['document'],p[2]['version'],p[2]['chunk']) not in existing]
        for item in supplemental[:limit]:
            results.append(dict(item,matched_by='LEXICAL_CORROBORATION',evidence_type='DOCUMENT_CANDIDATE',implementation_verified=False))
        return results

    def referenced_sections(self, project, keys, limit=100):
        from services.knowledge.cross_source_relevance import ticket_keys, substantive
        if not keys: return []
        with self.engine.begin() as c:
            rows=c.execute(text("SELECT document,version,ordinal,content,start_offset,end_offset FROM ci_python_knowledge_chunks WHERE project=:project AND content ~ :pattern ORDER BY document,version,ordinal LIMIT :limit"),dict(project=project,pattern=r'\m(?:'+'|'.join(sorted(keys))+r')\M',limit=limit)).all()
        out=[]
        for r in rows:
            d=dict(project=project,document=r.document,version=r.version,chunk=r.ordinal,content=r.content,start_offset=r.start_offset,end_offset=r.end_offset,matched_by='EXPLICIT_TICKET_SECTION',evidence_type='DOCUMENT_CANDIDATE',implementation_verified=False)
            if substantive(d) and ticket_keys(d)&keys: out.append(d)
        return out

    def scoped_rows(self, project, source, target):
        """Structured row retrieval, without embedding or cross-source ranking."""
        from services.agent.python_ask_dsl import row_match, mentions
        from services.knowledge.cross_source_relevance import row_data, ticket_keys
        if source not in ('MAPPING','QA'): raise ValueError('Unsupported source')
        def payload(r):
            return dict(project=project,document=r.document,version=r.version,chunk=r.ordinal,content=r.content,start_offset=r.start_offset,end_offset=r.end_offset)
        keys=set()
        with self.engine.begin() as c:
            if source=='QA':
                # Resolve explicit requirement references internally, not as output evidence.
                anchors=c.execute(text("SELECT document,version,ordinal,content,start_offset,end_offset FROM ci_python_knowledge_chunks WHERE project=:project AND content NOT LIKE 'Worksheet:%'"),dict(project=project))
                for r in anchors:
                    if mentions(r.content,target): keys.update(ticket_keys(payload(r)))
                # Mapping constraints can anchor requirements whose prose omits the attribute.
                anchors=c.execute(text("SELECT document,version,ordinal,content,start_offset,end_offset FROM ci_python_knowledge_chunks WHERE project=:project AND content LIKE 'Worksheet:%' AND content LIKE '%\"Mapping ID\"%'"),dict(project=project))
                for r in anchors:
                    d=payload(r)
                    if row_match(row_data(d),target,'MAPPING'): keys.update(ticket_keys(d))
            marker='Mapping ID' if source=='MAPPING' else 'Test ID'
            rows=c.execute(text("SELECT document,version,ordinal,content,start_offset,end_offset FROM ci_python_knowledge_chunks WHERE project=:project AND content LIKE 'Worksheet:%' AND content LIKE :marker ORDER BY document,version,ordinal"),dict(project=project,marker='%"'+marker+'"%'))
            out=[]
            for r in rows:
                d=payload(r); relationship=row_match(row_data(d),target,source,bool(keys & ticket_keys(d)))
                if relationship: out.append(dict(d,evidence_category=source,matched_by=relationship,implementation_verified=False,execution_verified=False))
        return out
