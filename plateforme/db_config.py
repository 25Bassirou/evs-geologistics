"""Configuration de connexion PostgreSQL / PostGIS (local ou Railway DATABASE_URL)."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

import psycopg2
from psycopg2.extras import RealDictCursor


@contextmanager
def get_conn(dict_cursor: bool = False) -> Iterator[psycopg2.extensions.connection]:
    """Ouvre une connexion PostgreSQL via DATABASE_URL ou variables PG*."""
    cursor_factory = RealDictCursor if dict_cursor else None
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        if database_url.startswith("postgres://"):
            database_url = "postgresql://" + database_url[len("postgres://") :]
        conn = psycopg2.connect(database_url, cursor_factory=cursor_factory)
    else:
        conn = psycopg2.connect(
            host=os.environ.get("PGHOST", "localhost"),
            port=int(os.environ.get("PGPORT", "5432")),
            dbname=os.environ.get("PGDATABASE", "vente"),
            user=os.environ.get("PGUSER", "postgres"),
            password=os.environ.get("PGPASSWORD", "123"),
            cursor_factory=cursor_factory,
        )
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
