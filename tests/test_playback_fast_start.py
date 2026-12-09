"""Offline fast-start regressions against real Qt signals and production APIs."""
from dataclasses import replace
import threading
import time
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QThread, QTimer
from PyQt6.QtTest import QSignalSpy
from PyQt6.sip import delete, isdeleted

from core.cache import StreamInfo
from services.playback_preparation import PlaybackPreparation, ResolvedStreamCache, source_key
from services.streamer import Streamer, resolve_playable_stream
from test_appearance_foundation import production_window
from test_release_scenarios import SilentEngine, drain
import ui.main_window as main


def query(name='abcdefghijk'):
    return 'https://www.youtube.com/watch?v=' + name


def payload(source, suffix='one'):
    return StreamInfo(query=source, url='https://fixture.invalid/audio?signature='+suffix,
                      webpage_url=source, video_id=source.split('v=')[-1],
                      title='Fixture', extractor='Artist', duration_s=180, transient_url=True,
                      http_headers={'User-Agent': 'fixture'})


@pytest.fixture
def preparation(qapp, qtbot):
    services = []
    def factory(resolver, **kwargs):
        service = PlaybackPreparation(resolver, **kwargs)
        services.append(service)
        return service
    yield factory
    for service in services:
        if isdeleted(service):
            continue
        service.shutdown()
        qtbot.waitUntil(service.is_idle, timeout=5000)
        delete(service)
    drain()


def test_cache_miss_hit_invalidation_expiry_and_lru():
    clock = [0.0]
    cache = ResolvedStreamCache(max_entries=2, clock=lambda: clock[0], wall_clock=lambda: 1000)
    a, b, c = [(source_key(query(name), 'profile'), payload(query(name))) for name in ('A','B','C')]
    assert cache.get(a[0]) is None
    cache.put(*a); cache.put(*b)
    assert cache.get(a[0]).resolution_cache_hit
    cache.put(*c)
    assert cache.get(b[0]) is None and cache.counters['evicted'] == 1
    cache.invalidate(a[0]); assert cache.get(a[0]) is None
    clock[0] = 301
    assert cache.get(c[0]) is None and cache.counters['expired'] == 1
    assert len(cache.entries) == 0


@pytest.mark.parametrize('url', ['https://fixture.invalid/?expire=1500',
                                'https://fixture.invalid/expire/1500/audio',
                                'https://fixture.invalid/?expires=1500'])
def test_url_expiry_margin_uses_monotonic_deadline(url):
    ticks = [20.0]
    cache = ResolvedStreamCache(clock=lambda: ticks[0], wall_clock=lambda: 1000)
    key = source_key(query(), 'profile')
    cache.put(key, replace(payload(query()), url=url))
    entry = cache.entries[key]
    assert (entry.resolved_at, entry.expires_at, entry.safe_expiry_deadline) == (20, 1500, 340)
    ticks[0] = 339.9; assert cache.get(key)
    ticks[0] = 340; assert cache.get(key) is None


def test_almost_expired_url_is_not_cached():
    cache = ResolvedStreamCache(wall_clock=lambda: 1000)
    key = source_key(query(), 'profile')
    cache.put(key, replace(payload(query()), url='https://fixture.invalid/?expire=1179'))
    assert not cache.entries


def test_cache_keys_use_source_and_backend_format_not_title():
    assert source_key(query(), 'vlc|m4a') == source_key('https://youtu.be/abcdefghijk', 'vlc|m4a')
    assert source_key(query(), 'vlc|m4a') != source_key(query(), 'qt|m4a')
    assert source_key(query(), 'vlc|m4a') != source_key(query('other'), 'vlc|m4a')


def test_same_key_one_hundred_consumers_single_flight(preparation, qtbot):
    gate = threading.Event(); calls = []
    def resolve(source):
        calls.append(source); gate.wait(2)
        return payload(source)
    service = preparation(resolve)
    results = QSignalSpy(service.resolved)
    for token in range(100):
        service.request(query(), token, token+1)
    gate.set()
    qtbot.waitUntil(lambda: len(results) == 100)
    assert len(calls) == 1 and service.telemetry['deduplicated'] == 99
    assert {row[1].play_request_id for row in results} == set(range(1,101))
    service.request(query(), 101, 102)
    assert len(results) == 101 and len(calls) == 1


