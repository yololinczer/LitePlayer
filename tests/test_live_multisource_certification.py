"""Offline regressions for failures observed with real libVLC in Phase 13.10."""
from types import SimpleNamespace
import threading
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QObject, QThread, Qt
from PyQt6.sip import delete, isdeleted
import vlc
from audio.engine import AudioEngine, PlaybackState
from test_playback_fast_start import fast_window, production_window  # noqa: F401


@pytest.fixture
def observer(qapp):
    # Real QObject delivery; no device, native decoding or Internet in unit tests.
    engine=AudioEngine.__new__(AudioEngine)
    QObject.__init__(engine)
    engine._source_generation=7
    engine._current_info=None
    engine._switching_source=False
    engine._active_failure_reported=False
    engine._use_vlc=True
    engine._closed=engine._transport_stopped=engine._vlc_eof_armed=False
    engine._current_url='fixture'
    engine._vlc_start_manager=None
    engine._vlc_start_callback=engine._vlc_error_callback=None
    callbacks={};detached=[];fallbacks=[]
    manager=SimpleNamespace(event_attach=lambda event, callback:callbacks.__setitem__(event,callback) or 0,
                            event_detach=detached.append)
    engine._vlc_mp=SimpleNamespace(event_manager=lambda:manager)
    engine._fallback_to_qt=lambda *args:fallbacks.append((args,QThread.currentThread()))
    engine._vlc_error.connect(engine._on_vlc_error,Qt.ConnectionType.QueuedConnection)
    yield engine, callbacks, detached, fallbacks
    if not isdeleted(engine):
        AudioEngine._detach_vlc_start_event(engine)
        delete(engine)


def test_error_event_survives_native_error_then_ended_before_poll(observer,qapp):
    engine,callbacks,detached,fallbacks=observer
    engine._watch_vlc_start()
    # Actual libVLC sequence: EncounteredError at open failure; get_state soon
    # reports Ended. No poll of State.Error is required to recover.
    worker=threading.Thread(target=lambda:callbacks[vlc.EventType.MediaPlayerEncounteredError](None))
    worker.start();worker.join()
    assert fallbacks==[]
    qapp.processEvents()
    assert len(fallbacks)==1 and fallbacks[0][1]==QThread.currentThread()
    assert not engine._vlc_eof_armed
    engine._detach_vlc_start_event()
    assert detached==[vlc.EventType.MediaPlayerPlaying,vlc.EventType.MediaPlayerEncounteredError]


@pytest.mark.parametrize('invalid',['generation','stopped','closed','already_qt'])
def test_stale_or_cancelled_native_error_cannot_start_fallback(observer,qapp,invalid):
    engine,callbacks,_,fallbacks=observer
    engine._watch_vlc_start()
    if invalid=='generation':engine._source_generation+=1
    elif invalid=='stopped':engine._transport_stopped=True
    elif invalid=='closed':engine._closed=True
    else:engine._use_vlc=False
    callbacks[vlc.EventType.MediaPlayerEncounteredError](None)
    qapp.processEvents()
    assert fallbacks==[]


def test_native_error_callback_after_qobject_deletion_is_safe(observer):
    engine,callbacks,_,_=observer
    engine._watch_vlc_start()
    callback=callbacks[vlc.EventType.MediaPlayerEncounteredError]
    engine._detach_vlc_start_event()
    delete(engine)
    callback(None)


@pytest.mark.parametrize('initial',[PlaybackState.STOPPED,PlaybackState.BUFFERING])
def test_explicit_stop_notifies_pending_request_even_if_already_stopped(initial):
    values=[]
    owner=SimpleNamespace(_state=initial,_use_vlc=False,_vlc_mp=None,
        _cancel_vlc_startup=lambda:None,
        cancel_fade=lambda:None,_seek_timer=SimpleNamespace(stop=lambda:None),
        _reset_dsp_state=lambda:None,_player=SimpleNamespace(stop=lambda:None),
        playback_state_changed=SimpleNamespace(emit=values.append))
    def change(state, **kwargs):
        if owner._state==state:return False
        owner._state=state;values.append(int(state));return True
    owner._set_state=change
    AudioEngine.stop(owner)
    assert owner._transport_stopped and values==[int(PlaybackState.STOPPED)]


@pytest.mark.parametrize('message',['VLC не смог воспроизвести источник',
    'Ошибка VLC; источник передан Qt','VLC backend unavailable'])
def test_decoder_handoff_is_not_a_terminal_player_bar_error(fast_window,qtbot,message):
    window,engine,service,calls,_=fast_window
    window._request_playback('https://www.youtube.com/watch?v=abcdefghijk')
    qtbot.waitUntil(lambda:len(engine.calls)==1)
    with patch.object(window._player_bar,'show_error') as display:
        engine.reject(message)
        display.assert_not_called()
    assert len(calls)==1 and len(engine.calls)==1
