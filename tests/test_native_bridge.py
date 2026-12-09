"""Production native adapter contracts; deterministic, no audio server required."""
import time
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QCoreApplication

from audio.native_backend import NativeRustBackend, candidate


def snapshot(**kw):
    values = dict(state='Playing', execution='Running', generation=1, media_epoch=1,
                  position_ns=10, duration_ns=100, duration_confidence='Exact',
                  can_seek=True, failure=None)
    values.update(kw)
    values.setdefault('native_epoch', None if values['state'] == 'Closed' else 1)
    values.setdefault('output_active', values['state'] != 'Closed')
    values.setdefault('worker_done', values['state'] == 'Closed')
    return NS(**values)


class Receipt:
    def __init__(self, result=None):
        self.result = result
    def poll(self):
        return self.result


def applied(s=None):
    return Receipt(NS(error_code=None, detail=None, snapshot=s))


def rejected(code):
    return Receipt(NS(error_code=code, detail=code, snapshot=None))


class Player:
    def __init__(self):
        self.s = snapshot()
        self.commands = []
        self.full = False
        self.closed = False
    def try_open_local(self, path, timeline=None):
        self.commands.append(('open',path))
        return applied(self.s)
    def try_snapshot(self): return applied(self.s)
    def try_seek_ns(self, n):
        if self.full:return rejected('QueueFull')
        self.commands.append(('seek',n))
        return applied(self.s)
    def try_stop(self):
        if self.full:return rejected('QueueFull')
        self.commands.append(('stop',))
        self.s = snapshot(state='Closed', generation=None)
        return applied(self.s)
    def try_pause(self):
        self.commands.append(('pause',))
        return applied(self.s)
    def try_resume(self):
        self.commands.append(('resume',))
        return applied(self.s)
    def shutdown(self):self.closed=True


@pytest.fixture
def backend(qapp):
    b=NativeRustBackend()
    yield b
    b.shutdown()


def pump(predicate, timeout=3):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        QCoreApplication.processEvents()
        if predicate():return
        time.sleep(.002)
    raise AssertionError('Qt completion timeout')


def open_fake(b, p):
    with patch('audio.native_backend.supported_local', return_value=True), patch(
            'audio.native_backend.importlib.import_module', return_value=NS(NativePlayer=lambda:p)):
        b.open_local('/tmp/test.m4a', 1)
        pump(lambda:not b._job_active)
    for _ in range(3):b.poll()


@pytest.mark.parametrize('path,expected', [('/tmp/Файл with spaces.M4A',True),
    ('/tmp/video.mp4',True),('https://a/a.m4a',False),('/tmp/a.flac',False),
    ('/tmp/a.mp3',False),('spotify:track:id',False)])
def test_candidate_routing(path,expected):
    assert candidate(path) is expected


def test_one_runtime_across_tracks_and_shutdown(backend):
    p=Player();open_fake(backend,p)
    assert backend.snapshot.state=='Playing'
    with patch('audio.native_backend.supported_local',return_value=True):
        backend.open_local('/tmp/B.m4a',2)
        pump(lambda:not backend._job_active)
    backend.poll();assert len([v for v in p.commands if v[0]=='open'])==2
    backend.shutdown();backend.shutdown();assert p.closed


def test_seek_storm_latest_target_retried(backend):
    p=Player();open_fake(backend,p)
    p.full=True
    for n in range(1000):assert backend.seek_ns(n)
    backend.poll();assert not any(v[0]=='seek' for v in p.commands)
    p.full=False;backend.poll();backend.poll()
    assert [v for v in p.commands if v[0]=='seek']==[('seek',999)]
    assert backend.queue_full==1 and backend.seek_submitted==1


def test_unavailable_seek_preserves_authority(backend):
    p=Player();p.s.can_seek=False;open_fake(backend,p)
    assert not backend.seek_ns(100)
    assert backend.snapshot.position_ns==10
    assert not any(v[0]=='seek' for v in p.commands)


def test_pause_resume_stop_full_retry(backend):
    p=Player();open_fake(backend,p)
    backend.command('pause');backend.poll();backend.poll()
    backend.command('resume');backend.poll();backend.poll()
    p.full=True;backend.stop_for(1);backend.poll();assert backend._intent=='stop'
    backend.command('pause');assert backend._intent=='stop'
    assert not backend.seek_ns(5)
    p.full=False;backend.poll();backend.poll()
    assert [v[0] for v in p.commands]==['open','pause','resume','stop']


