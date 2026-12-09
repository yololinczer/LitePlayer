"""Offline regressions for the native backend behavior observed in Phase 12.2."""

from types import SimpleNamespace

import pytest
from PyQt6.QtMultimedia import QMediaPlayer

from audio.engine import AudioEngine, PlaybackState, VLC_NETWORK_CACHING_MS


class _Signal:
    def __init__(self):
        self.values = []

    def emit(self, *values):
        self.values.append(values)


class _QtPlayer:
    def __init__(self, status, playback):
        self.status = status
        self.playback = playback
        self.position_value = 0

    def mediaStatus(self):
        return self.status

    def playbackState(self):
        return self.playback

    def position(self):
        return self.position_value


def _qt_context(status, playback):
    player = _QtPlayer(status, playback)
    transitions = []
    owner = SimpleNamespace(
        _use_vlc=False, _switching_source=False, _closed=False,
        _source_generation=1, _player=player,
        media_status_changed=_Signal(), status_changed=_Signal(),
        log_message=_Signal(), stalled=_Signal(),
        _restore_audio_levels=lambda: None,
    )
    owner._set_state = lambda state, **_kwargs: transitions.append(state)
    return owner, transitions


def test_qt_playing_then_buffering_then_buffered_restores_confirmed_playback():
    status = QMediaPlayer.MediaStatus.BufferingMedia
    owner, transitions = _qt_context(status, QMediaPlayer.PlaybackState.PlayingState)
    AudioEngine._on_qt_media_status(owner, status)
    assert transitions == [PlaybackState.BUFFERING]

    owner._player.status = QMediaPlayer.MediaStatus.BufferedMedia
    AudioEngine._on_qt_media_status(owner, owner._player.status)
    assert transitions == [PlaybackState.BUFFERING, PlaybackState.PLAYING]


@pytest.mark.parametrize("playback", [
    QMediaPlayer.PlaybackState.PausedState,
    QMediaPlayer.PlaybackState.StoppedState,
])
def test_qt_buffered_does_not_invent_playing_for_paused_or_stopped(playback):
    status = QMediaPlayer.MediaStatus.BufferedMedia
    owner, transitions = _qt_context(status, playback)
    AudioEngine._on_qt_media_status(owner, status)
    assert transitions == []


def test_qt_old_buffered_status_does_not_advance_new_source():
    owner, transitions = _qt_context(
        QMediaPlayer.MediaStatus.LoadingMedia,
        QMediaPlayer.PlaybackState.PlayingState,
    )
    AudioEngine._on_qt_media_status(owner, QMediaPlayer.MediaStatus.BufferedMedia)
    assert transitions == []


def test_qt_seek_recovers_from_buffering_when_native_position_advances():
    owner, transitions = _qt_context(
        QMediaPlayer.MediaStatus.BufferingMedia,
        QMediaPlayer.PlaybackState.PlayingState,
    )
    owner._state = PlaybackState.BUFFERING
    owner._seek_guard_until = 0.0
    owner._qt_last_observed_position = 7000
    owner._player.position_value = 7000
    owner._emit_position = lambda _position: None
    owner._trace_backend_progress = lambda _position: None
    def change(state, **_kwargs):
        transitions.append(state)
        owner._state = state
    owner._set_state = change

    AudioEngine._on_qt_position(owner, 7000)  # optimistic seek notification
    assert transitions == []
    owner._player.position_value = 7085
    AudioEngine._on_qt_position(owner, 7085)
    assert transitions == [PlaybackState.PLAYING]


def test_qt_stalled_or_pre_seek_position_does_not_invent_playing():
    owner, transitions = _qt_context(
        QMediaPlayer.MediaStatus.BufferingMedia,
        QMediaPlayer.PlaybackState.PlayingState,
    )
    owner._state = PlaybackState.BUFFERING
    owner._qt_last_observed_position = 1000
    owner._player.position_value = 1000
    owner._seek_guard_until = 0.0
    owner._emit_position = lambda _position: None
    owner._trace_backend_progress = lambda _position: None
    AudioEngine._on_qt_position(owner, 1000)
    assert transitions == []

    owner._player.position_value = 1085
    owner._seek_guard_until = 1.0
    AudioEngine._on_qt_position(owner, 1085)
    assert transitions == []


def test_position_consumer_replacing_source_cannot_restore_new_source_playing():
    owner, transitions = _qt_context(
        QMediaPlayer.MediaStatus.BufferingMedia,
        QMediaPlayer.PlaybackState.PlayingState,
    )
    owner._state = PlaybackState.BUFFERING
    owner._qt_last_observed_position = 1000
    owner._player.position_value = 1085
    owner._seek_guard_until = 0.0
    traced = []
    owner._trace_backend_progress = traced.append
    def replace_source(_position):
        owner._source_generation += 1
        owner._qt_last_observed_position = 0
    owner._emit_position = replace_source
    AudioEngine._on_qt_position(owner, 1085)
    assert transitions == []
    assert traced == []
    assert owner._qt_last_observed_position == 0


def test_vlc_remote_media_keeps_cache_and_headers_with_single_player():
    class Media:
        def __init__(self):
            self.options = []
            self.released = False

        def add_option(self, option):
            self.options.append(option)

        def release(self):
            self.released = True

    class Instance:
        def __init__(self):
            self.media = []

        def media_new(self, _url):
            media = Media()
            self.media.append(media)
            return media

    class Player:
        def __init__(self):
            self.media = []

        def stop(self):
            pass

        def set_media(self, media):
            self.media.append(media)

        def play(self):
            return 0

    instance, player = Instance(), Player()
    owner = SimpleNamespace(
        _vlc_instance=instance, _vlc_mp=player, _vlc_eof_emitted=False,
        _current_info=SimpleNamespace(http_headers={
            "User-Agent": "LitePlayer-test", "Referer": "http://localhost/test",
        }),
        _trace_event=lambda *_args: None,
        _watch_vlc_start=lambda: None,
        _equalizer=SimpleNamespace(reattach_vlc_player=lambda _player: None),
        _restore_audio_levels=lambda: None,
        _vlc_volume_int=lambda: 20,
        _fallback_to_qt=lambda *_args: pytest.fail("unexpected Qt fallback"),
    )
    AudioEngine._play_stream_vlc(owner, "http://localhost/one.wav")
    AudioEngine._play_stream_vlc(owner, "http://localhost/two.wav")
    assert len(instance.media) == len(player.media) == 2
    assert all(media.released for media in instance.media)
    for media in instance.media:
        assert f":network-caching={VLC_NETWORK_CACHING_MS}" in media.options
        assert ":http-user-agent=LitePlayer-test" in media.options
        assert ":http-referrer=http://localhost/test" in media.options
