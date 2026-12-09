"""Real temporary SQLite/files/process locks; Qt boundaries only are faked.
Run: python -B -m unittest discover -s tests -p test_storage_scenarios.py -v
"""
import ast
import hashlib
import json
import multiprocessing
import os
import shutil
import sys
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
import test_critical_scenarios as critical
from utils.sqlite_store import connection
from utils.track_identity import track_id
from utils.audio_cache import MetadataStore, Lease, pin, cleanup, cleanup_partial

ROOT = Path(__file__).resolve().parents[1]
database = critical.load_file('core/database.py','stage2_database')
providers = critical.load_file('integrations/lyrics_providers.py','stage2_lyrics')
recommendations = critical.load_file('core/recommendations.py','stage2_recommendations')


def metadata_row():
    return dict(title='Track', artist='Artist',thumbnail='', duration=123)


def process_update(path, key):
    MetadataStore(path).update({key:metadata_row()})


def process_pin(path, ready, release):
    lease = pin(path)
    ready.set()
    release.wait(15)
    lease.close()


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/'player.db'
        self.db = database.DatabaseManager(self.path)
        self.playlist = self.db.create_playlist('Test')

    def tracks(self):
        return self.db.get_playlist_tracks(self.playlist)

    def fill(self):
        for item in 'ABC':
            self.db.add_track_to_playlist(self.playlist,dict(video_id=item))

    def test_foreign_keys_every_connection_and_recommendations(self):
        stats = recommendations.PlayStatsStore(self.path)
        for factory in (lambda:connection(self.path),stats._connect):
            with factory() as conn:
                self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0],1)
                self.assertGreaterEqual(conn.execute('PRAGMA busy_timeout').fetchone()[0],1000)
                self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(),[])
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute('SELECT 1')

    def test_cascade(self):
        self.fill();self.db.delete_playlist(self.playlist)
        self.assertEqual(self.tracks(),[])
        with connection(self.path) as conn:
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_transaction_rollback_and_closed(self):
        with self.assertRaises(RuntimeError):
            with connection(self.path) as conn:
                conn.execute("INSERT INTO playlists(name) VALUES ('Aborted')")
                raise RuntimeError('injected')
        self.assertIsNone(self.db.get_playlist_by_name('Aborted'))
        with self.assertRaises(sqlite3.ProgrammingError):conn.execute('SELECT 1')

    def test_orphan_insert_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.add_track_to_playlist(999,dict(video_id='A'))
        self.assertEqual(self.tracks(),[])

    def test_local_identity_dedup_and_favorites_history(self):
        a,b=({'stream_url':str(Path(self.directory.name)/name),'title':'same'} for name in ['A.mp3','B.mp3'])
        for row in (a,b):
            self.assertTrue(self.db.add_track_to_playlist(self.playlist,row))
            self.assertTrue(self.db.toggle_favorite(row))
            self.db.add_to_history(row)
        self.assertFalse(self.db.add_track_to_playlist(self.playlist,a))
        self.db.add_to_history(a)
        self.assertEqual(len(self.tracks()),2)
        self.assertEqual(len(self.db.get_history()),2)
        self.assertEqual(len(self.db.get_favorites()),2)
        self.assertTrue(self.db.is_favorite(track_id(a)))
        self.assertFalse(self.db.toggle_favorite(a))
        self.assertTrue(self.db.is_favorite(track_id(b)))

    def test_remove_middle_positions(self):
        self.fill(); self.db.remove_track_from_playlist(self.playlist,self.tracks()[1]['id'])
        self.assertEqual([(r['video_id'],r['position']) for r in self.tracks()],[('A',0),('C',1)])

    def test_remove_first_and_last(self):
        self.fill();self.db.remove_track_from_playlist_by_video_id(self.playlist,'A')
        self.assertEqual([(r['video_id'],r['position']) for r in self.tracks()],[('B',0),('C',1)])
        self.db.remove_track_from_playlist(self.playlist,self.tracks()[-1]['id'])
        self.assertEqual([(r['video_id'],r['position']) for r in self.tracks()],[('B',0)])

    def test_reorder_rejects_partial_duplicate_foreign(self):
        self.fill(); rows=self.tracks();ids=[row['id'] for row in rows]
        for invalid in [ids[:2],[ids[0],ids[0],ids[2]],[*ids[:2],999]]:
            self.assertFalse(self.db.reorder_playlist_tracks(self.playlist,invalid))
            self.assertEqual(self.tracks(),rows)
        self.assertTrue(self.db.reorder_playlist_tracks(self.playlist,ids[::-1]))
        self.assertEqual([r['id'] for r in self.tracks()],ids[::-1])
        self.assertEqual([r['position'] for r in self.tracks()],[0,1,2])

    def test_parallel_appends_are_complete(self):
        errors=[]
        def add(i):
            try:self.db.add_track_to_playlist(self.playlist,dict(video_id=str(i)))
            except Exception as exc:errors.append(exc)
        threads=[threading.Thread(target=add,args=(i,)) for i in range(12)]
        for worker in threads:worker.start()
        for worker in threads:worker.join()
        self.assertFalse(errors)
        self.assertEqual([r['position'] for r in self.tracks()],list(range(12)))


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.path=Path(self.directory.name)/'legacy.db'
        # Use the actual previous schema initializer; SQLite was intentionally
        # missing FK enforcement in that version.
        # Self-contained legacy fixture, independent of workstation baseline.
        schema='''CREATE TABLE playlists(id INTEGER PRIMARY KEY,name TEXT UNIQUE,cover_path TEXT,created_at TEXT);
CREATE TABLE playlist_tracks(id INTEGER PRIMARY KEY,playlist_id INTEGER NOT NULL,video_id TEXT NOT NULL,title TEXT,artist TEXT,thumbnail TEXT,duration INTEGER,stream_url TEXT,added_at TEXT,position INTEGER,FOREIGN KEY(playlist_id) REFERENCES playlists(id) ON DELETE CASCADE,UNIQUE(playlist_id,video_id));
CREATE TABLE favorites(id INTEGER PRIMARY KEY,video_id TEXT UNIQUE NOT NULL,title TEXT,artist TEXT,thumbnail TEXT,duration INTEGER,added_at TEXT);
CREATE TABLE history(id INTEGER PRIMARY KEY,query TEXT NOT NULL,video_id TEXT,title TEXT,artist TEXT,thumbnail TEXT,duration INTEGER,played_at TEXT);
INSERT INTO playlists VALUES(1,'Legacy',NULL,'now');
INSERT INTO playlist_tracks VALUES(1,1,'A','A','','',1,'','now',8);
INSERT INTO playlist_tracks VALUES(2,1,'B','B','','',1,'','now',8);
INSERT INTO playlist_tracks VALUES(3,999,'C','C','','',1,'','now',42);
INSERT INTO history VALUES(1,'','','same','','',0,'now');
INSERT INTO history VALUES(2,'','','same','','',0,'now');
INSERT INTO favorites VALUES(1,'/tmp/old.mp3','old','','',0,'now');'''
        conn=sqlite3.connect(self.path)
        try:conn.executescript(schema)
        finally:conn.close()

    def test_backup_orphans_positions_ids_idempotent(self):
        db=database.DatabaseManager(self.path)
        self.assertEqual([r['position'] for r in db.get_playlist_tracks(1)],[0,1])
        with connection(self.path) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM playlist_tracks').fetchone()[0],2)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0],database.DatabaseManager.SCHEMA_VERSION)
        with connection(db.last_backup,transaction=False) as conn:
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM playlist_tracks').fetchone()[0],3)
        self.assertEqual(len({r['track_id'] for r in db.get_history()}),2)
        self.assertTrue(db.is_favorite('local:/tmp/old.mp3'))
        count=len(list(self.path.parent.glob('*.backup-*')))
        database.DatabaseManager(self.path)
        self.assertEqual(len(list(self.path.parent.glob('*.backup-*'))),count)

    def test_migration_failure_rolls_back_schema_and_rows(self):
        class Broken(database.DatabaseManager):
            def _migrate(self,conn):
                super()._migrate(conn)
                raise RuntimeError('injected after schema rebuild')
        with self.assertRaises(RuntimeError):Broken(self.path)
        with connection(self.path,transaction=False) as conn:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0],0)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM playlist_tracks').fetchone()[0],3)
            self.assertNotIn('track_id',[row[1] for row in conn.execute('PRAGMA table_info(favorites)')])
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        database.DatabaseManager(self.path)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name);self.store=MetadataStore(self.root/'metadata.json')

    def audio(self,name):
        path=self.root/(name+'.m4a');path.write_bytes(b'audio')
        self.store.update({name:metadata_row()});return path

    def test_parallel_metadata_threads(self):
        errors=[]
        def update(key):
            try:self.store.update({key:metadata_row()})
            except Exception as exc:errors.append(exc)
        workers=[threading.Thread(target=update,args=(str(i),)) for i in range(20)]
        for worker in workers:worker.start()
        for worker in workers:worker.join()
        self.assertFalse(errors);self.assertEqual(len(self.store.read()),20)

    def test_parallel_metadata_processes(self):
        context=multiprocessing.get_context('spawn')
        workers=[context.Process(target=process_update,args=(str(self.store.path),key)) for key in ('A','B')]
        for worker in workers:worker.start()
        for worker in workers:worker.join(15);self.assertEqual(worker.exitcode,0)
        self.assertEqual(set(self.store.read()),{'A','B'})

    def test_metadata_replace_failure_keeps_old(self):
        self.store.update({'A':metadata_row()});before=self.store.path.read_bytes()
        with patch('utils.config.os.replace',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):self.store.update({'B':metadata_row()})
        self.assertEqual(self.store.path.read_bytes(),before)
        self.assertEqual(list(self.root.glob('.config-*')),[])

    def test_corrupt_metadata_and_invalid_fields_preserved(self):
        self.store.path.write_text('{broken')
        with self.assertRaises(ValueError):self.store.update({'B':metadata_row()})
        self.assertEqual(self.store.path.read_text(),'{broken')
        self.store.path.unlink()
        with self.assertRaises(ValueError):self.store.update({'A':{'title':'x'}})
        self.assertFalse(self.store.path.exists())

    def test_eviction_metadata_write_failure_reconciles_on_retry(self):
        path=self.audio('A')
        with patch('utils.config.os.replace',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):cleanup(self.root,max_files=0,max_bytes=0)
        self.assertFalse(path.exists())
        self.assertIn('A',self.store.read())
        cleanup(self.root,max_files=0,max_bytes=0)
        self.assertEqual(self.store.read(),{})

    def test_readers_observe_complete_json(self):
        self.store.update({'A':metadata_row()});errors=[]
        def reader():
            for _ in range(200):
                try:json.loads(self.store.path.read_text())
                except Exception as exc:errors.append(exc)
        worker=threading.Thread(target=reader);worker.start()
        for i in range(15):self.store.update({str(i):metadata_row()})
        worker.join();self.assertFalse(errors)

    def test_uncommitted_temp_never_replaces_valid_metadata(self):
        self.store.update({'A':metadata_row()})
        (self.root/'.config-abandoned').write_text('{broken')
        self.assertEqual(set(self.store.read()),{'A'})

    def test_pins_exclude_metadata_and_unpin_lru(self):
        a,b=self.audio('A'),self.audio('B');os.utime(a,(1,1))
        lease=pin(a)
        try:cleanup(self.root,max_files=1,max_bytes=999)
        finally:lease.close()
        self.assertTrue(a.exists());self.assertFalse(b.exists());self.assertTrue(self.store.path.exists())
        self.assertEqual(set(self.store.read()),{'A'})
        cleanup(self.root,max_files=0,max_bytes=0)
        self.assertFalse(a.exists());self.assertEqual(self.store.read(),{})

    def test_current_and_next_reference_counts(self):
        a=self.audio('A');first,second=pin(a),pin(a)
        first.close();cleanup(self.root,max_files=0,max_bytes=0);self.assertTrue(a.exists())
        second.close();cleanup(self.root,max_files=0,max_bytes=0);self.assertFalse(a.exists())

    def test_other_process_pin(self):
        a=self.audio('A');context=multiprocessing.get_context('spawn')
        ready,release=context.Event(),context.Event()
        worker=context.Process(target=process_pin,args=(str(a),ready,release));worker.start()
        try:
            self.assertTrue(ready.wait(10));cleanup(self.root,max_files=0,max_bytes=0)
            self.assertTrue(a.exists())
        finally:release.set();worker.join(15)
        self.assertEqual(worker.exitcode,0)
        cleanup(self.root,max_files=0,max_bytes=0);self.assertFalse(a.exists())

    def test_partial_active_not_deleted_and_expired_removed(self):
        directory=self.root/'.download-old';directory.mkdir();(directory/'A.m4a.part').write_bytes(b'part')
        lease=Lease(directory);os.utime(directory,(1,1))
        try:cleanup_partial(self.root,age_s=1);self.assertTrue(directory.exists())
        finally:lease.close()
        cleanup_partial(self.root,age_s=1);self.assertFalse(directory.exists())

    def test_invalid_local_cache_hits_evicted(self):
        for name,kind in [('missing.mp3','missing'),('empty.mp3','empty'),('directory.mp3','dir'),('A.mp3.part','partial')]:
            path=self.root/name
            if kind=='empty':path.touch()
            elif kind=='dir':path.mkdir()
            elif kind=='partial':path.write_bytes(b'partial')
            cache=critical.cache.StreamCache();cache.put(critical.cache.StreamInfo(query='q',url=str(path)))
            self.assertIsNone(cache.get('q'));self.assertEqual(len(cache),0)

    def test_valid_local_cache_hit(self):
        path=self.audio('A');cache=critical.cache.StreamCache()
        info=critical.cache.StreamInfo(query='q',url=str(path));cache.put(info)
        self.assertIs(cache.get('q'),info)

    def test_expired_http_url_not_resurrected(self):
        cache=critical.cache.StreamCache();cache.put(critical.cache.StreamInfo(query='q',url='https://example.com/audio?expire=1'))
        self.assertIsNone(cache.get('q'))

    def test_safe_redirect_rejects_downgrade_and_other_schemes(self):
        from utils.http_client import check_redirect
        self.assertEqual(check_redirect('https://example.com/A','/B'),'https://example.com/B')
        for url in ('http://example.com/B','file:///tmp/source'):
            with self.assertRaises(ValueError):check_redirect('https://example.com/A',url)
        self.assertEqual(check_redirect('http://example.com/A','https://example.com/B'),'https://example.com/B')

    def test_tls_configuration_not_disabled(self):
        source=(ROOT/'services/streamer.py').read_text()
        options=critical.source_definitions('services/streamer.py',{'_get_ydl_opts'},dict(_TEMP_DIR=self.root))
        self.assertFalse(options._get_ydl_opts().get('nocheckcertificate',False))
        import re
        for path in ROOT.rglob('*.py'):
            if 'tests' not in path.parts and '.venv' not in path.parts:
                self.assertIsNone(re.search(r'verify\s*=\s*False|nocheckcertificate["\x27]?\s*:\s*True',path.read_text()),str(path))