def test_unsupported_before_open_and_replacement_stops_first(backend):
    p=Player();open_fake(backend,p);events=[]
    backend.unsupported.connect(events.append)
    with patch('audio.native_backend.supported_local',return_value=False):
        backend.open_local('/tmp/ALAC.m4a',2);pump(lambda:not backend._job_active)
    assert not events
    backend.poll();backend.poll()
    assert events==[2] and p.commands[-1]==('stop',)
    assert len([v for v in p.commands if v[0]=='open'])==1


def test_missing_extension_is_explicit_failure(backend):
    errors=[];fallback=[]
    backend.failed.connect(lambda token,code:errors.append((token,code)))
    backend.unsupported.connect(fallback.append)
    with patch('audio.native_backend.supported_local',return_value=True),patch(
            'audio.native_backend.importlib.import_module',side_effect=ImportError('library absent')):
        backend.open_local('/tmp/A.m4a',4);pump(lambda:not backend._job_active)
    assert errors==[(4,'NativeUnavailable')] and fallback==[]


def test_reentrant_next_open_drops_outgoing_snapshot(backend):
    p=Player();open_fake(backend,p)
    seen=[]
    def observe(token,s):
        seen.append(token)
        if token==1:backend._token=2;backend._pending.clear()
    backend.observed.connect(observe)
    backend._pending={'snapshot':applied(p.s),'command':applied(p.s)}
    backend.poll()
    assert seen==[1] and backend._token==2


def test_shutdown_during_initialization_joins_job(backend):
    p=Player()
    with patch('audio.native_backend.supported_local',return_value=True),patch(
            'audio.native_backend.importlib.import_module',return_value=NS(NativePlayer=lambda:p)):
        backend.open_local('/tmp/A.m4a',1)
        backend.shutdown()
    assert backend._pool.activeThreadCount()==0
    assert not backend._shared


def test_engine_terminal_deduplicates_and_rejects_stale():
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine)
    e._source_error_reported=False
    e._closed=False;e._native_active=True;e._source_generation=7
    e._native_terminal=e._native_started=e._native_last_values=None
    e._native_legacy_pending=None;e._state=c.eng.PlaybackState.PLAYING
    e._seek_guard_until=0;e._transport_stopped=False;e._current_info=None
    e._confirmed_native_position=(0,0,7)
    retirements=[]
    e._native=NS(snapshot=None,retire_failed_host=lambda:retirements.append(True));e._trace_playing=lambda:None
    e._trace_event=lambda *a,**kw:None
    e._use_vlc=False
    ended=snapshot(state='Ended',generation=1)
    e._on_native_snapshot(6,ended)
    assert e.playback_finished.events==[]
    for _ in range(20):e._on_native_snapshot(7,ended)
    assert len(e.playback_finished.events)==1
    e._source_generation=8;e._native_terminal=None
    e._on_native_failure(8,'BackendFailure');e._on_native_failure(8,'BackendFailure')
    assert len(e.error_occurred.events)==1
    assert retirements==[True]
    e._native_terminal=None;e._transport_stopped=True
    e._on_native_snapshot(8,ended)
    assert len(e.playback_finished.events)==1
    e._transport_stopped=False;e._native_legacy_pending=(8,'remote')
    e._on_native_snapshot(8,ended)
    assert len(e.playback_finished.events)==1


def test_runtime_closed_invalidates_playing_once(backend):
    p=Player();open_fake(backend,p);errors=[]
    backend.failed.connect(lambda token,code:errors.append((token,code)))
    backend._pending={'snapshot':rejected('RuntimeClosed')}
    backend.poll();backend.poll();backend.poll()
    assert backend.snapshot is None and backend.error_code=='RuntimeClosed'
    assert errors==[(1,'RuntimeClosed')]


def test_stop_before_runtime_exists_is_stopped():
    import test_critical_scenarios as c
    e=object.__new__(c.eng.AudioEngine)
    e._native_active=True;e._native=NS(has_runtime=False,stop_for=lambda token:None)
    e._native_legacy_pending=None;e._source_generation=1
    e._state=c.eng.PlaybackState.BUFFERING;e._seek_timer=c.Timer()
    e._pending_seek_ms=10
    e.stop()
    assert e._state==c.eng.PlaybackState.STOPPED and e._pending_seek_ms is None


