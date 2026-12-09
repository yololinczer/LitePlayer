"""The only SQLite connection boundary used by LitePlayer."""
import sqlite3
import logging
from contextlib import contextmanager

logger = logging.getLogger(__name__)

@contextmanager
def connection(path, *, transaction=True, timeout=10.0):
    conn = None
    try:
        conn = sqlite3.connect(path, timeout=timeout, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')
        if transaction:
            conn.execute('BEGIN IMMEDIATE')
        yield conn
        if transaction and conn.in_transaction:
            conn.commit()
    except Exception:
        if conn is not None and conn.in_transaction:
            conn.rollback()
        logger.exception('Операция SQLite не завершена: блокировка, ошибка данных или записи')
        raise
    finally:
        if conn is not None:
            conn.close()
