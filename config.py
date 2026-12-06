import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    APP_NAME = os.getenv("APP_NAME", "CodeIntelligencePython")
    APP_VERSION = os.getenv("APP_VERSION", "1.0.0")
    # PostgreSQL is the only supported application database.
    DATABASE_MODE = os.getenv("DATABASE_MODE", "postgres").strip().lower()
    POSTGRES_DATABASE_URL = os.getenv(
        "POSTGRES_DATABASE_URL",
        os.getenv("DATABASE_URL")
    )

    # Backward compatibility for existing installations that only have DATABASE_URL.
    DATABASE_URL = os.getenv("DATABASE_URL")

    PYTHON_PROJECT_PATH = os.getenv("PYTHON_PROJECT_PATH")
    PYTHON_PROJECT_PATH = PYTHON_PROJECT_PATH  # legacy internal interface
    AUTO_PROJECT_INITIALIZATION = os.getenv("AUTO_PROJECT_INITIALIZATION", "false").lower() == "true"
    NEO4J_ENABLED = os.getenv("NEO4J_ENABLED", "false").lower() == "true"
    NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    NEO4J_USERNAME = os.getenv("NEO4J_USERNAME", "neo4j")
    NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "")
    NEO4J_DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")

    # Jira requirement understanding only. Java source code is never sent to the LLM.
    JIRA_LLM_ENABLED = os.getenv("JIRA_LLM_ENABLED", "true").lower() == "true"
    LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama").strip().lower()

    # Local/private provider (default).
    OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1:8b")

    # Optional hosted provider fallback.
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    # Live Jira connectivity. Authentication is intentionally minimal for now.
    JIRA_LIVE_ENABLED = os.getenv("JIRA_LIVE_ENABLED", "false").lower() == "true"
    JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "").strip().rstrip("/")
    JIRA_EMAIL = os.getenv("JIRA_EMAIL", "").strip()
    JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN", "").strip()
    JIRA_SYNC_JQL = os.getenv("JIRA_SYNC_JQL", "ORDER BY updated ASC").strip()

    # Enterprise Knowledge Sync. Raw source files stay inside CodeIntelligence;
    # only normalized evidence may later be supplied to an LLM by the agent.
    KNOWLEDGE_AUTO_SYNC_ENABLED = os.getenv("KNOWLEDGE_AUTO_SYNC_ENABLED", "false").lower() == "true"
    KNOWLEDGE_SYNC_INTERVAL_SECONDS = max(60, int(os.getenv("KNOWLEDGE_SYNC_INTERVAL_SECONDS", "900")))
    KNOWLEDGE_DOCUMENT_FOLDER = os.getenv("KNOWLEDGE_DOCUMENT_FOLDER", "").strip()
    KNOWLEDGE_MAPPING_FOLDER = os.getenv("KNOWLEDGE_MAPPING_FOLDER", "").strip()

    # Opt-in local Git revision synchronization. No network webhook is implied.
    FIELD_SYNC_ENABLED = os.getenv("FIELD_SYNC_ENABLED", "false").lower() == "true"
    FIELD_SYNC_INTERVAL_SECONDS = max(60, int(os.getenv("FIELD_SYNC_INTERVAL_SECONDS", "180")))
    FIELD_SYNC_MAX_FIELDS = max(1, min(200, int(os.getenv("FIELD_SYNC_MAX_FIELDS", "40"))))
    FIELD_SYNC_RAG_ENABLED = os.getenv("FIELD_SYNC_RAG_ENABLED", "false").lower() == "true"
    FIELD_SYNC_KNOWLEDGE_ENABLED = os.getenv("FIELD_SYNC_KNOWLEDGE_ENABLED", "false").lower() == "true"

    # Phase 8 Enterprise Hybrid RAG. pgvector uses the existing PostgreSQL instance.
    PHASE8_EMBEDDING_MODEL = os.getenv("PHASE8_EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")


settings = Settings()