def test_replacement_cancels_pending_unsupported_handoff(backend):
    p=Player();open_fake(backend,p)
    backend._fallback=True
    with patch('audio.native_backend.supported_local',return_value=True):
        backend.open_local('/tmp/B.m4a',2)
        assert not backend._fallback
        pump(lambda:not backend._job_active)
    backend._fallback=True;backend.command('stop')
    assert not backend._fallback


def test_tiny_source_capability_prevents_frontend_seek_submission(backend):
    p=Player();p.s=snapshot(can_seek=False,duration_ns=498866)
    open_fake(backend,p);before=p.commands[:]
    assert not backend.seek_ns(476190)
    backend.poll()
    assert p.commands==before and backend.error_code is None


def test_forced_unrealizable_seek_rejection_is_nonfatal(backend):
    p=Player();open_fake(backend,p);before=backend.snapshot;errors=[]
    backend.failed.connect(lambda token,code:errors.append(code))
    backend._pending={'seek':rejected('SeekOutputUnrealizable')}
    backend.poll()
    assert backend.snapshot is before and errors==[] and backend.error_code is None
    backend.command('pause');backend.poll()
    assert ('pause',) in p.commands


def test_native_legacy_native_reuses_live_host(backend):
    p = Player()
    with patch('audio.native_backend.supported_local', return_value=True), patch(
            'audio.native_backend.importlib.import_module', return_value=NS(NativePlayer=lambda: p)) as imported:
        backend.open_local('/tmp/A.m4a', 1)
        pump(lambda: not backend._job_active)
        backend.poll()
        backend.stop_for(2)
        backend.poll()
        backend.poll()
        assert backend.snapshot.state == 'Closed' and not p.closed
        backend.open_local('/tmp/B.m4a', 3)
        pump(lambda: not backend._job_active)
        assert imported.call_count == 1
        assert backend._shared['player'] is p and not p.closed


def test_backend_recreation_reports_process_lifetime_rejection(qapp):
    b = NativeRustBackend()
    errors = []
    b.failed.connect(lambda token, code: errors.append(code))
    try:
        with patch('audio.native_backend.supported_local', return_value=True), patch(
                'audio.native_backend.importlib.import_module',
                return_value=NS(NativePlayer=lambda: (_ for _ in ()).throw(
                    RuntimeError('NativeRuntimeRestartUnsupported')))):
            b.open_local('/tmp/A.m4a', 1)
            pump(lambda: not b._job_active)
        assert errors == ['NativeRuntimeRestartUnsupported']
        assert not b.has_runtime
    finally:
        b.shutdown()
        b.shutdown()


@pytest.mark.parametrize('frames,seekable', [(22, False), (30, False), (31, True)])
def test_tiny_seek_ui_follows_native_capability_not_duration(backend, frames, seekable):
    p = Player()
    p.s = snapshot(can_seek=seekable, duration_ns=frames * 1_000_000_000 // 44100)
    open_fake(backend, p)
    assert backend.seek_ns(0) is seekable
    backend.poll()
    assert any(c[0] == 'seek' for c in p.commands) is seekable


def test_persistent_tiny_ended_without_sampled_playing_is_delivered_once():
    import test_critical_scenarios as c
    e = object.__new__(c.eng.AudioEngine)
    e._closed = False
    e._native_active = True
    e._source_generation = 7
    e._native_terminal = e._native_started = e._native_last_values = None
    e._native_legacy_pending = None
    e._state = c.eng.PlaybackState.BUFFERING
    e._transport_stopped = False
    e._source_error_reported = False
    e._seek_guard_until = 0
    e._current_info = None
    e._confirmed_native_position = (0, 0, 7)
    e._native = NS(snapshot=None)
    e._trace_playing = lambda: None
    e._trace_event = lambda *args, **kwargs: None
    e._use_vlc = False
    terminal = snapshot(state='Ended', can_seek=False, position_ns=498866, duration_ns=498866)
    for _ in range(100):
        e._on_native_snapshot(7, terminal)
    assert len(e.playback_finished.events) == 1
    assert e.source_started.events == []
    assert e._state == c.eng.PlaybackState.STOPPED
