"""Lyrics regressions: real Qt offscreen, temporary files, fake providers/HTTP."""
import sys
import threading
import tempfile
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import QObject, QCoreApplication, QEvent, pyqtSignal
from PyQt6.QtWidgets import QApplication
from PyQt6.sip import delete, isdeleted

import test_critical_scenarios as c
import integrations.lyrics_manager as lm
from integrations.lyrics_providers import (
    Lyrics, LyricsLine, LyricsProviderChain, LrclibProvider, SyncedLyricsProvider,
    GeniusProvider, EmbeddedTagProvider, parse_lrc, select_lrclib_result,
)
from ui.lyrics_widget import LyricsWidget


def events():
    QApplication.instance().processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])


class FakeFetcher(QObject):
    lyrics_found = pyqtSignal(dict)
    error_occurred = pyqtSignal(str)
    finished = pyqtSignal()
    instances = []
    def __init__(self, title, artist, token=None, parent=None, **hints):
        super().__init__(parent)
        self.title, self.artist, self.hints = title, artist, hints
        self.running = False
        self.cancelled = False
        self.instances.append(self)
    def start(self):
        self.running = True
    def stop(self):
        self.cancelled = True
    def isRunning(self):
        return self.running
    def finish(self, result):
        self.lyrics_found.emit(result)
        self.running = False
        self.finished.emit()


class LifecycleCacheTests(QtCase):
    def setUp(self):
        FakeFetcher.instances = []
        self.patch = patch.object(lm, 'LyricsFetcher', FakeFetcher)
        self.patch.start()
        self.manager = lm.LyricsManager()
        self.loaded, self.failed = [], []
        self.manager.lyrics_loaded.connect(self.loaded.append)
        self.manager.lyrics_failed.connect(self.failed.append)
    def tearDown(self):
        self.manager.clear()
        for worker in FakeFetcher.instances:
            if not isdeleted(worker):
                worker.running = False
                worker.finished.emit()
        events()
        self.patch.stop()
        delete(self.manager)
    def request(self, identity, title='Song', artist='Artist', **hints):
        self.manager.fetch_lyrics(title, artist, track_id=identity, **hints)
        return self.manager._current_fetcher

    def test_b_returns_before_a_and_b_remains(self):
        a = self.request('youtube:A'); b = self.request('youtube:B')
        b.finish({'type':'plain', 'text':'B'}); events()
        a.finish({'type':'plain', 'text':'A'}); events()
        self.assertEqual(self.loaded, [{'type':'plain', 'text':'B'}])
        self.assertTrue(isdeleted(a)); self.assertTrue(isdeleted(b))

    def test_queued_success_and_error_invalidated_by_clear(self):
        a = self.request('youtube:A')
        a.lyrics_found.emit({'type':'plain', 'text':'old'})
        a.error_occurred.emit('old error')
        self.manager.clear(); events()
        self.assertEqual(self.loaded, []); self.assertEqual(self.failed, [])

    def test_wrong_identity_rejected_even_with_current_generation(self):
        self.request('youtube:B')
        self.manager._accept_result(self.manager._generation, 'youtube:A', {'type':'plain', 'text':'A'})
        self.assertEqual(self.loaded, [])

    def test_same_track_and_a_b_a_reuse_positive_cache(self):
        a = self.request('youtube:A'); a.finish({'type':'plain', 'text':'A'}); events()
        self.assertIsNone(self.request('youtube:A'))
        b = self.request('youtube:B'); b.finish({'type':'plain', 'text':'B'}); events()
        self.assertIsNone(self.request('youtube:A'))
        self.assertEqual(len(FakeFetcher.instances), 2)
        self.assertEqual(self.loaded[-1]['text'], 'A')

    def test_metadata_artist_version_and_duration_are_separate_cache_keys(self):
        a = self.request('youtube:A', duration_seconds=120); a.finish({'type':'plain', 'text':'A'}); events()
        for hints in ({'artist':'Other'}, {'title':'Song (Live)'}, {'duration_seconds':180}, {'album':'Other'}):
            worker = self.request('youtube:A', **hints)
            self.assertIsNotNone(worker)
            worker.finish({'type':'plain', 'text':str(hints)}); events()

    def test_cache_ttl_limit_and_no_sliding_expiry(self):
        now = [0.0]; self.manager._clock = lambda: now[0]; self.manager._cache_limit = 2
        a = self.request('A'); a.finish({'type':'plain','text':'A'}); events()
        now[0] = 3500; self.assertIsNone(self.request('A'))
        now[0] = 3601; self.assertIsNotNone(self.request('A'))
        for key in ('B','C'):
            worker = self.request(key); worker.finish({'type':'plain','text':key}); events()
        self.assertLessEqual(len(self.manager._cache), 2)

    def test_error_not_found_and_empty_are_not_negative_cached(self):
        for result in ({'type':'error', 'message':'offline'}, {'type':'not_found'}):
            worker = self.request('A'); worker.finish(result); events()
            self.assertIsNotNone(self.request('A'))

    def test_local_change_invalidates_positive_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'song.mp3'; path.write_bytes(b'old')
            worker = self.request('local:'+str(path), file_path=path)
            worker.finish({'type':'plain','text':'old'}); events()
            self.assertIsNone(self.request('local:'+str(path), file_path=path))
            path.write_bytes(b'new tags and size')
            self.assertIsNotNone(self.request('local:'+str(path), file_path=path))
            path.unlink()
            self.assertIsNotNone(self.request('local:'+str(path), file_path=path))

    def test_cache_isolation_from_view_mutation_and_token_change(self):
        worker = self.request('A'); worker.finish({'type':'synced','lines':[(1000,'A')]}); events()
        self.loaded[-1]['lines'].append((2000,'mutated'))
        self.request('A'); self.assertEqual(self.loaded[-1]['lines'], [(1000,'A')])
        self.manager.set_genius_token('fake-test-token')
        self.assertIsNotNone(self.request('A'))


