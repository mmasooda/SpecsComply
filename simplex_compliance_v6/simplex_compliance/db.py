from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._recover_stale_wal()
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys = ON')
        self.conn.execute('PRAGMA journal_mode = WAL')
        self.conn.execute('PRAGMA synchronous = NORMAL')
        self._tx_depth = 0

    def _recover_stale_wal(self) -> None:
        """Checkpoint any orphaned WAL from a prior crash before main open."""
        db_path = Path(self.path)
        wal = db_path.parent / (db_path.name + '-wal')
        shm = db_path.parent / (db_path.name + '-shm')
        if not db_path.exists():
            return
        if not (wal.exists() or shm.exists()):
            return
        logger.info('Stale WAL/SHM detected for %s — attempting checkpoint recovery', self.path)
        try:
            temp = sqlite3.connect(self.path)
            temp.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            temp.close()
            logger.info('WAL checkpoint recovery succeeded')
        except Exception as exc:
            logger.warning('WAL checkpoint failed (%s) — removing stale sidecar files', exc)
            for f in (wal, shm):
                try:
                    if f.exists():
                        f.unlink()
                        logger.info('Removed stale %s', f.name)
                except OSError as rm_exc:
                    logger.error('Could not remove %s: %s', f.name, rm_exc)

    def close(self) -> None:
        self.conn.close()

    def init_schema(self, schema_path: str | Path | None = None) -> None:
        if schema_path is None:
            schema_path = Path(__file__).with_name('schema.sql')
        sql = Path(schema_path).read_text(encoding='utf-8')
        self.conn.executescript(sql)
        self.conn.commit()

    def execute(self, sql: str, params: Iterable[Any] | None = None) -> None:
        self.conn.execute(sql, tuple(params or []))
        self._commit_if_needed()

    def executemany(self, sql: str, seq: Iterable[Iterable[Any]]) -> None:
        self.conn.executemany(sql, seq)
        self._commit_if_needed()

    def query(self, sql: str, params: Iterable[Any] | None = None) -> list[sqlite3.Row]:
        cur = self.conn.execute(sql, tuple(params or []))
        return cur.fetchall()

    def query_one(self, sql: str, params: Iterable[Any] | None = None):
        cur = self.conn.execute(sql, tuple(params or []))
        return cur.fetchone()

    def insert_record(self, table: str, record: Any) -> None:
        if is_dataclass(record):
            data = asdict(record)
        elif isinstance(record, dict):
            data = record
        else:
            data = record.dict()
        cols = ', '.join(data.keys())
        placeholders = ', '.join('?' for _ in data)
        sql = f'INSERT INTO {table} ({cols}) VALUES ({placeholders})'
        self.conn.execute(sql, tuple(data.values()))
        self._commit_if_needed()

    def upsert_project(self, project_id: str, name: str, scope_mode: str | None = None, metadata_json: str = '{}') -> None:
        self.conn.execute(
            'INSERT INTO projects(id, name, scope_mode, metadata_json) VALUES(?, ?, ?, ?) '
            'ON CONFLICT(id) DO UPDATE SET name=excluded.name, scope_mode=excluded.scope_mode, metadata_json=excluded.metadata_json',
            (project_id, name, scope_mode, metadata_json),
        )
        self._commit_if_needed()

    @contextmanager
    def transaction(self):
        try:
            if self._tx_depth == 0:
                self.conn.execute('BEGIN')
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
