"""Database plumbing.

The service targets PostgreSQL 16 in the customer environment and runs on
SQLite for the local test suite. Only portable SQLAlchemy constructs are used,
so the same models and queries run on both engines.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DEFAULT_DATABASE_URL = "sqlite+pysqlite:///:memory:"


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    return os.environ.get("ACADEMY_DATABASE_URL", DEFAULT_DATABASE_URL)


def build_engine(url: str | None = None, *, echo: bool = False):
    url = url or database_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_engine(url, echo=echo, future=True, connect_args=connect_args)


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def create_all(target_engine=None) -> None:
    from app import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(target_engine or engine)