def test_different_sources_can_resolve_concurrently(preparation, qtbot):
    gates = {query('A'): threading.Event(), query('B'): threading.Event()}
    calls = []
    def resolve(source):
        calls.append(source); gates[source].wait(2); return payload(source)
    service = preparation(resolve)
    spy = QSignalSpy(service.resolved)
    service.request(query('A'), 1); service.request(query('B'), 2)
    qtbot.waitUntil(lambda: len(calls) == 2)
    gates[query('B')].set(); qtbot.waitUntil(lambda: len(spy) == 1)
    assert spy[0][0] == 2
    gates[query('A')].set(); qtbot.waitUntil(lambda: len(spy) == 2)
    assert service.telemetry['peak_active'] == 2


def test_foreground_reserved_slot_and_latest_prefetch(preparation, qtbot):
    gates = {query(name): threading.Event() for name in 'ABUX'}
    calls = []
    def resolve(source):
        calls.append(source); gates[source].wait(2); return payload(source)
    service = preparation(resolve)
    service.prefetch(query('A')); qtbot.waitUntil(lambda: query('A') in calls)
    service.prefetch(query('B')); service.prefetch(query('X'))
    service.request(query('U'), 1)
    qtbot.waitUntil(lambda: query('U') in calls)
    assert query('B') not in calls and query('X') not in calls
    assert len(service.jobs) == 3  # two active + latest speculative candidate
    gates[query('A')].set(); gates[query('U')].set()
    qtbot.waitUntil(lambda: query('X') in calls)
    gates[query('X')].set()
    qtbot.waitUntil(service.is_idle)
    assert service.telemetry['peak_active'] == 2


def test_streamer_new_request_wins_even_if_old_finishes_last(preparation, qtbot):
    gates = {query('A'): threading.Event(), query('B'): threading.Event()}
    def resolve(source):
        gates[source].wait(2); return payload(source)
    service = preparation(resolve)
    streamer = Streamer(preparation=service)
    spy = QSignalSpy(streamer.resolved)
    streamer.resolve(query('A')); streamer.resolve(query('B'))
    gates[query('B')].set(); qtbot.waitUntil(lambda: len(spy) == 1)
    gates[query('A')].set(); qtbot.waitUntil(service.is_idle)
    assert len(spy) == 1 and spy[0][0].query == query('B')
    streamer.shutdown(0); delete(streamer)


def test_prefetch_play_joins_and_never_publishes_speculation(preparation, qtbot):
    gate = threading.Event(); calls=[]
    def resolve(source):
        calls.append(source); gate.wait(2); return payload(source)
    service = preparation(resolve)
    streamer = Streamer(preparation=service)
    spy = QSignalSpy(streamer.resolved)
    streamer.prefetch(query()); streamer.resolve(query())
    gate.set(); qtbot.waitUntil(lambda: len(spy) == 1)
    streamer.resolve(query())
    assert len(spy) == 2 and len(calls) == 1
    assert spy[1][0].resolution_cache_hit
    assert not streamer.cache.get(query())  # transient source isn't in legacy cache
    streamer.shutdown(0); delete(streamer)


def test_provider_error_not_cached_and_retry_possible(preparation, qtbot):
    calls=[]
    def resolve(source):
        calls.append(source)
        if len(calls) == 1: raise ConnectionError('secret=https://secret.invalid/?token=private')
        return payload(source)
    service=preparation(resolve); failures=QSignalSpy(service.failed); results=QSignalSpy(service.resolved)
    service.request(query(),1); qtbot.waitUntil(lambda: len(failures)==1)
    assert 'private' not in failures[0][2] and not service.cache.entries
    service.request(query(),2); qtbot.waitUntil(lambda: len(results)==1)
    assert len(calls)==2