class ResponseTests(unittest.TestCase):
    def test_lyrics_generations_reject_old_success_error(self):
        module=critical.source_definitions('integrations/lyrics_manager.py',{'LyricsManager'},dict(critical.base,QThread=critical.Object,Optional=object))
        manager=module.LyricsManager();manager._generation=2;manager._track_id='local:B'
        manager._accept_result(2,'local:B',{'text':'B'})
        manager._accept_result(1,'local:A',{'text':'A'})
        manager._accept_error(1,'local:A','old error')
        manager._accept_result(2,'local:A',{'text':'wrong identity'})
        self.assertEqual(manager.lyrics_loaded.events,[({'text':'B'},)])
        self.assertEqual(manager.lyrics_failed.events,[])
        manager.clear();manager._accept_result(2,'local:B',{'text':'after clear'})
        self.assertEqual(len(manager.lyrics_loaded.events),1)

    def test_album_and_artist_independent_generations(self):
        window=critical.ui.MainWindow.__new__(critical.ui.MainWindow)
        results=[]
        window._album_generation=2;window._artist_generation=7
        window._on_album_fetch_completed=lambda data:results.append(('album',data))
        window._on_artist_fetch_completed=lambda data:results.append(('artist',data))
        window._accept_album_result(2,{'title':'B'});window._accept_artist_result(7,{'name':'D'})
        window._accept_album_result(1,{'title':'A'});window._accept_album_result(1,{})
        window._accept_artist_result(6,{'name':'C'});window._accept_artist_result(6,{})
        self.assertEqual(results,[('album',{'title':'B'}),('artist',{'name':'D'})])

    def test_cover_generation_handles_empty_and_repeated_url(self):
        window=critical.ui.MainWindow.__new__(critical.ui.MainWindow);results=[]
        window._cover_generation=2;window._update_album_art=lambda image,url:results.append((image,url))
        window._accept_cover_result(1,'A','same');self.assertEqual(results,[])
        window._accept_cover_result(2,'B','same');self.assertEqual(results,[('B','same')])
        window._cover_generation=3;window._accept_cover_result(2,'late','same')
        self.assertEqual(results,[('B','same')])

    def test_cover_loader_callbacks_empty_and_same_url(self):
        window=critical.ui.MainWindow.__new__(critical.ui.MainWindow)
        results=[];workers=[]
        class Image(critical.Object):
            loaded=critical.Signal()
            def __init__(self,url):super().__init__();self.url=url
        window._update_album_art=lambda image,url='':results.append((image,url))
        with patch.multiple(critical.ui,ImageLoader=Image,QPixmap=lambda:'empty',
                _stop_download_threads=lambda *args:True,
                _start_download_thread=lambda host,worker:workers.append(worker),create=True):
            window._load_bottom_cover('A')
            window._load_bottom_cover('')
            workers[0].loaded.emit('late A')
            self.assertEqual(results,[('empty','')])
            window._load_bottom_cover('same');old=workers[-1]
            window._load_bottom_cover('same');new=workers[-1]
            new.loaded.emit('B');old.loaded.emit('old same URL')
            self.assertEqual(results,[('empty',''),('B','same')])

    def test_playlist_entry_points_keep_id_and_source(self):
        window=critical.ui.MainWindow.__new__(critical.ui.MainWindow)
        captured=[]
        window._user_playlist_manager=types.SimpleNamespace(add_track_to_playlist=lambda playlist,data:captured.append((playlist,data)) or True)
        window._append_log=lambda text:None
        row=dict(video_id='',track_id='local:/tmp/song.mp3',stream_url='/tmp/song.mp3',title='Song')
        window._add_fav_to_playlist(1,row);window._add_history_to_playlist(2,row)
        window._add_track_to_playlist(3,types.SimpleNamespace(video_id='A',title='A',artists=['artist'],thumbnail=''))
        self.assertEqual([data.get('track_id') for _,data in captured],['local:/tmp/song.mp3','local:/tmp/song.mp3','youtube:A'])
        self.assertEqual(captured[0][1]['stream_url'],'/tmp/song.mp3')
        self.assertEqual(captured[1][1]['stream_url'],'/tmp/song.mp3')

    def test_source_recovery_and_url_namespaces(self):
        from utils.track_identity import playable_source
        self.assertEqual(playable_source({'track_id':'local:/tmp/A.mp3'}),'/tmp/A.mp3')
        self.assertEqual(playable_source({'track_id':'url:https://example.com/music'}),'https://example.com/music')
        self.assertEqual(track_id({'url':'HTTPS://EXAMPLE.COM:443/music#section'}),'url:https://example.com/music')
        self.assertEqual(track_id({'stream_url':'/tmp/folder/../A.mp3'}),track_id({'stream_url':'/tmp/A.mp3'}))
        self.assertNotEqual(track_id({'video_id':'A'}),track_id({'query':'A'}))
        metadata=critical.ui.MainWindow._metadata_from_data(dict(track_id='query:Artist song',title='Song',artist='Artist'))
        self.assertEqual(metadata.track_id,'query:Artist song')

    def test_queue_canonical_identity(self):
        queue=critical.ui.PlaylistManager()
        a=critical.ui.TrackMetadata('same','','','/tmp/a.mp3','')
        b=critical.ui.TrackMetadata('same','','','/tmp/b.mp3','')
        queue.add_track(a);queue.add_track(b);queue.add_track(a)
        self.assertEqual(len(queue.items),2)
        self.assertEqual(queue._track_key(a),'local:/tmp/a.mp3')

    def test_lrc_offset_repeated_stamps_same_times_headers_and_seek(self):
        lyrics=providers.parse_lrc('[ar:Artist]\n[offset:+250]\n[00:01.00][00:03.00]one\n[00:01.00]two')
        self.assertEqual(lyrics.to_dict()['offset_ms'],250)
        self.assertEqual([(line.time_ms,line.text) for line in lyrics.lines],[(1000,'one'),(1000,'two'),(3000,'one')])
        self.assertEqual(lyrics.line_index_at(749),-1)
        self.assertEqual(lyrics.line_at(750),(1,'two'))
        self.assertEqual(lyrics.line_at(2750),(2,'one'))
        self.assertEqual(lyrics.line_at(750),(1,'two'))
        self.assertNotIn('ar:',lyrics.plain_text)
        plain=providers.parse_lrc('[ti:Title]\nhello');self.assertEqual(plain.plain_text,'hello')

    def test_lrclib_ranking_duration_and_version(self):
        rows=[dict(trackName='Song (Live)',artistName='Artist',duration=120),dict(trackName='Song',artistName='Artist',duration=320),dict(trackName='Song',artistName='Artist',duration=120)]
        self.assertIs(providers.select_lrclib_result(rows,'Song','Artist',120),rows[2])
        self.assertIs(providers.select_lrclib_result(rows,'Song (Live)','Artist',120),rows[0])
        self.assertIsNone(providers.select_lrclib_result(rows,'Song Remix','Artist',120))


class DownloadHandoffTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name)
        import utils.audio_cache as audio_cache
        audio_cache.register_root(self.root)
        self.addCleanup(audio_cache._roots.discard,self.root.resolve())
        namespace=dict(StreamInfo=critical.cache.StreamInfo,Path=Path,time=time,os=os,shutil=shutil,
            tempfile=tempfile,MetadataStore=MetadataStore,cleanup=cleanup,cleanup_partial=cleanup_partial,
            Lease=Lease,cache_gate=audio_cache.cache_gate,valid_audio=audio_cache.valid_audio,
            logger=critical.logging.getLogger('stage2'),_AUDIO_CACHE_DIR=self.root,
            _METADATA_FILE=self.root/'metadata.json',_MAX_AUDIO_CACHE_FILES=0,
            _MAX_AUDIO_CACHE_SIZE_GB=1,_TEMP_DIR=self.root,
            _URL_RE=__import__('re').compile(r'^https?://'),_YTSEARCH_RE=__import__('re').compile(r'^ytsearch'))
        names={'extract_stream','_get_ydl_opts','prepare_query','_unwrap_search_result','_cleanup_temp_files',
               '_cleanup_audio_cache','_get_cached_audio_path','_get_track_metadata','_load_metadata','_save_track_metadata'}
        self.extractor=critical.source_definitions('services/streamer.py',names,namespace)
        owner=self
        class FakeYDL:
            def __init__(self,opts):self.opts=opts
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def extract_info(self,target,download):
                destination=Path(self.opts['outtmpl'].replace('%(id)s','A1234567890').replace('%(ext)s','m4a'))
                partial=destination.with_suffix('.m4a.part');partial.write_bytes(b'part')
                cleanup_partial(owner.root,age_s=-1)
                owner.assertTrue(partial.exists())
                destination.write_bytes(b'complete audio')
                partial.unlink()
                return dict(id='A1234567890',ext='m4a',title='Track',artist='Artist',duration=123)
        self.fake=types.SimpleNamespace(YoutubeDL=FakeYDL)

    def test_atomic_download_pinned_until_engine_handoff_and_clear(self):
        with patch.dict(sys.modules,yt_dlp=self.fake):info=self.extractor.extract_stream('https://youtu.be/A1234567890')
        path=Path(info.url);self.assertEqual(path.read_bytes(),b'complete audio')
        cleanup(self.root,max_files=0,max_bytes=0);self.assertTrue(path.exists())
        engine=critical.eng.AudioEngine();engine.play_stream(info)
        info.cache_lease.close()
        cleanup(self.root,max_files=0,max_bytes=0);self.assertTrue(path.exists())
        engine.clear_source()
        cleanup(self.root,max_files=0,max_bytes=0);self.assertFalse(path.exists())
        self.assertFalse(list(self.root.glob('.download-*')))

    def test_cleanup_cannot_remove_download_before_lease_is_acquired(self):
        cleanup_started = threading.Event()
        cleanup_finished = threading.Event()
        threads = []
        real_lease = self.extractor.Lease

        def cleanup_during_acquire():
            cleanup_started.set()
            cleanup_partial(self.root, age_s=-1)
            cleanup_finished.set()

        def acquire(path):
            if Path(path).name.startswith('.download-'):
                thread = threading.Thread(target=cleanup_during_acquire)
                threads.append(thread)
                thread.start()
                self.assertTrue(cleanup_started.wait(5))
                # An unprotected directory would be removed here. A protected
                # creator lets cleanup proceed only after the lease exists.
                cleanup_finished.wait(.1)
            return real_lease(path)

        try:
            with patch.dict(sys.modules, {'yt_dlp': self.fake}), patch.object(self.extractor, 'Lease', acquire):
                info = self.extractor.extract_stream('search for a track')
            self.addCleanup(info.cache_lease.close)
            self.assertEqual(Path(info.url).read_bytes(), b'complete audio')
        finally:
            for thread in threads:
                thread.join(5)
                self.assertFalse(thread.is_alive())
        self.assertTrue(cleanup_finished.is_set())

    def test_same_track_two_tasks_publish_complete_file(self):
        results=[];errors=[]
        def run():
            try:results.append(self.extractor.extract_stream('search for a track'))
            except Exception as exc:errors.append(exc)
        # No real downloader/network; both real filesystem publication paths race.
        with patch.dict(sys.modules,yt_dlp=self.fake):
            workers=[threading.Thread(target=run) for _ in range(2)]
            for worker in workers:worker.start()
            for worker in workers:worker.join(10)
        self.assertFalse(errors);self.assertEqual(len(results),2)
        self.assertEqual(results[0].url,results[1].url)
        self.assertEqual(Path(results[0].url).read_bytes(),b'complete audio')
        for info in results:info.cache_lease.close()
        cleanup(self.root,max_files=0,max_bytes=0)
        self.assertEqual(MetadataStore(self.root/'metadata.json').read(),{})

    def test_direct_local_cache_source_engine_is_pinned(self):
        path=self.root/'A.m4a';path.write_bytes(b'audio')
        engine=critical.eng.AudioEngine()
        engine.play_stream(critical.cache.StreamInfo(query=str(path),url=str(path)))
        cleanup(self.root,max_files=0,max_bytes=0);self.assertTrue(path.exists())
        engine.cleanup();cleanup(self.root,max_files=0,max_bytes=0)
        self.assertFalse(path.exists())

    def test_invalid_cache_starts_resolve_valid_hit_does_not(self):
        path=self.root/'A.m4a';path.write_bytes(b'audio')
        cache=critical.cache.StreamCache();cache.put(critical.cache.StreamInfo(query='A',url=str(path)))
        streamer=critical.streamer.Streamer(cache=cache)
        streamer.resolve('A');self.assertEqual(len(streamer.resolved.events),1)
        self.assertFalse(streamer._pool.tasks)
        streamer.cancel_current_resolve();path.unlink()
        streamer.resolve('A');self.assertEqual(len(streamer._pool.tasks),1)
        streamer.shutdown(0)

    def test_cancelled_download_task_releases_result_lease(self):
        path=self.root/'A.m4a';path.write_bytes(b'audio')
        task=critical.streamer._ResolveTask('A',1,critical.streamer._Bridge())
        def resolve(query):
            result=critical.cache.StreamInfo(query=query,url=str(path),cache_lease=pin(path))
            task.cancel()
            return result
        with patch.object(critical.streamer,'extract_stream',resolve,create=True):task.run()
        cleanup(self.root,max_files=0,max_bytes=0);self.assertFalse(path.exists())
        self.assertEqual(task.bridge.ok.events,[])

    def test_certificate_failure_has_diagnostic(self):
        from utils.network_errors import describe_network_error
        import ssl
        error=ssl.SSLCertVerificationError('certificate verify failed')
        self.assertIn('TLS',describe_network_error(error))
        self.assertNotEqual(describe_network_error(error),'трек не найден')

    def test_external_url_identity_not_youtube_or_collision(self):
        with patch.dict(sys.modules,yt_dlp=self.fake):
            a=self.extractor.extract_stream('https://one.example/audio')
            b=self.extractor.extract_stream('https://two.example/audio')
        self.assertEqual(a.video_id,'');self.assertTrue(a.track_id.startswith('url:'))
        self.assertNotEqual(a.url,b.url)
        a.cache_lease.close();b.cache_lease.close()

    def test_negative_offset_and_widget_binary_sync(self):
        negative=providers.parse_lrc('[offset:-250]\n[00:01.00]one')
        self.assertEqual(negative.line_index_at(1249),-1)
        self.assertEqual(negative.line_index_at(1250),0)
        widget_module=critical.source_definitions('ui/lyrics_widget.py',{'LyricsWidget'},dict(critical.base,QWidget=critical.Object))
        widget=widget_module.LyricsWidget.__new__(widget_module.LyricsWidget)
        widget._current_lyrics_data=negative.to_dict();widget._lyric_times=(1000,);widget._current_line_index=-1
        applied=[];widget._update_active_line=lambda index:applied.append(index)
        widget.update_current_line(1500);widget.update_current_line(1250);widget.update_current_line(1249)
        self.assertEqual(applied,[0,0])

if __name__=='__main__':unittest.main()
