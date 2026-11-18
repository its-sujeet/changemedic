"""Database wiring.

SQLite by default (capsules live on the filesystem next to it). Postgres is
supported by setting ``CM_DATABASE_URL``; the schema is dialect-neutral.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings

settings = get_settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)

_connect_args = {"check_same_thread": False} if settings.db_url.startswith("sqlite") else {}
engine = create_engine(settings.db_url, connect_args=_connect_args, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


# Columns added after a table already existed. `create_all` creates missing
# tables but never alters one, so a database written by an older build has to be
# brought forward explicitly. Additive only: nothing here drops or rewrites.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "deployments": {"project_id": "VARCHAR(64) DEFAULT ''"},
    "incidents": {"project_id": "VARCHAR(64) DEFAULT ''"},
    "projects": {"checks_json": "TEXT DEFAULT ''"},
}


def _migrate() -> None:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if table not in tables:
                continue
            present = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in present:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    from . import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(engine)
    _migrate()
    from .auth import seed_admin  # local: auth depends on the tables just created

    with SessionLocal() as session:
        seed_admin(session)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