def test_shutdown_active_fetch_survives_deleted_parent(preparation, qtbot, qapp):
    from PyQt6.QtCore import QObject
    owner=QObject(); gate=threading.Event(); started=threading.Event()
    def resolve(source):
        started.set(); gate.wait(2); return payload(source)
    service=preparation(resolve, parent=owner); spy=QSignalSpy(service.resolved)
    service.request(query(),1); qtbot.waitUntil(started.is_set)
    assert not service.shutdown(); delete(owner)
    assert not isdeleted(service) and service.parent() is None
    gate.set(); qtbot.waitUntil(service.is_idle)
    assert len(spy)==0 and not service.cache.entries


class ConfirmingEngine(SilentEngine):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.gen=0; self.info=None; self._source_error_reported=False; self._state=0; self.calls=[]
    def source_generation(self): return self.gen
    def set_resolve_token(self, token): self.token=token
    def has_source(self): return self.info is not None
    def position(self): return 20
    def duration(self): return 180000
    def is_playing(self): return self._state == 1
    def play_stream(self, info, **kwargs):
        self.gen+=1; self.info=info; self.calls.append(info); self._source_error_reported=False
        self._state=1; self.playback_state_changed.emit(1); self.source_started.emit(self.gen)
    def reject(self, message='HTTP 403 expired signature'):
        self._source_error_reported=True; self.error_occurred.emit(message)
    def restart(self): self.play_stream(self.info)
    def pause(self): self._state=2; self.playback_state_changed.emit(2)
    def toggle(self): self._state=1 if self._state==2 else 2; self.playback_state_changed.emit(self._state)
    def seek(self, value): pass
    def clear_source(self): self.info=None; self._state=0


@pytest.fixture
def fast_window(production_window, monkeypatch, qtbot):
    window, settings, _ = production_window
    old=window._engine
    engine=ConfirmingEngine(window)
    window._engine=engine
    engine.playback_state_changed.connect(window._on_state)
    engine.source_started.connect(window._record_started_track)
    engine.error_occurred.connect(window._on_playback_error)
    engine.source_failed.connect(window._on_terminal_source_failure)
    service=window._streamer.preparation
    calls=[]
    def resolve(source):
        calls.append(source); return payload(source, str(len(calls)))
    monkeypatch.setattr(service, 'resolver', resolve)
    monkeypatch.setattr(window, '_fetch_lyrics_for_current_track', lambda: None)
    monkeypatch.setattr(window, '_refresh_recommendations', lambda: None)
    monkeypatch.setattr(window, '_notify_track_change', lambda *a: None)
    window._crossfade_enabled=False; window._shuffle=False; window._repeat_mode=main.REPEAT_OFF
    window._playlist.set_tracks([])
    yield window, engine, service, calls, settings
    window._prefetch_timer.stop(); window._cached_retry_timer.stop()
    service.cancel_waiters(); qtbot.waitUntil(service.is_idle, timeout=5000)
    window._engine=old
    delete(engine)


def track(name):
    return main.TrackMetadata(name,'Artist','',query(name),name,180,webpage_url=query(name))


def test_local_bypass_and_missing_file_are_safe(fast_window, tmp_path, qtbot):
    window, engine, service, calls, _=fast_window
    local=tmp_path/'sample.wav'; local.write_bytes(b'fixture')
    window._request_playback(str(local))
    qtbot.waitUntil(lambda: len(engine.calls)==1)
    assert engine.info.url==str(local) and not calls
    window._request_playback(str(tmp_path/'missing.wav'))
    qtbot.waitUntil(lambda: not window._pending_playback)
    assert len(engine.calls)==1 and not calls