class ParserTests(unittest.TestCase):
    def test_fraction_variants_multiple_and_stable_sort_duplicates(self):
        result = parse_lrc('[00:20]last\n[00:12.34][00:12.340]repeat\n[00:12.340]second\n[00:05]first')
        self.assertEqual([(x.time_ms,x.text) for x in result.lines],
                         [(5000,'first'),(12340,'repeat'),(12340,'repeat'),(12340,'second'),(20000,'last')])
        self.assertEqual(result.line_at(12340), (3,'second'))

    def test_bom_headers_unicode_and_bad_line_do_not_break_valid_lines(self):
        result = parse_lrc('\ufeff[offset:+500]\n[ti:Title]\n[ar:Artist]\n[00:99]bad\n[00:01.000]Привет 世界\n[broken]text')
        self.assertEqual(result.offset_ms, 500)
        self.assertEqual([(x.time_ms,x.text) for x in result.lines], [(1000,'Привет 世界')])
        self.assertEqual(result.line_index_at(500), 0)

    def test_negative_offset_and_bad_offset(self):
        result = parse_lrc('[offset:-250]\n[00:01]one\n[offset:bad]')
        self.assertEqual(result.line_index_at(1249), -1)
        self.assertEqual(result.line_index_at(1250), 0)
        self.assertGreaterEqual(result.lines[0].time_ms, 0)

    def test_empty_headers_only_plain_and_long_text(self):
        for text in ('', ' \n ', '[ar:Artist]\n[ti:Title]'):
            self.assertTrue(parse_lrc(text).is_empty)
        self.assertEqual(parse_lrc('[ar:Artist]\nhello').kind, 'plain')
        self.assertEqual(parse_lrc('[00:01]'+'x'*50000).lines[0].text, 'x'*50000)

    def test_large_timeline_forward_backward_restart(self):
        result = Lyrics(kind='synced', lines=[LyricsLine(i*1000, str(i)) for i in reversed(range(3000))])
        self.assertEqual(result.line_index_at(2500000), 2500)
        self.assertEqual(result.line_index_at(3000), 3)
        self.assertEqual(result.line_index_at(0), 0)


