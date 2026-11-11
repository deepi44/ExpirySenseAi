"""SQLAlchemy engine, session factory and schema initialization."""
from __future__ import annotations

import logging
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

logger = logging.getLogger(__name__)

connect_args = {}
if settings.database_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False, "timeout": 30}

engine = create_engine(
    settings.database_url,
    connect_args=connect_args,
    pool_pre_ping=True,
    future=True,
)

if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):  # pragma: no cover
        import os
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        if not os.environ.get("TESTING"):
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
            except Exception:
                pass
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def db_session() -> Session:
    """Context manager for background jobs / scripts."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def ensure_schema_compatibility(bind=None) -> None:
    """Apply small, backward-compatible schema upgrades for existing databases.

    ``Base.metadata.create_all`` creates missing tables but never adds columns to
    an existing table. This keeps older SQLite databases working without a reset.
    """
    bind = bind or engine
    if bind.dialect.name != "sqlite":
        return
    with bind.begin() as conn:
        tables = {row[0] for row in conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "products" in tables:
            columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(products)")}
            if "batch_number" not in columns:
                conn.exec_driver_sql(
                    "ALTER TABLE products ADD COLUMN batch_number VARCHAR(80) NOT NULL DEFAULT ''")
                logger.info("Migrated products table: added batch_number column")
        if "product_images" in tables:
            columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(product_images)")}
            added = False
            if "processed_name" not in columns:
                conn.exec_driver_sql(
                    "ALTER TABLE product_images ADD COLUMN processed_name VARCHAR(80) NOT NULL DEFAULT ''")
                added = True
            if "processed_mime" not in columns:
                conn.exec_driver_sql(
                    "ALTER TABLE product_images ADD COLUMN processed_mime VARCHAR(60) NOT NULL DEFAULT ''")
                added = True
            if "processed_size" not in columns:
                conn.exec_driver_sql(
                    "ALTER TABLE product_images ADD COLUMN processed_size INTEGER NOT NULL DEFAULT 0")
                added = True
            if added:
                logger.info("Migrated product_images table: added processed display columns")
        if "scans" in tables:
            columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(scans)")}
            if "category_needs_confirmation" not in columns:
                conn.exec_driver_sql(
                    "ALTER TABLE scans ADD COLUMN category_needs_confirmation BOOLEAN NOT NULL DEFAULT 0")
                logger.info("Migrated scans table: added category_needs_confirmation column")
        if "user_settings" in tables:
            columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(user_settings)")}
            if "timezone" not in columns:
                conn.exec_driver_sql(
                    "ALTER TABLE user_settings ADD COLUMN timezone VARCHAR(64) NOT NULL DEFAULT 'UTC'")
                logger.info("Migrated user_settings table: added timezone column")


def init_db() -> None:
    """Create tables safely (CREATE TABLE IF NOT EXISTS via metadata)."""
    from . import models  # noqa: F401  ensure models are registered

    Base.metadata.create_all(bind=engine)
    ensure_schema_compatibility()
    logger.info("Database schema initialized")