def test_cache_hit_preserves_queue_occurrence_stats_and_persistence(fast_window, qtbot):
    window, engine, service, calls, settings=fast_window
    with patch.object(window._db,'add_to_history') as history, patch.object(window,'_record_play_for_recommendations') as stats:
        window._request_playback(query()); qtbot.waitUntil(lambda: len(engine.calls)==1)
        window._request_playback(query()); qtbot.waitUntil(lambda: len(engine.calls)==2)
        assert len(calls)==1 and len(window._playlist.items)==1
        assert stats.call_count==history.call_count==2
        assert engine.calls[-1].resolution_cache_hit
        window._save_queue_state()
        assert 'signature=' not in str(settings.value('queue_state'))
        assert all('signature=' not in str(call) for call in history.call_args_list)
        before=len(calls)
        window._on_pause_clicked()
        with patch.object(engine, 'seek_ms') as seek:
            window._on_seek_changed(1000)
        assert len(calls)==before
        generation=engine.gen
        window._on_play_clicked()
        assert engine.is_playing() and engine.gen==generation and len(calls)==before
        assert stats.call_count==history.call_count==2


def test_cached_failure_one_fresh_retry_without_duplicate_queue(fast_window, qtbot):
    window, engine, service, calls, _=fast_window
    window._request_playback(query()); qtbot.waitUntil(lambda: len(engine.calls)==1)
    window._request_playback(query()); qtbot.waitUntil(lambda: len(engine.calls)==2)
    engine.reject(); qtbot.waitUntil(lambda: len(engine.calls)==3)
    assert len(calls)==2 and len(window._playlist.items)==1
    engine.reject(); drain()
    assert len(calls)==2 and len(engine.calls)==3
    assert not window._pending_playback and not window._cached_retry_timer.isActive()


@pytest.mark.parametrize('message', ['Ошибка VLC: failure; источник передан Qt',
                                   'VLC не смог воспроизвести источник', 'VLC backend unavailable'])
def test_backend_fallback_does_not_retry_cached_url(fast_window, qtbot, message):
    window, engine, service, calls, _=fast_window
    window._request_playback(query()); qtbot.waitUntil(lambda: len(engine.calls)==1)
    window._request_playback(query()); qtbot.waitUntil(lambda: len(engine.calls)==2)
    engine.reject(message); drain()
    assert len(calls)==1 and not window._cached_retry_timer.isActive()


def test_queued_retry_cannot_override_new_user_request(fast_window, qtbot):
    window, engine, service, calls, _=fast_window
    window._request_playback(query('A')); qtbot.waitUntil(lambda: len(engine.calls)==1)
    window._request_playback(query('A')); qtbot.waitUntil(lambda: len(engine.calls)==2)
    engine.reject()
    window._request_playback(query('B')); qtbot.waitUntil(lambda: len(engine.calls)==3)
    assert engine.info.query == query('B') and calls==[query('A'),query('B')]


def test_next_prefetch_and_queue_mutation_eof_use_current_authority(fast_window, qtbot):
    window, engine, service, calls, _=fast_window
    window._playlist.set_tracks([track('A'),track('B')]); window._playlist.play_at_index(0)
    window._play_queue_item(window._playlist.get_current()); qtbot.waitUntil(lambda: len(engine.calls)==1)
    window._prefetch_next(); qtbot.waitUntil(service.is_idle)
    assert calls==[query('A'),query('B')] and len(engine.calls)==1
    window._playlist.set_tracks([window._playlist.items[0],track('X')]); window._playlist.play_at_index(0)
    window._prefetch_next(); qtbot.waitUntil(service.is_idle)
    before=len(calls)
    window.play_next_track(automatic=True)
    qtbot.waitUntil(lambda: engine.info.query==query('X'))
    assert len(calls)==before


def test_play_next_warms_authoritative_priority_even_repeat_one(fast_window, qtbot):
    window, engine, service, calls, _=fast_window
    window._playlist.set_tracks([track('A'),track('B')]); window._playlist.play_at_index(0)
    window._play_queue_item(window._playlist.get_current()); qtbot.waitUntil(lambda: len(engine.calls)==1)
    window._repeat_mode=main.REPEAT_ONE
    window._play_search_track_next({'video_id':'X','title':'X','artist':'Artist'})
    qtbot.waitUntil(lambda: query('X') in calls, timeout=3000)
    qtbot.waitUntil(service.is_idle)
    before=len(calls); window.play_next_track(automatic=True)
    qtbot.waitUntil(lambda: engine.info.query==query('X'))
    assert len(calls)==before


