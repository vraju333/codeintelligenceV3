from __future__ import annotations

import hashlib
from pathlib import Path

from langchain_core.documents import Document
from services.retrieval.vector_store import PgVectorStore, VectorDocument, StaleIndexError
from database import engine
from services.jira.hybrid_rank import fuse
import json
from langchain_huggingface import HuggingFaceEmbeddings
from sqlalchemy.orm import Session

from db_models import JiraKnowledge
from config import settings
from services.python.scanner.python_scanner_service import PythonScannerService


class JiraKnowledgeService:
    """Project-isolated local JIRA knowledge base.

    DB rows are filtered by the active project and every project gets its own
    pgvector collection.  This prevents a Java/Python or project A/project B
    JIRA from being returned for the wrong project when a relational DB is
    shared by multiple CodeIntelligence engines.
    """

    def __init__(self):
        self.embeddings = HuggingFaceEmbeddings(
            model_name="sentence-transformers/all-MiniLM-L6-v2"
        )

    @staticmethod
    def _active_project_path() -> str:
        value = str(settings.PYTHON_PROJECT_PATH or "").strip()
        if not value:
            raise ValueError("No active Python project is selected")
        try:
            return str(Path(value).expanduser().resolve())
        except Exception:
            return value

    def save_and_index(
        self,
        db: Session,
        jira_id: str,
        requirement: str,
        title: str | None = None,
        project_path: str | None = None,
    ) -> dict:
        jira_id = (jira_id or "").strip().upper()
        requirement = (requirement or "").strip()
        title = (title or "").strip() or None

        if not jira_id:
            raise ValueError("JIRA ID is required")
        if len(requirement) < 3:
            raise ValueError("Requirement is required")

        project_path = project_path or self._active_project_path()

        # Project + JIRA ID is the logical identity. Never update a JIRA row
        # that belongs to another project just because its key matches.
        row = (
            db.query(JiraKnowledge)
            .filter(
                JiraKnowledge.jira_id == jira_id,
                JiraKnowledge.project_path == project_path,
            )
            .first()
        )
        if row:
            row.title = title
            row.requirement = requirement
            action = "updated"
        else:
            row = JiraKnowledge(
                jira_id=jira_id,
                title=title,
                requirement=requirement,
                project_path=project_path,
            )
            db.add(row)
            action = "created"

        db.commit()
        db.refresh(row)
        index_info = self.rebuild_index(db, project_path=project_path)

        return {
            "status": "SAVED_AND_INDEXED",
            "action": action,
            "jira": self._to_dict(row),
            "index": index_info,
        }

    def list_all(self, db: Session) -> list[dict]:
        project_path = self._active_project_path()
        rows = (
            db.query(JiraKnowledge)
            .filter(JiraKnowledge.project_path == project_path)
            .order_by(JiraKnowledge.updated_at.desc())
            .all()
        )
        return [self._to_dict(row) for row in rows]

    def _snapshot(self, db, project_path):
        rows = db.query(JiraKnowledge).filter(JiraKnowledge.project_path == project_path).order_by(JiraKnowledge.id).all()
        payload = [(str(r.id), f"JIRA: {r.jira_id}\nTitle: {r.title or ''}\nRequirement: {r.requirement}", self._to_dict(r)) for r in rows]
        revision = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        store = PgVectorStore(engine, "jira_knowledge", project_path)
        store.ensure_schema()
        return store, payload, revision

    def _publish(self, store, payload, revision):
        vectors = self.embeddings.embed_documents([p[1] for p in payload]) if payload else []
        if len(vectors) != len(payload):
            raise ValueError("JIRA embedding count mismatch")
        store.replace([VectorDocument(i, body, meta, v) for (i,body,meta),v in zip(payload,vectors)], revision)

    def rebuild_index(self, db, project_path=None):
        project_path = project_path or self._active_project_path()
        store, payload, revision = self._snapshot(db, project_path)
        self._publish(store,payload,revision)
        return dict(documents=len(payload),status="INDEXED" if payload else "EMPTY",project_path=project_path,index_path="pgvector:jira_knowledge")

    def search(self, db, query, top_k=5, project_path=None):
        if not query.strip() or top_k < 1:
            return []
        store,payload,revision = self._snapshot(db,project_path or self._active_project_path())
        if not payload:
            return []
        embedding = self.embeddings.embed_query(query)
        try:
            hits = store.search(embedding,min(len(payload), max(20, top_k*3)),revision)
        except StaleIndexError:
            self._publish(store,payload,revision)
            hits = store.search(embedding,min(len(payload), max(20, top_k*3)),revision)
        results = fuse(query,payload,hits,top_k)
        distances = {h.id:h.score for h in hits}
        for result in results:
            result["distance"] = distances.get(str(result["id"]))
            result["score_type"] = "squared_l2_distance"
        return results

    @staticmethod
    def _to_dict(row: JiraKnowledge) -> dict:
        return {
            "id": row.id,
            "jira_id": row.jira_id,
            "title": row.title,
            "requirement": row.requirement,
            "project_path": row.project_path,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


jira_knowledge_service = JiraKnowledgeService()