class WidgetSyncTests(QtCase):
    def setUp(self):
        self.widget = LyricsWidget()
    def tearDown(self):
        delete(self.widget); events()
    def load(self, offset=0):
        self.widget.set_lyrics({'type':'synced','lines':[(1000,'one'),(3000,'two'),(5000,'three')], 'offset_ms':offset})

    def test_seek_forward_backward_before_first_and_restart(self):
        self.load()
        for position, expected in ((5000,2),(3000,1),(0,-1),(1000,0)):
            self.widget.update_current_line(position)
            self.assertEqual(self.widget._current_line_index, expected)

    def test_position_tick_with_same_line_does_not_scroll_again(self):
        self.load()
        with patch.object(self.widget,'_scroll_to_line') as scroll:
            self.widget.update_current_line(3000)
            for pos in (3001,3500,3999): self.widget.update_current_line(pos)
            self.assertEqual(scroll.call_count,1)

    def test_loading_and_not_found_reset_synced_data(self):
        self.load(); self.widget.update_current_line(5000)
        self.widget.show_loading(); self.widget.update_current_line(5000)
        self.assertEqual(self.widget._current_line_index,-1)
        self.assertEqual(self.widget._current_lyrics_data,{})
        self.widget.show_no_lyrics(); self.assertEqual(self.widget._current_lyrics_data['type'],'not_found')

    def test_plain_is_not_reparsed_or_highlighted_and_html_is_literal(self):
        text = '[00:01]plain contract\n<b>lyrics</b>'
        self.widget.set_lyrics({'type':'plain','text':text})
        self.widget.update_current_line(1000)
        self.assertEqual(self.widget._current_lyrics_data['type'],'plain')
        self.assertEqual(self.widget._current_line_index,-1)
        self.assertEqual(self.widget._line_labels[0].text(),text)
        from PyQt6.QtCore import Qt
        self.assertEqual(self.widget._line_labels[0].textFormat(),Qt.TextFormat.PlainText)

    def test_error_and_not_found_are_distinct(self):
        self.widget.set_lyrics({'type':'error','message':'offline'})
        error = self.widget._placeholder.text()
        self.widget.set_lyrics({'type':'not_found'})
        self.assertNotEqual(error,self.widget._placeholder.text())

    def test_offset_highlight_and_click_seek_use_same_timeline(self):
        self.load(offset=1500)
        self.widget.update_current_line(0)
        self.assertEqual(self.widget._current_line_index,0)
        self.assertEqual(self.widget._line_labels[0]._time_ms,0)
        self.assertEqual(self.widget._line_labels[1]._time_ms,1500)


class ChainTests(unittest.TestCase):
    def provider(self, name, result=None, error=None):
        def fetch(*args, **kwargs):
            if error: raise error
            return result
        return types.SimpleNamespace(name=name, available=lambda:True, fetch=fetch)
    def test_error_then_next_provider_including_certificate_error(self):
        bad=self.provider('bad',error=RuntimeError('certificate verify failed'))
        good=self.provider('good',Lyrics(kind='plain',plain_text='good'))
        result=LyricsProviderChain([bad,good]).fetch('Song','Artist')
        self.assertEqual(result.plain_text,'good')
    def test_plain_retained_but_synced_preferred(self):
        plain=self.provider('plain',Lyrics(kind='plain',plain_text='plain'))
        synced=self.provider('synced',parse_lrc('[00:01]synced'))
        self.assertEqual(LyricsProviderChain([plain,synced]).fetch('Song','Artist').kind,'synced')
        self.assertEqual(LyricsProviderChain([plain,synced],prefer_synced=False).fetch('Song','Artist').kind,'plain')
    def test_all_errors_vs_all_misses(self):
        self.assertEqual(LyricsProviderChain([self.provider('bad',error=TimeoutError())]).fetch('S','A').to_dict()['type'],'error')
        self.assertEqual(LyricsProviderChain([self.provider('miss')]).fetch('S','A').to_dict()['type'],'not_found')
    def test_empty_and_invalid_provider_result_continue(self):
        good=self.provider('good',Lyrics(kind='plain',plain_text='ok'))
        for result in (Lyrics(kind='plain',plain_text=' \n'), {'bad':'shape'}):
            self.assertEqual(LyricsProviderChain([self.provider('bad',result),good]).fetch('S','A').plain_text,'ok')
    def test_cancel_stops_next_provider(self):
        calls=[]
        provider=self.provider('next',Lyrics(kind='plain',plain_text='wrong'))
        provider.fetch=lambda *args,**kwargs:calls.append('fetch')
        self.assertTrue(LyricsProviderChain([provider]).fetch('S','A',is_cancelled=lambda:True).is_empty)
        self.assertEqual(calls,[])


