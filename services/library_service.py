"""Bounded local scan/query workers. All UI publication passes through Qt slots."""
from pathlib import Path
import base64
import hashlib
import math
import os
import tempfile
import threading
import sqlite3

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal, pyqtSlot
from core.local_library import LibraryStore, SUPPORTED_EXTENSIONS, normalize_path, search_text
from utils.sqlite_store import connection
from utils.paths import covers_cache_dir


class ScanCancelled(Exception):
    pass


def backend_extensions(backend):
    if backend == 'vlc':
        return SUPPORTED_EXTENSIONS
    from PyQt6.QtMultimedia import QMediaFormat
    media = QMediaFormat()
    mode = QMediaFormat.ConversionMode.Decode
    formats = {value.name for value in media.supportedFileFormats(mode)}
    codecs = {value.name for value in media.supportedAudioCodecs(mode)}
    requirements = {
        '.mp3': ({'MP3'}, {'MP3'}), '.flac': ({'FLAC'}, {'FLAC'}),
        '.m4a': ({'Mpeg4Audio','MPEG4'}, {'AAC','ALAC'}), '.aac': ({'AAC'}, {'AAC'}),
        '.ogg': ({'Ogg'}, {'Vorbis','Opus'}), '.opus': ({'Ogg'}, {'Opus'}),
        '.wav': ({'Wave'}, {'Wave'}), '.wma': ({'WMA'}, {'WMA'})}
    return frozenset(ext for ext,(containers,decoders) in requirements.items()
                     if containers & formats and decoders & codecs)


