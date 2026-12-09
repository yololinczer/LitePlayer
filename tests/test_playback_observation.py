"""Startup observer regressions: real queued Qt, fake native media/clock/timers."""
from types import SimpleNamespace
import threading

import pytest
from PyQt6.QtCore import QObject, QThread, Qt
from PyQt6.sip import delete, isdeleted
import audio.engine as audio


class Timer:
    def __init__(self, interval=200):
        self.interval_value = interval
        self.active = False
        self.starts = []

    def start(self, interval=None):
        self.active = True
        if interval is not None:
            self.interval_value = interval
        self.starts.append(self.interval_value)

    def stop(self):
        self.active = False

    def interval(self):
        return self.interval_value


class NativePlayer:
    def __init__(self):
        self.state = audio._vlc.State.Playing
        self.time = 0
        self.length = 100000
        self.calls = []

    def get_state(self):
        return self.state

    def get_media(self):
        return self

    def get_time(self):
        self.calls.append(('get_time', QThread.currentThread()))
        return self.time

    def get_length(self):
        return self.length

    def set_pause(self, value):
        self.calls.append(('pause', value))

    def stop(self):
        self.calls.append(('stop',))

    def is_seekable(self):
        return True

    def set_time(self, value):
        self.calls.append(('seek', value))  # Backend deliberately not settled yet.

    def play(self):
        self.state = audio._vlc.State.Playing
        self.calls.append(('play',))
        return 0