@pytest.mark.parametrize('shuffle',[False,True])
@pytest.mark.parametrize('repeat',[main.REPEAT_OFF,main.REPEAT_ALL,main.REPEAT_ONE])
def test_peek_does_not_change_session_and_matches_actual_next(qapp, shuffle, repeat):
    queue=main.PlaylistManager(); queue.set_tracks([track(n) for n in 'ABCD']); queue.play_at_index(1)
    queue.traversal(shuffle=shuffle)
    snapshot=queue.session_snapshot(); target=queue._navigation_target
    index=queue.peek_next_index(shuffle=shuffle,repeat=repeat)
    assert queue.session_snapshot()==snapshot and queue._navigation_target==target
    assert index==queue.adjacent_index(1,shuffle=shuffle,repeat=repeat,automatic=True)
    delete(queue)


def test_new_shuffle_cycle_is_not_generated_by_prefetch(qapp):
    queue=main.PlaylistManager();queue.set_tracks([track(n)for n in 'ABC']);queue.play_at_index(0)
    queue.traversal(shuffle=True)
    queue._shuffle_cursor=len(queue._shuffle_order)-1
    queue._current_index=queue._shuffle_order[-1]
    before=queue.session_snapshot()
    assert queue.peek_next_index(shuffle=True,repeat=main.REPEAT_ALL) is None
    assert queue.session_snapshot()==before
    delete(queue)


def test_repeat_one_reuses_source_without_provider(fast_window, qtbot):
    window, engine, service, calls, _=fast_window
    window._request_playback(query());qtbot.waitUntil(lambda:len(engine.calls)==1)
    window._repeat_mode=main.REPEAT_ONE
    window._prefetch_next();qtbot.waitUntil(service.is_idle)
    window.play_next_track(automatic=True)
    assert len(calls)==1 and len(engine.calls)==2


def test_direct_resolver_retains_headers_and_never_downloads(monkeypatch, tmp_path):
    import services.streamer as module
    opts=[]; calls=[]
    class YDL:
        def __init__(self, options):opts.append(options)
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def extract_info(self,target,download):
            calls.append((target,download))
            return {'id':'abcdefghijk','url':'https://fixture.invalid/?expire=9999999999',
                    'title':'Fixture','duration':180,'extractor':'youtube',
                    'webpage_url':query(),'http_headers':{'User-Agent':'fixture'}}
    monkeypatch.setitem(__import__('sys').modules,'yt_dlp',types.SimpleNamespace(YoutubeDL=YDL))
    monkeypatch.setattr(module,'_AUDIO_CACHE_DIR',tmp_path)
    monkeypatch.setattr(module,'_get_cached_audio_path',lambda _:None)
    info=resolve_playable_stream(query())
    assert calls==[(query(),False)] and info.http_headers=={'User-Agent':'fixture'}
    assert info.transient_url and opts[0]['format']=='bestaudio[ext=m4a]/140/bestaudio'
    assert not list(tmp_path.iterdir()) or all(p.suffix=='.lock' for p in tmp_path.iterdir())


def test_trace_redacted_bounded_and_monotonic(monkeypatch):
    import core.playback_trace as trace
    monkeypatch.setattr(trace,'_ENABLED',True)
    before=trace.snapshot()
    source='https://fixture.invalid/?token=SECRET'
    for i in range(4100):trace.event('PLAY_REQUEST',i,source,url=source)
    rows=trace.snapshot()
    assert len(rows)==4096 and 'SECRET' not in str(rows)
    assert 'url' not in rows[-1] and rows[-1]['source']==trace.identity(source)
    assert rows[-1]['monotonic_ns'] >= rows[-2]['monotonic_ns']
    trace._EVENTS.clear(); trace._EVENTS.extend(before)


