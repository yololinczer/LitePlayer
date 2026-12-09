"""SQLite database manager for history, favorites, and search suggestions."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from utils.sqlite_store import connection
from utils.track_identity import track_id, compatible_id
from core.durable_sources import durable_track_data, canonical_uuid
from utils.config import _locked_config
import logging
import uuid
import re
import json

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Manages SQLite database for liteplayer."""

    def __init__(self, db_path: Path | None = None) -> None:
        if db_path is None:
            from utils.paths import database_path
            db_path = database_path()
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    SCHEMA_VERSION = 2
    # These methods are called from Qt slots. A locked profile must fail
    # promptly instead of freezing the event loop for SQLite's default 10 s.
    UI_LOCK_TIMEOUT_S = 0.25

    def _connection(self, *, write: bool = False):
        return connection(self.db_path, transaction=write, timeout=self.UI_LOCK_TIMEOUT_S)

    def _init_db(self) -> None:
        with _locked_config(self.db_path):
            with connection(self.db_path, transaction=False, timeout=self.UI_LOCK_TIMEOUT_S) as conn:
                version = conn.execute('PRAGMA user_version').fetchone()[0]
                if version > self.SCHEMA_VERSION:
                    raise ValueError('База создана более новой версией LitePlayer')
                if version == self.SCHEMA_VERSION:
                    return
                existing = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone()
                if existing:
                    backup_path = self.db_path.with_name(self.db_path.name + '.backup-' + uuid.uuid4().hex)
                    with connection(backup_path, transaction=False) as backup:
                        conn.backup(backup)
                        # New migration backups must not copy old transport
                        # credentials into another logical persistence store.
                        self._sanitize_source_rows(backup)
                        if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                            raise RuntimeError('Резервная копия базы не прошла проверку')
                    self.last_backup = backup_path
                conn.execute('BEGIN IMMEDIATE')
                if version == 0:
                    self._migrate(conn)
                for table in ('history', 'favorites', 'playlist_tracks'):
                    columns = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
                    if 'canonical_id' not in columns:
                        conn.execute(f'ALTER TABLE {table} ADD COLUMN canonical_id TEXT')
                    if 'identity_json' not in columns:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN identity_json TEXT NOT NULL DEFAULT '{{}}'")
                self._sanitize_source_rows(conn)
                if conn.execute('PRAGMA foreign_key_check').fetchall():
                    raise RuntimeError('Нарушены связи в базе')
                if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('Нарушена целостность базы')
                conn.execute(f'PRAGMA user_version = {self.SCHEMA_VERSION}')
                conn.commit()

    @staticmethod
    def _sanitize_source_rows(conn):
        for table in ('history', 'favorites', 'playlist_tracks'):
            columns = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
            if not columns or not ({'track_id', 'stream_url', 'query', 'video_id'} & columns):
                continue
            for row in conn.execute(f'SELECT * FROM {table}').fetchall():
                data = dict(row)
                if not any(data.get(k) for k in ('track_id', 'video_id', 'stream_url', 'query')):
                    data['track_id'] = f"legacy:{table}:{row['id']}"
                projected = durable_track_data(data)
                names = [k for k in ('track_id', 'stream_url', 'query', 'video_id') if k in columns]
                conn.execute(f'UPDATE {table} SET '+','.join(k+'=?' for k in names)+' WHERE id=?',
                             (*[projected[k] for k in names], row['id']))

    @staticmethod
    def _known_canonical(conn, data):
        explicit = canonical_uuid(data.get('canonical_id'))
        if explicit:
            return explicit
        # Exact attached sources only; never populate canonical entities or
        # infer recording identity from title/artist during migration/write.
        key = data.get('track_id', '')
        if key.startswith('local:'):
            query, params = "provider='local' AND provider_id=?", (key[6:],)
        elif key.startswith('youtube:'):
            query, params = "provider IN ('youtube','ytmusic') AND provider_id=?", (key[8:],)
        else:
            return None
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='provider_identities'").fetchone():
            return None
        owners = {r[0] for r in conn.execute('SELECT canonical_id FROM provider_identities WHERE entity_type=\'track\' AND '+query, params)}
        return next(iter(owners)) if len(owners) == 1 else None

    @staticmethod
    def _identity_json(data):
        return json.dumps({k: data.get(k) for k in ('persistent_source',
            'original_source_identity', 'selected_source_identity', 'metadata_authority')})

    @staticmethod
    def _collection_row(row):
        result = dict(row)
        metadata = json.loads(result.pop('identity_json', '{}'))
        if isinstance(metadata, dict):
            for key in ('persistent_source', 'original_source_identity',
                        'selected_source_identity', 'metadata_authority'):
                if key in metadata:
                    result[key] = metadata[key]
        result['requires_resolution'] = result.get('track_id', '').startswith('unresolved:')
        return result

    def _migrate(self, conn):
        cursor = conn.cursor()
        # History table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query TEXT NOT NULL,
                video_id TEXT,
                title TEXT,
                artist TEXT,
                thumbnail TEXT,
                duration INTEGER,
                played_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Favorites table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS favorites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_id TEXT UNIQUE NOT NULL,
                title TEXT,
                artist TEXT,
                thumbnail TEXT,
                duration INTEGER,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Search suggestions table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS search_suggestions (
                query TEXT UNIQUE NOT NULL,
                used_count INTEGER DEFAULT 1,
                last_used TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Playlists table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                cover_path TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Playlist tracks table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS playlist_tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id INTEGER NOT NULL,
                video_id TEXT NOT NULL,
                title TEXT,
                artist TEXT,
                thumbnail TEXT,
                duration INTEGER,
                stream_url TEXT,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                position INTEGER DEFAULT 0,
                FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE,
                UNIQUE(playlist_id, video_id)
            )
        """)
        

        conn.execute('DELETE FROM playlist_tracks WHERE playlist_id NOT IN (SELECT id FROM playlists)')
        for table in ('history', 'favorites', 'playlist_tracks'):
            conn.execute(f'ALTER TABLE {table} ADD COLUMN track_id TEXT')
            columns = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
            if 'stream_url' not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN stream_url TEXT DEFAULT ''")
            if 'query' not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN query TEXT DEFAULT ''")
            if table in ('favorites', 'playlist_tracks'):
                schema = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
                new_schema = schema.replace(f'CREATE TABLE {table}', f'CREATE TABLE {table}_new')
                new_schema = new_schema.replace('video_id TEXT UNIQUE NOT NULL', 'video_id TEXT NOT NULL')
                new_schema = re.sub(r'UNIQUE\s*\(\s*playlist_id\s*,\s*video_id\s*\)', 'UNIQUE(playlist_id, track_id)', new_schema, flags=re.I)
                conn.execute(new_schema)
                conn.execute(f'INSERT INTO {table}_new SELECT * FROM {table}')
                conn.execute(f'DROP TABLE {table}')
                conn.execute(f'ALTER TABLE {table}_new RENAME TO {table}')
            seen = set()
            for row in conn.execute(f'SELECT * FROM {table} ORDER BY id').fetchall():
                value = dict(row)
                old_video = value.get('video_id') or ''
                if old_video and not re.fullmatch(r'[A-Za-z0-9_-]{11}', old_video):
                    value['video_id'] = ''
                    if old_video.startswith(('http://','https://','file://')) or Path(old_video).is_absolute():
                        value['stream_url'] = old_video
                    elif not value.get('query'):
                        # Old favorites stored a search query in video_id.
                        value['query'] = old_video
                    conn.execute(f'UPDATE {table} SET video_id=?,stream_url=?,query=? WHERE id=?',
                        (value['video_id'],value.get('stream_url') or '',value.get('query') or '',row['id']))
                try:
                    identity = track_id(value)
                except ValueError:
                    identity = f"legacy:{table}:{row['id']}"
                scope = row['playlist_id'] if table == 'playlist_tracks' else table
                if (scope, identity) in seen:
                    identity = f"legacy:{table}:{row['id']}"
                seen.add((scope, identity))
                conn.execute(f'UPDATE {table} SET track_id=? WHERE id=?', (identity,row['id']))
        conn.execute('CREATE UNIQUE INDEX favorites_identity ON favorites(track_id)')
        for row in conn.execute('SELECT id FROM playlists').fetchall():
            tracks = conn.execute('SELECT id FROM playlist_tracks WHERE playlist_id=? ORDER BY position,id', (row[0],)).fetchall()
            for position, item in enumerate(tracks):
                conn.execute('UPDATE playlist_tracks SET position=? WHERE id=?', (position,item[0]))
        for name, table, columns in (
            ('history_video', 'history', 'video_id'), ('history_query','history','query'),
            ('history_time','history','played_at'), ('history_identity','history','track_id'),
            ('playlist_order','playlist_tracks','playlist_id,position')):
            conn.execute(f'CREATE INDEX {name} ON {table}({columns})')

    def add_to_history(self, info: dict[str, Any]) -> None:
        """Add track to playback history (deduped).

        If the track (matched by its stable source identity)
        already exists the old rows are removed first so the track always
        appears as the most-recently played entry when history is loaded with
        ``ORDER BY played_at DESC``.
        """
        info = durable_track_data(info)
        with self._connection(write=True) as conn:
            cursor = conn.cursor()

            video_id = (info.get("video_id") or "").strip()
            query = (info.get("query") or "").strip()

            identity = track_id(info)
            cursor.execute('DELETE FROM history WHERE track_id=?', (identity,))
            cursor.execute("""
                INSERT INTO history (query, video_id, title, artist, thumbnail, duration, track_id, stream_url,canonical_id,identity_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                query,
                video_id,
                info.get("title", ""),
                info.get("artist", ""),
                info.get("thumbnail", ""),
                info.get("duration", 0),
                identity, info.get("stream_url", ""), self._known_canonical(conn, info), self._identity_json(info),
            ))

    def toggle_favorite(self, info: dict[str, Any]) -> bool:
        """Toggle favorite status. Returns True if now favorite."""
        info = durable_track_data(info)
        identity = track_id(info)
        video_id = info.get("video_id") or ""
        
        with self._connection(write=True) as conn:
            cursor = conn.cursor()
            
            # Check if already exists
            cursor.execute("SELECT id FROM favorites WHERE track_id = ?", (identity,))
            existing = cursor.fetchone()
            
            if existing:
                # Remove
                cursor.execute("DELETE FROM favorites WHERE track_id = ?", (identity,))
                return False
            else:
                # Add
                cursor.execute("""
                    INSERT INTO favorites (video_id, title, artist, thumbnail, duration, track_id, stream_url, query,canonical_id,identity_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    video_id,
                    info.get("title", ""),
                    info.get("artist", ""),
                    info.get("thumbnail", ""),
                    info.get("duration", 0),
                    identity, info.get("stream_url", ""), info.get("query", ""), self._known_canonical(conn, info), self._identity_json(info),
                ))
                return True

    def is_favorite(self, video_id: str) -> bool:
        """Check if track is in favorites."""
        if not video_id:
            return False
        identity = track_id(video_id)
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM favorites WHERE track_id = ?", (identity,))
            return cursor.fetchone() is not None

    def get_favorites(self) -> list[dict[str, Any]]:
        with self._connection() as conn:
            return [self._collection_row(row) for row in conn.execute('SELECT * FROM favorites ORDER BY added_at DESC,id DESC')]

    def add_search_query(self, query: str) -> None:
        """Add or update search query for suggestions."""
        query = query.strip()
        if not query:
            return
        
        with self._connection(write=True) as conn:
            cursor = conn.cursor()
            
            # Check if exists
            cursor.execute("SELECT used_count FROM search_suggestions WHERE query = ?", (query,))
            existing = cursor.fetchone()
            
            if existing:
                # Update count and timestamp
                cursor.execute("""
                    UPDATE search_suggestions
                    SET used_count = used_count + 1, last_used = CURRENT_TIMESTAMP
                    WHERE query = ?
                """, (query,))
            else:
                # Insert new
                cursor.execute("""
                    INSERT INTO search_suggestions (query, used_count)
                    VALUES (?, 1)
                """, (query,))
            

    def get_search_suggestions(self, prefix: str, limit: int = 10) -> list[str]:
        """Get search suggestions matching prefix."""
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT query
                FROM search_suggestions
                WHERE query LIKE ?
                ORDER BY used_count DESC, last_used DESC
                LIMIT ?
            """, (f"{prefix}%", limit))
            
            return [row[0] for row in cursor.fetchall()]

    def get_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connection() as conn:
            return [self._collection_row(row) for row in conn.execute('SELECT * FROM history ORDER BY played_at DESC,id DESC LIMIT ?', (limit,))]

    def create_playlist(self, name: str, cover_path: str | None = None) -> int:
        """Create a new playlist. Returns playlist ID."""
        with self._connection(write=True) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO playlists (name, cover_path)
                VALUES (?, ?)
            """, (name, cover_path))
            return cursor.lastrowid

    def create_playlist_with_tracks(self, name: str, tracks: list[dict[str, Any]]) -> tuple[int, int]:
        """Save a queue snapshot atomically using the existing playlist duplicate policy."""
        with self._connection(write=True) as conn:
            playlist_id = conn.execute('INSERT INTO playlists (name) VALUES (?)', (name,)).lastrowid
            rows = []
            seen = set()
            for data in tracks:
                data = durable_track_data(data)
                identity = track_id(data)
                if identity in seen:
                    continue
                seen.add(identity)
                rows.append((playlist_id, data.get('video_id') or '', data.get('title') or '',
                             data.get('artist') or '', data.get('thumbnail') or '',
                             data.get('duration') or 0, data.get('stream_url') or '',
                             len(rows), identity, self._known_canonical(conn, data), self._identity_json(data)))
            conn.executemany('''INSERT INTO playlist_tracks
                (playlist_id,video_id,title,artist,thumbnail,duration,stream_url,position,track_id,canonical_id,identity_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)''', rows)
            return playlist_id, len(rows)

    def delete_playlist(self, playlist_id: int) -> bool:
        """Delete a playlist. Returns True if successful."""
        with self._connection(write=True) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
            return cursor.rowcount > 0

    def rename_playlist(self, playlist_id: int, new_name: str) -> bool:
        """Rename a playlist. Returns True if successful."""
        with self._connection(write=True) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE playlists 
                SET name = ? 
                WHERE id = ?
            """, (new_name, playlist_id))
            return cursor.rowcount > 0

    def get_all_playlists(self) -> list[dict[str, Any]]:
        """Get all playlists."""
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, name, cover_path, created_at
                FROM playlists
                ORDER BY created_at DESC
            """)
            
            playlists = []
            for row in cursor.fetchall():
                playlists.append({
                    "id": row[0],
                    "name": row[1],
                    "cover_path": row[2],
                    "created_at": row[3],
                })
            return playlists

    def add_track_to_playlist(self, playlist_id: int, track_data: dict[str, Any]) -> bool:
        track_data = durable_track_data(track_data)
        identity = track_id(track_data)
        with self._connection(write=True) as conn:
            if conn.execute('SELECT 1 FROM playlist_tracks WHERE playlist_id=? AND track_id=?', (playlist_id,identity)).fetchone():
                return False
            position = conn.execute('SELECT COUNT(*) FROM playlist_tracks WHERE playlist_id=?', (playlist_id,)).fetchone()[0]
            conn.execute("""INSERT INTO playlist_tracks
                (playlist_id,video_id,title,artist,thumbnail,duration,stream_url,position,track_id,canonical_id,identity_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (playlist_id,track_data.get('video_id') or '',
                track_data.get('title',''),track_data.get('artist',''),track_data.get('thumbnail',''),
                track_data.get('duration',0),track_data.get('stream_url',''),position,identity,
                self._known_canonical(conn, track_data), self._identity_json(track_data)))
            return True

    def remove_track_from_playlist(self, playlist_id: int, track_id: int) -> bool:
        with self._connection(write=True) as conn:
            row = conn.execute('SELECT position FROM playlist_tracks WHERE id=? AND playlist_id=?', (track_id,playlist_id)).fetchone()
            if row is None:
                return False
            conn.execute('DELETE FROM playlist_tracks WHERE id=? AND playlist_id=?', (track_id,playlist_id))
            conn.execute('UPDATE playlist_tracks SET position=position-1 WHERE playlist_id=? AND position>?', (playlist_id,row[0]))
            return True

    def remove_track_from_playlist_by_video_id(self, playlist_id: int, video_id: str) -> bool:
        with self._connection(write=True) as conn:
            row = conn.execute('SELECT id,position FROM playlist_tracks WHERE playlist_id=? AND track_id=?', (playlist_id,compatible_id(video_id))).fetchone()
            if row is None:
                return False
            conn.execute('DELETE FROM playlist_tracks WHERE id=?', (row[0],))
            conn.execute('UPDATE playlist_tracks SET position=position-1 WHERE playlist_id=? AND position>?', (playlist_id,row[1]))
            return True

    def get_playlist_tracks(self, playlist_id: int) -> list[dict[str, Any]]:
        with self._connection() as conn:
            return [self._collection_row(row) for row in conn.execute('SELECT * FROM playlist_tracks WHERE playlist_id=? ORDER BY position,id', (playlist_id,))]

    def reorder_playlist_tracks(self, playlist_id: int, new_order: list[int]) -> bool:
        with self._connection(write=True) as conn:
            if conn.execute('SELECT 1 FROM playlists WHERE id=?', (playlist_id,)).fetchone() is None:
                return False
            expected = {row[0] for row in conn.execute('SELECT id FROM playlist_tracks WHERE playlist_id=?', (playlist_id,))}
            if len(new_order) != len(expected) or len(set(new_order)) != len(new_order) or set(new_order) != expected:
                return False
            for position, row_id in enumerate(new_order):
                conn.execute('UPDATE playlist_tracks SET position=? WHERE id=? AND playlist_id=?', (position,row_id,playlist_id))
            return True

    def get_playlist_by_name(self, name: str) -> dict[str, Any] | None:
        """Get playlist by name."""
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, name, cover_path, created_at
                FROM playlists
                WHERE name = ?
            """, (name,))
            row = cursor.fetchone()
            if row:
                return {
                    "id": row[0],
                    "name": row[1],
                    "cover_path": row[2],
                    "created_at": row[3],
                }
            return None
