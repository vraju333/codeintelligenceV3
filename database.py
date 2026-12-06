from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from config import settings

Base = declarative_base()


def _resolve_primary_url() -> str:
    if settings.DATABASE_MODE != "postgres":
        raise RuntimeError("Only DATABASE_MODE=postgres is supported.")
    url = settings.POSTGRES_DATABASE_URL
    if not url or make_url(url).get_backend_name() != "postgresql":
        raise RuntimeError("Configure a PostgreSQL POSTGRES_DATABASE_URL or DATABASE_URL.")
    return url


PRIMARY_DATABASE_URL = _resolve_primary_url()
engine = create_engine(PRIMARY_DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine,
                            class_=Session, expire_on_commit=False)


def initialize_storage() -> None:
    Base.metadata.create_all(bind=engine)


def storage_status() -> dict[str, Any]:
    return {"mode": "postgres", "primary": engine.url.drivername,
            "postgres_configured": True}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