def test_controlled_resolver_latency_removed_and_gui_keeps_ticking(preparation, qtbot):
    calls=[]
    def resolve(source):
        calls.append(source); time.sleep(.5); return payload(source)
    service=preparation(resolve)
    results=QSignalSpy(service.resolved); ticks=[]
    heartbeat=QTimer();heartbeat.setInterval(10);heartbeat.timeout.connect(lambda:ticks.append(time.monotonic()))
    heartbeat.start()
    start=time.perf_counter();service.request(query(),1)
    qtbot.waitUntil(lambda:len(results)==1,timeout=2000)
    cold=time.perf_counter()-start
    start=time.perf_counter();service.request(query(),2)
    hot=time.perf_counter()-start
    heartbeat.stop()
    assert cold-hot >= .45 and len(ticks)>=10 and len(calls)==1


def test_native_progress_trace_ignores_pause_seek_and_duplicate(monkeypatch):
    from audio.engine import AudioEngine, PlaybackState
    observed=[]
    owner=types.SimpleNamespace(_state=PlaybackState.PAUSED,_seek_guard_until=0,
                               _trace_progress_sent=False,_trace_event=lambda *a,**k:observed.append((a,k)))
    AudioEngine._trace_backend_progress(owner,20)
    assert not observed
    owner._state=PlaybackState.PLAYING;owner._seek_guard_until=time.monotonic()+60
    AudioEngine._trace_backend_progress(owner,10000)
    assert not observed
    owner._seek_guard_until=0
    AudioEngine._trace_backend_progress(owner,0)
    assert not observed
    AudioEngine._trace_backend_progress(owner,20)
    AudioEngine._trace_backend_progress(owner,40)
    assert len(observed)==1 and observed[0][0]==('FIRST_POSITION_ADVANCE',)


def test_engine_trace_attempt_and_source_match_request_identity(monkeypatch):
    import core.playback_trace as trace
    from audio.engine import AudioEngine
    monkeypatch.setattr(trace,'_ENABLED',True)
    owner=types.SimpleNamespace(_current_info=payload(query()),_trace_attempt=991)
    trace.event('PLAY_REQUEST',991,query())
    AudioEngine._trace_event(owner,'ENGINE_PLAY_CALL')
    rows=trace.snapshot()[-2:]
    assert rows[0]['source']==rows[1]['source'] and {r['play_request_id']for r in rows}=={991}


def test_busy_finishes_after_cancelled_resolve(preparation, qtbot):
    gate=threading.Event()
    def resolve(source):gate.wait(2);return payload(source)
    service=preparation(resolve);busy=QSignalSpy(service.busy_changed);results=QSignalSpy(service.resolved)
    service.request(query(),1);service.cancel_waiters();gate.set()
    qtbot.waitUntil(service.is_idle)
    assert list(busy)==[[True],[False]] and not results


def test_expired_entry_resolves_fresh(preparation, qtbot):
    ticks=[0.0];cache=ResolvedStreamCache(ttl=1,clock=lambda:ticks[0]);calls=[]
    def resolve(source):calls.append(source);return payload(source,str(len(calls)))
    service=preparation(resolve,cache=cache);results=QSignalSpy(service.resolved)
    service.request(query(),1);qtbot.waitUntil(lambda:len(results)==1)
    ticks[0]=2;service.request(query(),2);qtbot.waitUntil(lambda:len(results)==2)
    assert len(calls)==2 and cache.counters['expired']==1


def test_cache_header_payload_is_not_mutated_by_consumers():
    cache=ResolvedStreamCache();key=source_key(query(),'profile');info=payload(query())
    cache.put(key,info)
    one=cache.get(key);one.http_headers['User-Agent']='changed'
    assert cache.get(key).http_headers['User-Agent']=='fixture'


