"""Local library tables in the existing player database; no playback ownership."""
from pathlib import Path
import os
import math
import uuid
import unicodedata
from utils.sqlite_store import connection

SUPPORTED_EXTENSIONS = frozenset({'.mp3', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.wav', '.wma'})


def normalize_path(path):
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def search_text(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value or '')).casefold().split())


def album_key(track):
    return (track.get('album_artist') or track['artist'], track['album'])


def album_order(track):
    return (track.get('disc_no',0), track.get('track_no',0), search_text(track['title']), track['file_path'])


def group_tracks(tracks):
    albums = {}; artists = {}
    for track in tracks:
        albums.setdefault(album_key(track),[]).append(track)
        artists.setdefault(track['artist'],[]).append(track)
    for values in albums.values(): values.sort(key=album_order)
    keys = sorted(albums,key=lambda x:(search_text(x[0]),search_text(x[1])))
    names = sorted(artists,key=search_text)
    return dict(albums=albums,artists=artists,
                album_rows=[(key,f'{key[1]} · {key[0]}') for key in keys],
                artist_rows=[(name,name) for name in names])


class LibraryStore:
    SCHEMA_VERSION = 2

    def __init__(self, db_path, *, lock_timeout=10.0):
        self.db_path = Path(db_path)
        self.lock_timeout = lock_timeout
        with connection(self.db_path, timeout=self.lock_timeout) as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS library_schema (version INTEGER NOT NULL)')
            row = conn.execute('SELECT version FROM library_schema').fetchone()
            if row and row[0] not in (1, self.SCHEMA_VERSION):
                raise ValueError('Неподдерживаемая версия индекса библиотеки')
            if not row:
                conn.execute('INSERT INTO library_schema VALUES (?)', (self.SCHEMA_VERSION,))
            conn.execute('''CREATE TABLE IF NOT EXISTS library_folders (
                path TEXT PRIMARY KEY, revision TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'IDLE', warning TEXT NOT NULL DEFAULT '')''')
            conn.execute('''CREATE TABLE IF NOT EXISTS library_tracks (
                path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
                title TEXT NOT NULL, artist TEXT NOT NULL, album TEXT NOT NULL,
                album_artist TEXT NOT NULL DEFAULT '', duration REAL NOT NULL DEFAULT 0,
                track_no INTEGER NOT NULL DEFAULT 0, disc_no INTEGER NOT NULL DEFAULT 0,
                year TEXT NOT NULL DEFAULT '', genre TEXT NOT NULL DEFAULT '',
                cover_url TEXT NOT NULL DEFAULT '', availability TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '', search_key TEXT NOT NULL,
                indexed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
            columns = {r['name'] for r in conn.execute('PRAGMA table_info(library_tracks)')}
            if 'canonical_id' not in columns:
                conn.execute('ALTER TABLE library_tracks ADD COLUMN canonical_id TEXT')
            conn.execute('UPDATE library_schema SET version=?', (self.SCHEMA_VERSION,))
            conn.execute('''CREATE TABLE IF NOT EXISTS library_members (
                folder TEXT NOT NULL REFERENCES library_folders(path) ON DELETE CASCADE,
                path TEXT NOT NULL REFERENCES library_tracks(path) ON DELETE CASCADE,
                PRIMARY KEY (folder, path))''')
            conn.execute('CREATE INDEX IF NOT EXISTS library_members_path ON library_members(path)')
            conn.execute('CREATE INDEX IF NOT EXISTS library_album ON library_tracks(album_artist, album, disc_no, track_no)')
            conn.execute('CREATE INDEX IF NOT EXISTS library_artist ON library_tracks(artist)')
            conn.execute('CREATE INDEX IF NOT EXISTS library_search_order ON library_tracks(search_key, path)')

    def add_folder(self, path):
        path = normalize_path(path)
        if not Path(path).is_dir():
            raise ValueError('Выберите доступную папку')
        with connection(self.db_path, timeout=self.lock_timeout) as conn:
            conn.execute('INSERT OR IGNORE INTO library_folders(path) VALUES (?)', (path,))
        return path

    def remove_folder(self, path):
        with connection(self.db_path, timeout=self.lock_timeout) as conn:
            conn.execute('DELETE FROM library_folders WHERE path=?', (normalize_path(path),))
            conn.execute('DELETE FROM library_tracks WHERE NOT EXISTS (SELECT 1 FROM library_members m WHERE m.path=library_tracks.path)')

    def folders(self):
        with connection(self.db_path, transaction=False, timeout=self.lock_timeout) as conn:
            return [dict(row) for row in conn.execute('SELECT * FROM library_folders ORDER BY path')]

    def associate_canonical(self, path, canonical_id):
        """Explicit known association; scanner metadata never guesses/merges it."""
        from core.durable_sources import canonical_uuid
        value = canonical_uuid(canonical_id)
        with connection(self.db_path, timeout=self.lock_timeout) as conn:
            if conn.execute('UPDATE library_tracks SET canonical_id=? WHERE path=?',
                            (value, str(path))).rowcount != 1:
                raise KeyError(path)

    def begin_scan(self):
        with connection(self.db_path, timeout=self.lock_timeout) as conn:
            # A removed/re-added path must never reuse an old scanner's revision.
            conn.execute('UPDATE library_folders SET revision=?', (uuid.uuid4().hex,))
            return [dict(row) for row in conn.execute('SELECT * FROM library_folders ORDER BY path')]

    @staticmethod
    def payload(row):
        data = dict(row)
        path = data['path']
        for key in ('title','artist','album','album_artist','year','genre','cover_url','error','search_key'):
            data[key] = str(data.get(key) or '')
        for key in ('track_no','disc_no'):
            try: data[key] = max(0, int(data.get(key) or 0))
            except (ValueError,TypeError): data[key] = 0
        try: duration = float(data.get('duration') or 0)
        except (ValueError,TypeError): duration = 0
        data['duration'] = duration if math.isfinite(duration) and duration >= 0 else 0
        data.update(track_id='local:' + path, source='local', file_path=path,
                    stream_url=path, url=path, video_id='', type='Song',
                    duration_s=data['duration'], duration_ms=int(data['duration'] * 1000),
                    thumbnail=data.get('cover_url', ''), playable=data['availability'] == 'AVAILABLE')
        return data

    def tracks(self, query='', *, limit=None):
        key = search_text(query)
        sql = 'SELECT * FROM library_tracks'
        args = []
        if key:
            # instr treats %, _ and backslashes literally. NFKC/casefold was stored at scan time.
            sql += ' WHERE instr(search_key, ?) > 0'
            args.append(key)
        sql += ' ORDER BY search_key, path'
        if limit is not None:
            sql += ' LIMIT ?'
            args.append(limit)
        with connection(self.db_path, transaction=False, timeout=self.lock_timeout) as conn:
            return [self.payload(row) for row in conn.execute(sql, args)]

    def snapshot(self):
        tracks = self.tracks()
        return dict(tracks=tracks, folders=self.folders(), **group_tracks(tracks))
