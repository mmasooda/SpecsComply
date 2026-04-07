"""PostgreSQL database backend using psycopg3.

Drop-in replacement for the SQLite Database class. All existing code that uses
Database.execute/query/query_one/insert_record/transaction works unchanged.
The key trick: ? placeholders are auto-translated to %s for PostgreSQL.
"""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from typing import Any, Iterable

import psycopg
from psycopg.rows import dict_row

logger = logging.getLogger(__name__)

# Default connection string
DEFAULT_DSN = os.getenv(
    'SIMPLEX_PG_DSN',
    'host=localhost port=5434 dbname=simplex_compliance user=simplexrag password=simplexrag_secret',
)


def _translate_placeholders(sql: str) -> str:
    """Convert SQLite ? placeholders to PostgreSQL %s placeholders.

    Safe because ? is not valid PostgreSQL syntax outside of string literals,
    and our SQL never contains ? inside quoted strings.
    """
    return sql.replace('?', '%s')


class PgDatabase:
    """PostgreSQL backend compatible with the SQLite Database interface."""

    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or DEFAULT_DSN
        self.conn = psycopg.connect(self.dsn, row_factory=dict_row, autocommit=False)
        self.conn.execute('SET search_path TO public')
        self._tx_depth = 0
        logger.info('Connected to PostgreSQL: %s', self.dsn.split('dbname=')[-1].split()[0] if 'dbname=' in self.dsn else self.dsn[:40])

    def close(self) -> None:
        self.conn.close()

    def init_schema(self, schema_path: str | None = None) -> None:
        """Apply schema SQL file. For PostgreSQL the schema should already be applied
        via the init.sql Docker entrypoint. This is a no-op if tables exist."""
        if schema_path:
            from pathlib import Path
            sql = Path(schema_path).read_text(encoding='utf-8')
            self.conn.execute(sql)
            self.conn.commit()

    def _recover_if_needed(self) -> None:
        """Auto-rollback if connection is in failed transaction state."""
        if self.conn.info.transaction_status == self.conn.info.transaction_status.INERROR:
            logger.warning('Auto-recovering from failed transaction state')
            self.conn.rollback()

    def execute(self, sql: str, params: Iterable[Any] | None = None) -> None:
        self._recover_if_needed()
        self.conn.execute(_translate_placeholders(sql), tuple(params or []))
        self._commit_if_needed()

    def executemany(self, sql: str, seq: Iterable[Iterable[Any]]) -> None:
        self._recover_if_needed()
        translated = _translate_placeholders(sql)
        with self.conn.cursor() as cur:
            cur.executemany(translated, list(seq))
        self._commit_if_needed()

    def query(self, sql: str, params: Iterable[Any] | None = None) -> list[dict]:
        self._recover_if_needed()
        cur = self.conn.execute(_translate_placeholders(sql), tuple(params or []))
        return cur.fetchall()

    def query_one(self, sql: str, params: Iterable[Any] | None = None) -> dict | None:
        self._recover_if_needed()
        cur = self.conn.execute(_translate_placeholders(sql), tuple(params or []))
        return cur.fetchone()

    def insert_record(self, table: str, record: Any) -> None:
        if is_dataclass(record):
            data = asdict(record)
        elif isinstance(record, dict):
            data = record
        else:
            data = record.dict()
        cols = ', '.join(data.keys())
        placeholders = ', '.join('%s' for _ in data)
        sql = f'INSERT INTO {table} ({cols}) VALUES ({placeholders})'
        self.conn.execute(sql, tuple(data.values()))
        self._commit_if_needed()

    def upsert_project(self, project_id: str, name: str, scope_mode: str | None = None, metadata_json: str = '{}') -> None:
        """Upsert into projects table. Adapts to the compliance schema which uses
        project_id UUID column and different structure than SQLite schema."""
        # Check if project exists
        row = self.query_one('SELECT project_id FROM projects WHERE project_id = %s', (project_id,))
        if row:
            self.execute(
                'UPDATE projects SET name = %s, scope_of_work = COALESCE(%s, scope_of_work), metadata = COALESCE(%s::jsonb, metadata) WHERE project_id = %s',
                (name, scope_mode, metadata_json, project_id),
            )
        else:
            self.execute(
                'INSERT INTO projects (project_id, organisation_id, name, scope_of_work, metadata) VALUES (%s, %s, %s, %s, %s::jsonb)',
                (project_id, '00000000-0000-0000-0000-000000000001', name, scope_mode or 'SCOPE_1', metadata_json),
            )

    @contextmanager
    def transaction(self):
        try:
            if self._tx_depth == 0:
                # psycopg3 auto-starts transaction on first command when autocommit=False
                pass
            self._tx_depth += 1
            yield
            self._tx_depth -= 1
            if self._tx_depth == 0:
                self.conn.commit()
        except Exception:
            if self._tx_depth > 0:
                self._tx_depth = 0
            self.conn.rollback()
            raise

    def _commit_if_needed(self) -> None:
        if self._tx_depth == 0:
            self.conn.commit()