def test_invalid_source_does_not_throw_in_gui(preparation):
    service=preparation(lambda source:pytest.fail('Invalid source reached provider'))
    errors=QSignalSpy(service.failed)
    service.request('https://example.invalid:bad/audio',1)
    assert len(errors)==1 and service.is_idle()
    service.prefetch('https://example.invalid:bad/audio')
    assert service.is_idle()


def test_streamer_shutdown_retains_when_only_preparation_is_running(preparation,qtbot):
    import services.streamer as module
    gate=threading.Event();started=threading.Event()
    def resolve(source):started.set();gate.wait(2);return payload(source)
    service=preparation(resolve);streamer=Streamer(preparation=service)
    streamer.resolve(query());qtbot.waitUntil(started.is_set)
    assert not streamer.shutdown(0) and streamer in module._DRAINING_STREAMERS
    streamer._release_finished_tasks()
    assert streamer in module._DRAINING_STREAMERS
    gate.set();qtbot.waitUntil(lambda:streamer not in module._DRAINING_STREAMERS)
    assert streamer.is_idle()
    delete(streamer)


def test_existing_completed_audio_cache_keeps_synchronous_fast_path(preparation,tmp_path,qtbot):
    calls=[];local=tmp_path/'complete.m4a';local.write_bytes(b'fixture'*1024)
    def resolve(source):
        calls.append(source);return replace(payload(source),url=str(local),transient_url=False)
    service=preparation(resolve);streamer=Streamer(preparation=service);results=QSignalSpy(streamer.resolved)
    streamer.resolve(query());qtbot.waitUntil(lambda:len(results)==1)
    streamer.resolve(query(),attempt=77)
    assert len(results)==2 and len(calls)==1 and results[-1][0].play_request_id==77
    assert results[-1][0].cache_lease is not None
    streamer.shutdown(0);delete(streamer)


def test_repeat_restart_trace_ids_never_reuse_original_attempt():
    # Exercise the real play_stream trace block without constructing a native
    # audio device. Its boundary is pure Python and does not touch Qt objects.
    import ast
    from audio.engine import AudioEngine
    module=ast.parse(__import__('inspect').getsource(__import__('audio.engine',fromlist=['AudioEngine'])))
    cls=next(node for node in module.body if isinstance(node,ast.ClassDef)and node.name=='AudioEngine')
    method=next(node for node in cls.body if isinstance(node,ast.FunctionDef)and node.name=='play_stream')
    first=next(i for i,node in enumerate(method.body)if isinstance(node,ast.ImportFrom)and node.module=='core.playback_trace')
    last=next(i for i,node in enumerate(method.body)if isinstance(node,ast.Expr)and isinstance(node.value,ast.Call)and isinstance(node.value.func,ast.Attribute)and node.value.func.attr=='_reset_dsp_state')
    segment=ast.Module(body=method.body[first:last],type_ignores=[])
    code=compile(ast.fix_missing_locations(segment),'production trace block','exec')
    owner=types.SimpleNamespace(_trace_event=lambda *a,**k:None)
    info=replace(payload(query()),play_request_id=99999)
    identifiers=[]
    for _ in range(4):
        exec(code,{'self':owner,'info':info})
        identifiers.append(owner._trace_attempt)
    assert identifiers[0]==99999 and len(set(identifiers))==4


def test_joined_consumer_trace_remains_correlated(preparation,qtbot,monkeypatch):
    import core.playback_trace as trace
    monkeypatch.setattr(trace,'_ENABLED',True)
    gate=threading.Event()
    def resolve(source):gate.wait(2);return payload(source)
    service=preparation(resolve)
    service.prefetch(query());service.request(query(),1,87654)
    gate.set();qtbot.waitUntil(service.is_idle)
    rows=[r for r in trace.snapshot()if r['play_request_id']==87654]
    assert {r['event']for r in rows} >= {'RESOLVE_REQUEST','RESOLVE_CACHE_MISS','RESOLVE_JOIN','RESOLVE_DELIVERED'}
    assert all(r['source']==trace.identity(query())for r in rows)
    assert next(r for r in rows if r['event']=='RESOLVE_JOIN')['resolver_request_id']==0