class ArtworkFiles:
    """Bounded encoded files only; decoded images belong to the shared CoverLoader."""
    BUDGET = 128 * 1024 * 1024
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.used = sum(p.stat().st_size for p in self.directory.glob('local-*.img'))

    def save(self, art):
        if not art or len(art) > 10_000_000:
            return ''
        target = self.directory / ('local-' + hashlib.sha256(art).hexdigest() + '.img')
        if target.exists():
            return target.as_uri()
        # Decode one changed cover in the worker, never cache source-size pixmaps in the UI.
        from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
        from PyQt6.QtGui import QImageReader
        source = QBuffer(); source.setData(QByteArray(art)); source.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(source)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 16_000_000:
            return ''
        if size.width() > 512 or size.height() > 512:
            reader.setScaledSize(size.scaled(QSize(512,512), Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull(): return ''
        output = QBuffer(); output.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(output, 'PNG'): return ''
        encoded = bytes(output.data())
        if self.used + len(encoded) > self.BUDGET:
            return ''
        fd, temporary = tempfile.mkstemp(prefix='.local-art-', dir=self.directory)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(encoded)
            os.replace(temporary, target)
            self.used += len(encoded)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return target.as_uri()


def _number(value):
    try:
        return max(0, int(str(value).split('/')[0]))
    except (ValueError, TypeError):
        return 0


def read_metadata(path, artwork_dir):
    """Mutagen only runs in a scan worker; artwork bytes are bounded, never QPixmap."""
    import mutagen
    from mutagen._vorbis import VCommentDict
    from mutagen.asf import ASFTags
    from mutagen.flac import Picture
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4Tags
    media = mutagen.File(path)
    if media is None:
        raise ValueError('Формат не распознан')
    tags = media.tags
    # Select by the parsed tag mapping, not the file extension (WAV uses ID3).
    # Vorbis comments reject non-ASCII MP4 atoms even on a missing-key lookup.
    if isinstance(tags, VCommentDict):
        keys = dict(title=('title',), artist=('artist',), album=('album',),
                    album_artist=('albumartist', 'album artist'),
                    track_no=('tracknumber',), disc_no=('discnumber',),
                    year=('date', 'year'), genre=('genre',))
    elif isinstance(tags, ID3):
        keys = dict(title=('TIT2',), artist=('TPE1',), album=('TALB',),
                    album_artist=('TPE2',), track_no=('TRCK',), disc_no=('TPOS',),
                    year=('TDRC',), genre=('TCON',))
    elif isinstance(tags, MP4Tags):
        keys = dict(title=('\xa9nam',), artist=('\xa9ART',), album=('\xa9alb',),
                    album_artist=('aART',), track_no=('trkn',), disc_no=('disk',),
                    year=('\xa9day',), genre=('\xa9gen',))
    elif isinstance(tags, ASFTags):
        keys = dict(title=('Title',), artist=('Author',), album=('WM/AlbumTitle',),
                    album_artist=('WM/AlbumArtist',), track_no=('WM/TrackNumber',),
                    disc_no=('WM/PartOfSet',), year=('WM/Year',), genre=('WM/Genre',))
    else:
        # Raw AAC and other recognized audio without a supported tag mapping.
        keys = {}
    if tags is None:
        tags = {}

    def tag(field):
        for key in keys.get(field, ()):
            value = tags.get(key)
            if value is None:
                continue
            value = getattr(value, 'text', value)
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ''
            if isinstance(value, tuple):
                value = value[0] if value else ''
            if str(value).strip():
                return str(value).strip()
        return ''

    duration = float(getattr(media.info, 'length', 0) or 0)
    if not math.isfinite(duration) or duration < 0:
        duration = 0
    data = dict(title=tag('title') or Path(path).stem,
                artist=tag('artist') or 'Unknown Artist',
                album=tag('album') or 'Unknown Album',
                album_artist=tag('album_artist'),
                track_no=_number(tag('track_no')), disc_no=_number(tag('disc_no')),
                year=tag('year'), genre=tag('genre'),
                duration=duration, cover_url='')
    art = None
    pictures = getattr(media, 'pictures', None)
    if pictures:
        art = next((p.data for p in pictures if p.type == 3), pictures[0].data)
    elif hasattr(tags, 'getall') and tags.getall('APIC'):
        frames = tags.getall('APIC')
        art = next((p.data for p in frames if p.type == 3), frames[0].data)
    elif tags.get('covr'):
        art = bytes(tags['covr'][0])
    elif tags.get('metadata_block_picture'):
        value = tags['metadata_block_picture'][0]
        if len(value) <= 14_000_000:
            try: art = Picture(base64.b64decode(value)).data
            except (ValueError, mutagen.MutagenError): art = None
    if art:
        try:
            cache = artwork_dir if isinstance(artwork_dir, ArtworkFiles) else ArtworkFiles(artwork_dir)
            data['cover_url'] = cache.save(art)
        except OSError:
            # Artwork cache failure must not make a valid audio file unavailable.
            data['cover_url'] = ''
    return data


class LibraryScanner:
    def __init__(self, store, *, reader=read_metadata, artwork_dir=None):
        self.store = store
        self.reader = reader
        self.artwork_dir = artwork_dir
        self.extensions = SUPPORTED_EXTENSIONS

    def scan(self, folders, cancelled=None, progress=None):
        cancelled = cancelled or threading.Event()
        try: art_dir = ArtworkFiles(self.artwork_dir or covers_cache_dir())
        except OSError: art_dir = self.artwork_dir or covers_cache_dir()
        counts = dict(new=0, changed=0, unchanged=0, missing=0, errors=0, processed=0)
        with connection(self.store.db_path, transaction=False) as conn:
            previous = {row['path']: dict(row) for row in conn.execute('SELECT * FROM library_tracks')}
        parsed = {}
        extensions = self.extensions
        for folder in folders:
            if cancelled.is_set():
                return dict(counts, cancelled=True)
            root = folder['path']; seen = {}; failed = []; warnings = []
            def onerror(error):
                if isinstance(error, FileNotFoundError):
                    warnings.append('Папка или диск недоступны')
                else:
                    failed.append(os.path.normcase(os.path.abspath(error.filename or root)))
                    warnings.append('Нет доступа к части папки')
            if not Path(root).exists():
                warnings.append('Папка или диск недоступны')
            for directory, _dirs, files in os.walk(root, onerror=onerror, followlinks=False):
                for name in files:
                    if cancelled.is_set():
                        return dict(counts, cancelled=True)
                    raw = Path(directory) / name
                    if raw.suffix.lower() not in extensions:
                        try: old_path = normalize_path(raw) if raw.suffix.lower() in SUPPORTED_EXTENSIONS else None
                        except (OSError,RuntimeError): continue
                        if old_path in previous:
                            seen[old_path] = dict(previous[old_path], availability='UNSUPPORTED',
                                                  error='Аудиобэкенд не поддерживает формат')
                        continue
                    path = None
                    try:
                        path = normalize_path(raw)
                        path.encode('utf-8')
                        stat = raw.stat()
                    except FileNotFoundError:
                        warnings.append('Файл исчез во время сканирования'); continue
                    except (OSError,UnicodeError,RuntimeError):
                        failed.append(path or str(raw.absolute())); warnings.append('Не удалось прочитать файл'); continue
                    if path in seen:
                        continue
                    old = previous.get(path)
                    if old and not old.get('error') and old['size'] == stat.st_size and old['mtime_ns'] == stat.st_mtime_ns:
                        value = dict(old)
                        if value['availability'] in ('MISSING', 'UNAVAILABLE'):
                            value['availability'] = 'AVAILABLE'
                            value['error'] = ''
                        counts['unchanged'] += 1
                    elif path in parsed:
                        value = parsed[path]
                    else:
                        try:
                            value = self.reader(path, art_dir)
                            value = dict(value, availability='AVAILABLE', error='')
                            for key in ('title','artist','album','album_artist','year','genre'):
                                if key in value:
                                    value[key] = str(value[key] or '').encode('utf-8','replace').decode('utf-8')
                        except Exception:
                            # Mutagen has several format-specific exception classes; isolate each file.
                            value = dict(title=raw.stem, artist='Unknown Artist', album='Unknown Album',
                                         availability='ERROR', error='Не удалось прочитать metadata')
                            counts['errors'] += 1
                        value.update(path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
                        parsed[path] = value
                        counts['changed' if old else 'new'] += 1
                    seen[path] = value
                    counts['processed'] += 1
                    if progress and counts['processed'] % 100 == 0:
                        progress(counts['processed'])
            # Only commit if this exact configured folder revision still exists.
            with connection(self.store.db_path) as conn:
                revision = conn.execute('SELECT revision FROM library_folders WHERE path=?', (root,)).fetchone()
                if cancelled.is_set() or revision is None or revision[0] != folder['revision']:
                    continue
                owned = conn.execute('SELECT path FROM library_members WHERE folder=?', (root,)).fetchall()
                for row in owned:
                    if cancelled.is_set():
                        raise ScanCancelled()
                    path = row[0]
                    if path not in seen:
                        inaccessible = any(path == prefix or path.startswith(prefix + os.sep) for prefix in failed)
                        status = 'UNAVAILABLE' if inaccessible else 'MISSING'
                        conn.execute('UPDATE library_tracks SET availability=? WHERE path=?', (status, path))
                        counts['missing'] += not inaccessible
                for path, value in seen.items():
                    if cancelled.is_set():
                        raise ScanCancelled()
                    old = previous.get(path)
                    if old != value:
                        columns = ('path','size','mtime_ns','title','artist','album','album_artist','duration',
                                   'track_no','disc_no','year','genre','cover_url','availability','error','search_key')
                        data = dict(value)
                        data['search_key'] = search_text(' '.join(str(data.get(k, '')) for k in ('title','artist','album')))
                        defaults = dict(album_artist='', duration=0, track_no=0, disc_no=0, year='', genre='', cover_url='', error='')
                        values = [data.get(k, defaults.get(k, '')) for k in columns]
                        update = ','.join(f'{k}=excluded.{k}' for k in columns if k != 'path')
                        conn.execute(f"INSERT INTO library_tracks ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) ON CONFLICT(path) DO UPDATE SET {update}", values)
                    conn.execute('INSERT OR IGNORE INTO library_members(folder,path) VALUES (?,?)', (root,path))
                conn.execute('UPDATE library_folders SET status=?, warning=? WHERE path=?',
                             ('WARNING' if warnings else 'READY', '; '.join(sorted(set(warnings))), root))
        return counts


class _Signals(QObject):
    done = pyqtSignal(str, int, object)
    progress = pyqtSignal(int, int)


class _Job(QRunnable):
    def __init__(self, kind, generation, operation):
        super().__init__(); self.setAutoDelete(True)
        self.kind, self.generation, self.operation = kind, generation, operation
        self.signals = _Signals()

    def run(self):
        try:
            result = self.operation(self.signals)
        except ScanCancelled:
            result = {'cancelled': True}
        except Exception:
            result = {'error': 'Не удалось прочитать или обновить библиотеку'}
        self.signals.done.emit(self.kind, self.generation, result)


class LibraryService(QObject):
    updated = pyqtSignal(object)
    search_ready = pyqtSignal(str, object)
    search_failed = pyqtSignal(str, str)
    availability_ready = pyqtSignal(object)
    scan_state = pyqtSignal(str)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.scanner = LibraryScanner(store)
        self._scan_pool = QThreadPool(self); self._scan_pool.setMaxThreadCount(1)
        self._query_pool = QThreadPool(self); self._query_pool.setMaxThreadCount(1)
        self._generations = {'scan':0, 'view':0, 'search':0, 'availability':0, 'config':0}
        self._active = {}; self._pending = {}; self._closed = False
        self._cancel = threading.Event()
        self._config_pending = []

    def _request(self, kind, operation):
        if self._closed:
            return
        self._generations[kind] += 1
        spec = (self._generations[kind], operation)
        if kind in self._active:
            self._pending[kind] = spec
        else:
            self._start(kind, spec)

    def _start(self, kind, spec):
        if kind == 'config': self._config_pending = []
        generation, operation = spec
        worker = _Job(kind, generation, operation)
        self._active[kind] = worker.signals
        worker.signals.done.connect(self._done)
        worker.signals.progress.connect(self._progress)
        (self._scan_pool if kind == 'scan' else self._query_pool).start(worker)

    def refresh(self):
        self._request('view', lambda _signals: self.store.snapshot() if self.store is not None else
                      {'error':'Не удалось открыть локальный индекс. Остальные функции доступны.'})

    def search(self, query):
        query = ' '.join(query.split())
        self._search_query = query
        self._request('search', lambda _signals: {'query':query, 'tracks':self.store.tracks(query, limit=20) if query else []}
                      if self.store is not None or not query else {'error':'Локальный индекс недоступен'})

    def check_sources(self, paths):
        def check(_signals):
            missing = set()
            for path in paths:
                try: exists = Path(path).is_file()
                except OSError: exists = False
                if not exists: missing.add('local:' + path)
            return missing
        self._request('availability', check)

    def rescan(self):
        if self._closed:
            return
        if self.store is None:
            self.scan_state.emit('Не удалось открыть локальный индекс'); return
        self._cancel.set(); self._cancel = threading.Event()
        event = self._cancel
        self.scan_state.emit('Сканирование…')
        generation = self._generations['scan'] + 1
        self._request('scan', lambda signals: self.scanner.scan(self.store.begin_scan(),event,
                       lambda n: signals.progress.emit(generation, n)))

    def configure(self, action, path):
        if self._closed: return
        if self.store is None:
            self.scan_state.emit('Не удалось открыть локальный индекс'); return
        self._cancel.set()
        self._generations['scan'] += 1
        self._pending.pop('scan', None)
        self._config_pending.append((action,path))
        commands = tuple(self._config_pending)
        def update(_signals):
            errors = []
            for operation, value in commands:
                try:
                    (self.store.add_folder if operation == 'add' else self.store.remove_folder)(value)
                except (ValueError,OSError,sqlite3.Error,RuntimeError,UnicodeError):
                    errors.append('Не удалось изменить папку. Проверьте путь и права доступа.')
            return {'error': '; '.join(errors)} if errors else {}
        self.scan_state.emit('Обновление папок…')
        self._request('config', update)

    @pyqtSlot(int, int)
    def _progress(self, generation, count):
        if not self._closed and generation == self._generations['scan']:
            self.scan_state.emit(f'Сканирование… обработано {count} файлов')

    @pyqtSlot(str, int, object)
    def _done(self, kind, generation, result):
        self._active.pop(kind, None)
        if not self._closed and generation == self._generations[kind]:
            if kind == 'scan':
                if 'error' in result:
                    self.scan_state.emit(result['error'])
                else:
                    self.scan_state.emit(f"Готово: {result.get('processed',0)} файлов; ошибок: {result.get('errors',0)}")
                self.refresh()
            elif kind == 'config':
                self.refresh()
                if result.get('error'): self.scan_state.emit(result['error'])
                else: self.rescan()
            elif kind == 'view':
                self.updated.emit(result)
            elif kind == 'search':
                if result.get('error'):
                    self.search_failed.emit(self._search_query, result['error'])
                else:
                    self.search_ready.emit(result.get('query',self._search_query), result.get('tracks',[]))
            elif kind == 'availability':
                if isinstance(result,set): self.availability_ready.emit(result)
        pending = self._pending.pop(kind, None)
        if pending and not self._closed:
            self._start(kind, pending)

    def shutdown(self):
        self._closed = True; self._cancel.set(); self._pending.clear()
        for kind in self._generations:
            self._generations[kind] += 1