@pytest.fixture
def observer(qapp, monkeypatch):
    engine = audio.AudioEngine.__new__(audio.AudioEngine)
    QObject.__init__(engine)
    engine._source_generation = 7
    engine._current_info = None
    engine._switching_source = False
    engine._active_failure_reported = False
    engine._confirmed_native_position = (0, 0.0, 7)
    engine._vlc_progress_ms = 0
    engine._vlc_progress_at = 10.0
    engine._state = audio.PlaybackState.BUFFERING
    engine._use_vlc = True
    engine._closed = engine._transport_stopped = False
    engine._vlc_pause_requested = engine._vlc_levels_pending = False
    engine._vlc_eof_armed = engine._vlc_eof_emitted = False
    engine._vlc_startup_generation = engine._vlc_startup_seen_generation = None
    engine._vlc_startup_callback = None
    engine._vlc_startup_deadline = 0.0
    engine._vlc_startup_timer = Timer()
    engine._vlc_poll_timer = Timer()
    engine._seek_timer = Timer()
    engine._pending_seek_ms = None
    engine._seek_guard_until = 0.0
    engine._last_requested_seek_ms = 0
    engine._vlc_last_duration = 0
    engine._current_url = 'fixture'
    engine._vlc_mp = NativePlayer()
    engine._player = SimpleNamespace(stop=lambda: None)
    engine.cancel_fade = engine._reset_dsp_state = lambda: None
    callbacks, detached, restored, positions, starts, errors = {}, [], [], [], [], []
    def attach(event, callback):
        callbacks[event] = callback
        return 0
    def detach(event):
        detached.append(event)
        callbacks.pop(event, None)
    engine._vlc_start_manager = SimpleNamespace(event_attach=attach, event_detach=detach)
    engine._trace_playing = engine._trace_backend_progress = lambda *a: None
    engine._restore_audio_levels = lambda: restored.append(True)
    engine.position_changed.connect(positions.append)
    engine.source_started.connect(starts.append)
    engine.error_occurred.connect(errors.append)
    engine._vlc_time_ready.connect(engine._on_vlc_startup_position, Qt.ConnectionType.QueuedConnection)
    clock = [10.0]
    monkeypatch.setattr(audio, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    value = SimpleNamespace(engine=engine, callbacks=callbacks, detached=detached, restored=restored,
                            positions=positions, starts=starts, errors=errors, clock=clock)
    yield value
    if not isdeleted(engine):
        engine._cancel_vlc_startup()
        delete(engine)
    qapp.processEvents()


def ready(item):
    item.engine._on_vlc_started(7)
    return item.callbacks[audio._vlc.EventType.MediaPlayerTimeChanged]


def event(value=99999):
    return SimpleNamespace(u=SimpleNamespace(new_time=value))


def test_confirmed_playing_updates_state_before_position(observer):
    engine = observer.engine
    ready(observer)
    assert engine.state == audio.PlaybackState.PLAYING
    assert observer.positions == []
    assert observer.starts == [7]
    assert engine._vlc_startup_generation == 7
    assert engine._vlc_startup_timer.starts == [audio.VLC_STARTUP_OBSERVATION_MAX_MS]
    assert observer.restored == []  # Do not advance old volume/mute guard timing.
    engine._poll_vlc()
    assert observer.restored == [True]
    engine._poll_vlc()
    assert observer.restored == [True]


def test_callback_is_queued_and_reads_fresh_native_time(observer, qapp):
    callback = ready(observer)
    observer.engine._vlc_mp.time = 37
    worker = threading.Thread(target=lambda: callback(event(99999)))
    worker.start(); worker.join()
    assert observer.positions == []
    qapp.processEvents()
    assert observer.positions == [37]  # Never use payload or fake increments.
    assert observer.engine._vlc_mp.calls == [('get_time', QThread.currentThread())]
    assert observer.engine._vlc_startup_generation is None
    assert not observer.engine._vlc_startup_timer.active
    assert observer.engine._vlc_startup_callback is None
    assert observer.engine._vlc_poll_timer.interval() == audio.VLC_POLL_INTERVAL_MS


def test_reentrant_volume_controls_wait_for_actual_observation(observer):
    readiness = []
    observer.engine.state_changed.connect(lambda _: readiness.append(observer.engine._vlc_audio_controls_ready()))
    ready(observer)
    assert readiness == [False]
    assert not observer.engine._vlc_audio_controls_ready()
    observer.engine._poll_vlc()
    assert observer.engine._vlc_audio_controls_ready()


def test_pause_before_first_position_restores_mixer_readiness(observer):
    ready(observer)
    observer.engine.pause()
    observer.engine._vlc_mp.state = audio._vlc.State.Paused
    observer.engine._poll_vlc()
    assert observer.engine.state == audio.PlaybackState.PAUSED
    assert observer.engine._vlc_audio_controls_ready()
    assert observer.restored == [True]
    assert observer.engine._vlc_startup_generation is None


def test_zero_event_does_not_publish_or_end_startup(observer, qapp):
    callback = ready(observer)
    callback(event(0)); qapp.processEvents()
    assert observer.positions == []
    assert observer.engine._vlc_startup_generation == 7


def test_normal_poll_positive_also_detaches_observer(observer):
    ready(observer)
    observer.engine._vlc_mp.time = 300
    observer.engine._poll_vlc()
    assert observer.positions == [300]
    assert observer.engine._vlc_startup_callback is None


def test_timeout_closes_window_without_position(observer):
    ready(observer)
    observer.clock[0] += 1
    observer.engine._on_vlc_startup_timeout()
    assert observer.engine._vlc_startup_generation is None
    assert observer.positions == []
    assert observer.engine._vlc_poll_timer.interval() == 200


def test_normal_poll_also_enforces_deadline(observer):
    ready(observer)
    observer.clock[0] += 1.1
    observer.engine._poll_vlc()
    assert observer.engine._vlc_startup_generation is None


def test_early_or_old_timeout_does_not_cancel_new_window(observer):
    ready(observer)
    observer.clock[0] += .5
    engine = observer.engine
    engine._cancel_vlc_startup(); engine._source_generation = 8
    engine._on_vlc_started(8)
    observer.clock[0] += .5
    engine._on_vlc_startup_timeout()
    assert engine._vlc_startup_generation == 8
    assert engine._vlc_startup_timer.active


@pytest.mark.parametrize('action', ['pause', 'stop', 'seek', 'replacement', 'error', 'closed', 'qt'])
def test_cancelled_or_superseded_queued_time_cannot_publish(observer, qapp, action):
    engine = observer.engine
    callback = ready(observer)
    engine._vlc_mp.time = 123
    if action == 'pause':
        engine.pause()
    elif action == 'stop':
        engine.stop()
    elif action == 'seek':
        engine.seek_ms(60000, immediate=True)
        observer.positions.clear()  # Existing optimistic seek, not startup progress.
    elif action == 'replacement':
        engine._cancel_vlc_startup(); engine._source_generation = 8
        engine._on_vlc_started(8)
    elif action == 'error':
        engine._fallback_to_qt = lambda *_: (engine._cancel_vlc_startup(), setattr(engine, '_use_vlc', False))
        engine._on_vlc_error(7)
    elif action == 'closed':
        engine._cancel_vlc_startup(); engine._closed = True
    else:
        engine._cancel_vlc_startup(); engine._use_vlc = False
    callback(event()); qapp.processEvents()
    assert observer.positions == []
    assert engine._vlc_startup_generation == (8 if action == 'replacement' else None)


def test_callback_after_qobject_deletion_is_safe(observer):
    callback = ready(observer)
    observer.engine._cancel_vlc_startup()
    delete(observer.engine)
    callback(event())


@pytest.mark.parametrize('state', [audio._vlc.State.Paused, audio._vlc.State.Ended, audio._vlc.State.Error])
def test_late_playing_does_not_invent_current_state(observer, state):
    observer.engine._vlc_mp.state = state
    observer.engine._on_vlc_started(7)
    assert observer.engine.state == audio.PlaybackState.BUFFERING
    assert observer.engine._vlc_startup_callback is None
    assert observer.engine._vlc_eof_armed  # Short actual start/EOF contract retained.


def test_pending_pause_rejects_late_playing_even_if_raw_state_not_settled(observer):
    observer.engine.pause()
    observer.engine._on_vlc_started(7)
    assert observer.engine.state == audio.PlaybackState.BUFFERING
    assert observer.engine._vlc_startup_callback is None


@pytest.mark.parametrize('action', ['stop', 'replace', 'pause'])
def test_reentrant_state_consumer_cannot_arm_outgoing_source(observer, action):
    engine = observer.engine
    def change(state):
        if state != audio.PlaybackState.PLAYING: return
        if action == 'stop': engine.stop()
        elif action == 'replace': engine._source_generation += 1
        else: engine.pause()
    engine.state_changed.connect(change)
    engine._on_vlc_started(7)
    assert engine._vlc_startup_callback is None
    assert observer.starts == []


def test_duplicate_playing_and_resume_do_not_add_observers(observer):
    engine = observer.engine
    ready(observer); timer = engine._vlc_startup_timer
    engine._on_vlc_started(7)
    assert timer.starts == [1000]
    engine.pause()
    engine._vlc_mp.state = audio._vlc.State.Paused
    engine._poll_vlc()
    engine.play(); engine._on_vlc_started(7)
    assert engine.state == audio.PlaybackState.PLAYING
    assert engine._vlc_startup_timer is timer
    assert timer.starts == [1000] and not timer.active


def test_seek_before_playing_does_not_arm_or_publish_old_time(observer, qapp):
    engine = observer.engine
    engine.seek_ms(60000, immediate=True)
    engine._on_vlc_started(7)
    assert engine._vlc_startup_callback is None
    engine._vlc_mp.time = 300; engine._poll_vlc()
    assert observer.positions == [60000]
    engine._vlc_mp.time = 60100; engine._poll_vlc()
    assert observer.positions == [60000, 60100]


def test_zero_duration_does_not_block_real_time(observer, qapp):
    callback = ready(observer)
    observer.engine._vlc_mp.length = 0
    observer.engine._vlc_mp.time = 21
    callback(event()); qapp.processEvents()
    assert observer.positions == [21]


@pytest.mark.parametrize('failure', ['return_code', 'exception'])
def test_optional_registration_failure_keeps_normal_polling(observer, failure):
    def attach(*_):
        if failure == 'exception': raise RuntimeError('fixture')
        return -1
    observer.engine._vlc_start_manager.event_attach = attach
    observer.engine._on_vlc_started(7)
    assert observer.engine.state == audio.PlaybackState.PLAYING
    assert observer.engine._vlc_startup_generation is None
    assert observer.errors == []
    observer.engine._vlc_mp.time = 12; observer.engine._poll_vlc()
    assert observer.positions == [12]


def test_qt_backend_has_no_observation_timer(qapp, monkeypatch):
    monkeypatch.setattr(audio, '_VLC_AVAILABLE', False)
    engine = audio.AudioEngine()
    try:
        assert engine.backend == 'qt'
        assert engine._vlc_startup_timer is None
        assert engine._vlc_poll_timer is None
    finally:
        engine.cleanup(); delete(engine)