def test_expired_prefetch_is_not_counted_as_used(preparation,qtbot):
    ticks=[0.0];cache=ResolvedStreamCache(ttl=1,clock=lambda:ticks[0]);calls=[]
    def resolve(source):calls.append(source);return payload(source)
    service=preparation(resolve,cache=cache)
    service.prefetch(query());qtbot.waitUntil(service.is_idle)
    ticks[0]=2;service.request(query(),1);qtbot.waitUntil(service.is_idle)
    assert len(calls)==2 and service.telemetry['prefetch_used']==0
    assert service.telemetry['prefetch_unused']==1


@pytest.mark.parametrize('action',['repeat_one','manual_restart'])
def test_expired_repeat_or_restart_refreshes_url_without_changing_queue(fast_window,qtbot,action):
    window,engine,service,calls,_=fast_window
    ticks=[0.0];service.cache=ResolvedStreamCache(ttl=1,clock=lambda:ticks[0])
    window._request_playback(query());qtbot.waitUntil(lambda:len(engine.calls)==1)
    snapshot=window._playlist.session_snapshot()
    old_url=engine.info.url
    ticks[0]=2
    if action=='repeat_one':
        window._repeat_mode=main.REPEAT_ONE;window.play_next_track(automatic=True)
    else:
        engine._state=main.STATE_STOPPED;window._on_play_clicked()
    qtbot.waitUntil(lambda:len(engine.calls)==2)
    assert len(calls)==2 and engine.info.url!=old_url
    assert window._playlist.session_snapshot()==snapshot


def test_fresh_prefetched_replacement_is_used_on_repeat(fast_window,qtbot):
    window,engine,service,calls,_=fast_window
    ticks=[0.0];service.cache=ResolvedStreamCache(ttl=1,clock=lambda:ticks[0])
    window._request_playback(query());qtbot.waitUntil(lambda:len(engine.calls)==1)
    old_url=engine.info.url;ticks[0]=2;window._repeat_mode=main.REPEAT_ONE
    window._prefetch_next();qtbot.waitUntil(service.is_idle)
    assert len(calls)==2
    window.play_next_track(automatic=True)
    qtbot.waitUntil(lambda:len(engine.calls)==2)
    assert len(calls)==2 and engine.info.url!=old_url


def test_terminal_qt_error_after_vlc_handoff_still_gets_one_retry(fast_window,qtbot,monkeypatch):
    from audio.engine import AudioEngine
    from PyQt6.QtMultimedia import QMediaPlayer
    window,engine,service,calls,_=fast_window
    window._request_playback(query());qtbot.waitUntil(lambda:len(engine.calls)==1)
    window._request_playback(query());qtbot.waitUntil(lambda:len(engine.calls)==2)
    engine._use_vlc=True;engine._switching_source=False;engine._source_generation=engine.gen
    engine._equalizer=types.SimpleNamespace(detach_vlc_backend=lambda:None)
    engine._player=types.SimpleNamespace(error=lambda:QMediaPlayer.Error.NetworkError,
                                       errorString=lambda:'HTTP 403 expired signature')
    monkeypatch.setattr(engine,'_teardown_vlc',lambda:None)
    notices=[];engine.error_occurred.connect(notices.append)
    terminal=QSignalSpy(engine.source_failed)
    def qt_reject(url):
        AudioEngine._on_qt_error(engine,QMediaPlayer.Error.NetworkError,'HTTP 403')
    monkeypatch.setattr(engine,'_play_stream_qt',qt_reject)
    AudioEngine._fallback_to_qt(engine,engine.info.url,'VLC не смог воспроизвести источник')
    assert len(notices)==1 and len(terminal)==1 and window._cached_retry_timer.isActive()
    qtbot.waitUntil(lambda:len(engine.calls)==3)
    assert len(calls)==2 and len(window._playlist.items)==1
    engine.reject();drain()
    assert len(calls)==2 and len(engine.calls)==3
