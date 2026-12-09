"""Offline characterization of the unchanged VLC watchdog, not a fix certificate.

Native audit: tests/artifacts/vlc_stall_watchdog/report.md. MediaStats can
freeze during PCM too; the rejected candidate and its tests remain artifacts.
"""
from types import SimpleNamespace

import pytest
import audio.engine as audio
from core.cache import StreamInfo
from test_playback_observation import observer


@pytest.fixture
def watched(observer, monkeypatch):
    engine = observer.engine
    engine._state = audio.PlaybackState.PLAYING
    engine._current_info = StreamInfo('fixture', 'https://fixture.invalid/audio',
                                    duration_s=100, transient_url=True)
    engine._vlc_eof_armed = True
    engine._vlc_startup_seen_generation = 7
    engine._vlc_mp.time = engine._vlc_progress_ms = 1000
    values = dict(read_bytes=1000, demux_read_bytes=500,
                  decoded_audio=100, played_abuffers=50)
    reads, failures, eof = [], [], []
    def stats(target):
        reads.append(True)
        for key, value in values.items():
            setattr(target, key, value)
        return True
    media = SimpleNamespace(get_stats=stats, release=lambda: None)
    monkeypatch.setattr(engine._vlc_mp, 'get_media', lambda: media)
    engine.remote_stream_failed.connect(lambda g, r: failures.append((g, r)))
    engine.playback_finished.connect(lambda: eof.append(True))
    return SimpleNamespace(**vars(observer), values=values, reads=reads,
                           failures=failures, eof=eof)


@pytest.mark.parametrize('counter', ['read_bytes', 'demux_read_bytes',
                                     'decoded_audio', 'played_abuffers'])
def test_known_position_only_detector_ignores_alternate_progress(watched, counter):
    watched.engine._poll_vlc()
    watched.clock[0] += 8.1
    watched.values[counter] += 1
    watched.engine._poll_vlc()
    # Explicit characterization of the unresolved defect, never called FIXED.
    assert watched.failures == [(7, 'stall')]
    assert watched.reads == []


def test_local_replacement_cannot_emit_remote_failure(watched):
    watched.engine._poll_vlc()
    watched.engine._current_info = StreamInfo('fixture', '/fixture/local.wav',
                                             duration_s=100, transient_url=False)
    watched.clock[0] += 8.1
    watched.engine._poll_vlc()
    assert watched.failures == []


def test_true_no_progress_timeout_is_bounded_and_once(watched):
    watched.engine._poll_vlc()
    watched.clock[0] += 7.9
    watched.engine._poll_vlc()
    assert watched.failures == []
    watched.clock[0] += .2
    watched.engine._poll_vlc()
    watched.engine._poll_vlc()
    assert watched.failures == [(7, 'stall')]
    assert watched.engine._transport_stopped


def test_position_progress_prevents_timeout(watched):
    for _ in range(20):
        watched.clock[0] += 1
        watched.engine._vlc_mp.time += 1000
        watched.engine._poll_vlc()
    assert watched.failures == []


def test_pause_fifteen_seconds_resume_has_fresh_window(watched):
    watched.engine._poll_vlc()
    watched.engine.pause()
    watched.engine._vlc_mp.state = audio._vlc.State.Paused
    watched.clock[0] += 15
    watched.engine._poll_vlc()
    assert watched.failures == []
    watched.engine.play()
    watched.engine._poll_vlc()
    watched.clock[0] += 7.9
    watched.engine._poll_vlc()
    assert watched.failures == []
    watched.clock[0] += .2
    watched.engine._poll_vlc()
    assert watched.failures == [(7, 'stall')]


@pytest.mark.parametrize('position', [0, 300, 15000, 99000])
def test_seek_settling_does_not_carry_expired_window(watched, position):
    watched.engine._poll_vlc()
    watched.clock[0] += 7.9
    watched.engine.seek_ms(position, immediate=True)
    watched.engine._poll_vlc()
    assert watched.failures == []


def test_known_dead_buffering_gap_is_explicit(watched):
    watched.engine._poll_vlc()
    watched.engine._vlc_mp.state = audio._vlc.State.Buffering
    watched.clock[0] += 30
    watched.engine._poll_vlc()
    # Existing non-Playing reset: a known remaining limitation of this phase.
    assert watched.failures == []
    assert watched.engine._vlc_progress_at == watched.clock[0]


@pytest.mark.parametrize('state', [audio._vlc.State.Opening, audio._vlc.State.Buffering])
def test_unaccepted_startup_is_not_midstream_stall(watched, state):
    watched.engine._vlc_startup_seen_generation = None
    watched.engine._vlc_mp.time = 0
    watched.engine._vlc_mp.state = state
    watched.engine._poll_vlc()
    watched.clock[0] += 30
    watched.engine._poll_vlc()
    assert watched.failures == []


def test_reentrant_next_wins_over_outgoing_poll(watched):
    watched.engine._poll_vlc()
    watched.clock[0] += 8.1
    watched.engine.position_changed.connect(lambda _: setattr(watched.engine, '_source_generation', 8))
    watched.engine._poll_vlc()
    assert watched.failures == []


def test_stop_blocks_late_poll(watched):
    watched.engine._poll_vlc()
    watched.engine.stop()
    watched.clock[0] += 20
    watched.engine._poll_vlc()
    assert watched.failures == []


@pytest.mark.parametrize('state,position,reason', [
    (audio._vlc.State.Ended, 100000, None),
    (audio._vlc.State.Ended, 1000, 'early_eof'),
    (audio._vlc.State.Error, 1000, 'backend'),
])
def test_terminal_events_keep_the_existing_contract(watched, state, position, reason):
    watched.engine._poll_vlc()
    # Normal EOF follows actual elapsed playback, not an implausible jump.
    watched.clock[0] += 100 if reason is None else 8.1
    watched.engine._vlc_mp.state = state
    watched.engine._vlc_mp.time = position
    watched.engine._poll_vlc()
    assert watched.failures == ([] if reason is None else [(7, reason)])
    assert watched.eof == ([True] if reason is None else [])