class ProviderBoundaryTests(unittest.TestCase):
    def http(self, replies, calls):
        @contextmanager
        def get(url, **kwargs):
            calls.append(url)
            reply = replies.pop(0)
            if isinstance(reply, Exception): raise reply
            status, body = reply
            yield types.SimpleNamespace(status_code=status, json=lambda:body,
                content=body.encode() if isinstance(body,str) else b'', headers={})
        return get
    def test_lrclib_get_and_search_reject_other_artist_version_duration(self):
        bad = {'trackName':'Song','artistName':'Other','duration':120,'syncedLyrics':'[00:01]wrong'}
        good = {'trackName':'Song','artistName':'Artist','duration':120,'syncedLyrics':'[00:01]right'}
        calls=[]
        with patch('utils.http_client.http_get',self.http([(200,bad),(200,[bad,good])],calls)):
            result=LrclibProvider().fetch('Song','Artist',duration_seconds=120)
        self.assertEqual(result.lines[0].text,'right'); self.assertEqual(len(calls),2)
        for row in (dict(good,trackName='Song (Live)'), dict(good,trackName='Song Radio Edit'),
                    dict(good,duration=300), dict(good,duration=float('nan'))):
            self.assertIsNone(select_lrclib_result([row],'Song','Artist',120))
    def test_lrclib_plain_empty_malformed_and_transient_error(self):
        row={'trackName':'Song','artistName':'Artist','plainLyrics':'plain'}
        with patch('utils.http_client.http_get',self.http([(200,row)],[])):
            self.assertEqual(LrclibProvider().fetch('Song','Artist').kind,'plain')
        with patch('utils.http_client.http_get',self.http([(200,dict(row,plainLyrics=' ')),(200,[])],[])):
            self.assertIsNone(LrclibProvider().fetch('Song','Artist'))
        for replies in ([(500,{}),(429,{})], [TimeoutError('timeout'),TimeoutError('timeout')],
                        [(200,'bad shape'),(200,'bad shape')]):
            with patch('utils.http_client.http_get',self.http(replies,[])), self.assertRaises(RuntimeError):
                LrclibProvider().fetch('Song','Artist')
    def test_lrclib_404_is_miss_and_responses_closed(self):
        closed=[]
        @contextmanager
        def get(*args,**kwargs):
            try: yield types.SimpleNamespace(status_code=404)
            finally: closed.append(True)
        with patch('utils.http_client.http_get',get):
            self.assertIsNone(LrclibProvider().fetch('Song','Artist'))
        self.assertEqual(len(closed),2)
    def test_syncedlyrics_installed_signature_supported_without_network(self):
        import inspect
        import syncedlyrics
        self.assertIn('allow_plain_format',inspect.signature(syncedlyrics.search).parameters)
        calls=[]
        def search(query,allow_plain_format=False):
            calls.append((query,allow_plain_format)); return '[00:01]line'
        with patch.object(syncedlyrics,'search',search):
            self.assertTrue(SyncedLyricsProvider().fetch('Song','Artist').is_synced)
        self.assertEqual(calls,[('Song Artist',True)])
    def test_syncedlyrics_old_api_plain_invalid_and_failure(self):
        def legacy(query,plain_only=True):
            self.assertFalse(plain_only); return 'plain'
        with patch.dict(sys.modules,{'syncedlyrics':types.SimpleNamespace(search=legacy)}):
            self.assertEqual(SyncedLyricsProvider().fetch('S','A').kind,'plain')
        for reply in (' ', {'invalid':'shape'}):
            def search(query): return reply
            with patch.dict(sys.modules,{'syncedlyrics':types.SimpleNamespace(search=search)}):
                if isinstance(reply,dict):
                    with self.assertRaises(ValueError): SyncedLyricsProvider().fetch('S','A')
                else: self.assertIsNone(SyncedLyricsProvider().fetch('S','A'))
    def test_genius_skips_first_wrong_hit_and_returns_plain(self):
        hits=[{'result':{'title':'Song','primary_artist':{'name':'Other'},'url':'https://genius.com/wrong'}},
              {'result':{'title':'Song','primary_artist':{'name':'Artist'},'url':'https://genius.com/right'}}]
        calls=[]
        with patch('utils.http_client.http_get',self.http([(200,{'response':{'hits':hits}}),
             (200,"<div data-lyrics-container='true'>Привет<br/>World</div>")],calls)):
            result=GeniusProvider('fake').fetch('Song','Artist')
        self.assertEqual(result.kind,'plain'); self.assertIn('Привет',result.plain_text)
        self.assertEqual(calls[-1],'https://genius.com/right')
    def test_genius_error_and_layout_miss_isolated(self):
        with patch('utils.http_client.http_get',self.http([(401,{})],[])),self.assertRaises(RuntimeError):
            GeniusProvider('fake').fetch('S','A')
        hits=[{'result':{'title':'S','primary_artist':{'name':'A'},'url':'https://genius.com/song'}}]
        with patch('utils.http_client.http_get',self.http([(200,{'response':{'hits':hits}}),(200,'<html>no lyrics</html>')],[])):
            self.assertIsNone(GeniusProvider('fake').fetch('S','A'))
    def test_id3_sylt_milliseconds_frame_count_and_uslt_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'song.mp3'; path.write_bytes(b'fake')
            for format,expected in ((2,'synced'),(1,'plain')):
                tags=types.SimpleNamespace(getall=lambda name:[types.SimpleNamespace(format=format,text=[('line',1000)])]
                    if name=='SYLT' else [types.SimpleNamespace(text='plain')])
                audio=types.SimpleNamespace(tags=tags)
                with patch('mutagen.File',return_value=audio):
                    result=EmbeddedTagProvider().fetch('S','A',file_path=path)
                self.assertEqual(result.kind,expected)
    def test_corrupt_local_id3_failure_does_not_stop_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'broken.flac'; path.write_bytes(b'corrupt')
            next_provider=types.SimpleNamespace(name='next',available=lambda:True,
                fetch=lambda *args,**kwargs:Lyrics(kind='plain',plain_text='fallback'))
            chain=LyricsProviderChain([EmbeddedTagProvider(),next_provider])
            self.assertEqual(chain.fetch('S','A',file_path=path).plain_text,'fallback')
    def test_local_tags_without_metadata_still_work(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'local.mp3'; path.write_bytes(b'fake')
            audio=types.SimpleNamespace(tags=types.SimpleNamespace(getall=lambda name:
                [types.SimpleNamespace(text='embedded')] if name=='USLT' else []))
            with patch('mutagen.File',return_value=audio):
                result=LyricsProviderChain([EmbeddedTagProvider()]).fetch('','',file_path=path)
            self.assertEqual(result.plain_text,'embedded')


class TransportIntegrationTests(QtCase):
    def test_mainwindow_uses_signal_position_not_raw_backend_on_seek_pause_resume(self):
        w=c.ui.MainWindow.__new__(c.ui.MainWindow); widget=LyricsWidget()
        w._lyrics_widget=widget; w._current_lyrics_data={'type':'synced'}
        widget.set_lyrics({'type':'synced','lines':[(1000,'one'),(3000,'two'),(5000,'three')]})
        w._pending_playback=False; w._seeking=False
        w._player_bar=types.SimpleNamespace(progress_slider=types.SimpleNamespace(isSliderDown=lambda:False,setValue=lambda value:None))
        w._engine=types.SimpleNamespace(position=lambda:99999)
        w._on_position(5000); self.assertEqual(widget._current_line_index,2)
        w._on_position(1000); self.assertEqual(widget._current_line_index,0)
        for _ in range(3): w._update_lyrics_sync()  # paused, no new position signal
        self.assertEqual(widget._current_line_index,0)
        w._on_position(3000); self.assertEqual(widget._current_line_index,1)
        w._pending_playback=True; w._on_position(5000)
        self.assertEqual(widget._current_line_index,1)
        delete(widget)
    def test_lyrics_click_uses_existing_seek_guard(self):
        w=c.ui.MainWindow.__new__(c.ui.MainWindow); seeks=[]
        w._engine=types.SimpleNamespace(has_source=lambda:True,seek_ms=seeks.append)
        w._append_log=lambda message:None
        w._pending_playback=True; w._on_lyrics_line_clicked(1000)
        self.assertEqual(seeks,[])
        w._pending_playback=False; w._on_lyrics_line_clicked(1000)
        self.assertEqual(seeks,[1000])
    def test_result_arrival_immediately_highlights_latest_position(self):
        w=c.ui.MainWindow.__new__(c.ui.MainWindow); widget=LyricsWidget()
        w._lyrics_widget=widget; w._lyrics_position_ms=5000; w._append_log=lambda message:None
        w._on_lyrics_loaded({'type':'synced','lines':[(1000,'one'),(3000,'two')]})
        self.assertEqual(widget._current_line_index,1)
        delete(widget)


class NativeWorkerTests(QtCase):
    def test_worker_result_is_delivered_in_gui_thread_and_deleted_on_finish(self):
        gate=threading.Event(); started=threading.Event(); threads=[]
        class Chain:
            def __init__(self,**kwargs): pass
            def fetch(self,*args,**kwargs):
                threads.append(threading.get_ident()); started.set(); gate.wait(2)
                return parse_lrc('[00:01]native result')
        manager=lm.LyricsManager(); received=[]
        manager.lyrics_loaded.connect(lambda data:received.append((data,threading.get_ident())))
        with patch.object(lm,'LyricsProviderChain',Chain):
            manager.fetch_lyrics('Song','Artist',track_id='youtube:A')
            worker=manager._current_fetcher
            self.assertTrue(started.wait(1)); gate.set(); self.assertTrue(worker.wait(1000))
            self.assertEqual(received,[]); events()
        self.assertNotEqual(threads[0],threading.get_ident())
        self.assertEqual(received[0][1],threading.get_ident())
        self.assertIsNone(manager._current_fetcher); self.assertTrue(isdeleted(worker))
        delete(manager)
    def test_shutdown_clear_with_active_worker_and_deleted_widget(self):
        gate=threading.Event(); started=threading.Event()
        class Chain:
            def __init__(self,**kwargs): pass
            def fetch(self,*args,**kwargs):
                started.set(); gate.wait(2)
                return parse_lrc('[00:01]late')
        manager=lm.LyricsManager(); widget=LyricsWidget(); received=[]
        manager.lyrics_loaded.connect(widget.set_lyrics); manager.lyrics_loaded.connect(received.append)
        with patch.object(lm,'LyricsProviderChain',Chain):
            manager.fetch_lyrics('Song','Artist',track_id='youtube:A'); worker=manager._current_fetcher
            self.assertTrue(started.wait(1)); manager.clear(); delete(widget)
            self.assertFalse(isdeleted(worker)); gate.set(); self.assertTrue(worker.wait(1000)); events()
        self.assertEqual(received,[]); self.assertTrue(isdeleted(worker))
        delete(manager)


class AdditionalEdgeTests(QtCase):
    def test_whitespace_plain_never_cached(self):
        manager=lm.LyricsManager()
        with patch.object(lm,'LyricsFetcher',FakeFetcher):
            manager.fetch_lyrics('Song','Artist',track_id='A'); worker=manager._current_fetcher
            worker.finish({'type':'plain','text':' '}); events()
            self.assertEqual(len(manager._cache),0)
            manager.clear()
        delete(manager)
    def test_instrumental_is_not_found(self):
        row={'trackName':'Song','artistName':'Artist','instrumental':True,'syncedLyrics':'','plainLyrics':''}
        @contextmanager
        def get(*args,**kwargs):
            yield types.SimpleNamespace(status_code=200,json=lambda:row)
        with patch('utils.http_client.http_get',get):
            result=LyricsProviderChain([LrclibProvider()]).fetch('Song','Artist')
        self.assertEqual(result.to_dict()['type'],'not_found')
    def test_malformed_sylt_pair_does_not_drop_valid_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'song.mp3'; path.write_bytes(b'fake')
            tags=types.SimpleNamespace(getall=lambda name:[types.SimpleNamespace(format=2,
                text=[('valid',1000),('bad','not time'),('negative',-5),None])]
                if name=='SYLT' else [])
            with patch('mutagen.File',return_value=types.SimpleNamespace(tags=tags)):
                result=EmbeddedTagProvider().fetch('S','A',file_path=path)
            self.assertEqual([(x.time_ms,x.text) for x in result.lines],[(0,'negative'),(1000,'valid')])
    def test_clear_and_no_lyrics_has_lyrics_false_and_old_layout_removed(self):
        widget=LyricsWidget(); widget.set_lyrics(parse_lrc('[00:01]one').to_dict())
        self.assertTrue(widget.has_lyrics())
        widget.show_no_lyrics(); self.assertFalse(widget.has_lyrics())
        self.assertEqual(widget._container_layout.count(),1)
        widget.clear(); self.assertFalse(widget.has_lyrics()); delete(widget)
    def test_invalid_unicode_does_not_crash_qt_render(self):
        widget=LyricsWidget(); result=parse_lrc('[00:01]bad\ud800 unicode')
        widget.set_lyrics(result.to_dict()); widget.update_current_line(1000)
        self.assertEqual(widget._current_line_index,0); delete(widget)


class EndStateTests(QtCase):
    def test_repeat_one_restarts_position_without_refetch(self):
        w=c.ui.MainWindow.__new__(c.ui.MainWindow); widget=LyricsWidget()
        w._playlist=c.ui.PlaylistManager()
        w._playlist.set_tracks([c.ui.TrackMetadata('A','artist','','','A')])
        w._repeat_mode=2; w._shuffle=False; w._pending_playback=False; w._seeking=False
        w._lyrics_widget=widget; w._current_lyrics_data=parse_lrc('[00:01]one\n[00:05]last').to_dict()
        widget.set_lyrics(w._current_lyrics_data)
        w._player_bar=types.SimpleNamespace(progress_slider=types.SimpleNamespace(isSliderDown=lambda:False,setValue=lambda value:None))
        w._engine=types.SimpleNamespace(has_source=lambda:True,restart=lambda:w._on_position(0))
        w._stop_crossfade_timer=lambda:None
        w._fetch_lyrics_for_current_track=lambda:self.fail('repeat one refetched lyrics')
        w._on_position(5000); w._on_playback_finished()
        self.assertEqual(widget._current_line_index,-1)
        self.assertEqual(widget._current_lyrics_data['type'],'synced'); delete(widget)
    def test_eof_without_next_keeps_same_track_lyrics(self):
        w=c.ui.MainWindow.__new__(c.ui.MainWindow)
        w._playlist=c.ui.PlaylistManager(); w._playlist.set_tracks([c.ui.TrackMetadata('A','','','','A')])
        w._repeat_mode=0; w._shuffle=False; w._pending_playback=False
        w._current_lyrics_data={'type':'plain','text':'A'}
        w._play_queue_item=lambda track:self.fail('unexpected next track')
        w._on_playback_finished()
        self.assertEqual(w._current_lyrics_data['text'],'A')
    def test_clear_playback_source_invalidates_active_lyrics_and_clears_ui(self):
        case=c.QueueTests(); case.setUp(); case.queue(); w=case.window
        manager=lm.LyricsManager(); widget=LyricsWidget()
        w._lyrics_manager=manager; w._lyrics_widget=widget
        manager.lyrics_loaded.connect(w._on_lyrics_loaded)
        w._player_bar.set_track_info=lambda *args:None
        w._now_title=w._now_artist=types.SimpleNamespace(setText=lambda text:None)
        with patch.object(lm,'LyricsFetcher',FakeFetcher):
            w._fetch_lyrics_for_current_track(); worker=manager._current_fetcher
            w._clear_playback_source()
            worker.finish({'type':'plain','text':'late'}); events()
        self.assertEqual(w._current_lyrics_data,{})
        self.assertFalse(widget.has_lyrics()); self.assertIsNone(w._playing_queue_key)
        delete(widget); delete(manager)
