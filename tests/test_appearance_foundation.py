"""Phase 11B.1: pure color contracts and inert native-Qt bootstrap, offline."""

from dataclasses import FrozenInstanceError, fields
import json
import subprocess
import sys
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QObject, QSettings, QThread, QTimer
from PyQt6.QtTest import QSignalSpy
from PyQt6.sip import delete, isdeleted

from ui.appearance import AppearanceState, Pigment, ResolvedTheme, ThemeManager, ThemeMode, resolve_theme
import ui.appearance.manager as manager_module


TOKENS = {
    "bg_deep", "bg_base", "bg_canvas", "bg_surface", "bg_elevated",
    "text_primary", "text_secondary", "text_muted",
    "ink_primary", "ink_secondary", "ink_faint",
    "pigment_primary", "pigment_soft", "pigment_deep",
    "selected_fill", "selected_edge", "hover_fill", "focus_ink", "divider",
    "player_surface", "queue_surface", "button_surface", "button_active",
    "progress_accent", "favorite_active", "playing_marker",
    "error_text", "warning_text", "disabled_text",
}
ACCENTS = {
    "pigment_primary", "pigment_soft", "pigment_deep", "selected_edge",
    "progress_accent", "favorite_active", "playing_marker",
}


def luminance(color):
    channels = [int(color[n:n + 2], 16) / 255 for n in (1, 3, 5)]
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
    return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + .05) / (low + .05)


def test_enum_defaults_and_serializable_values():
    assert [v.value for v in ThemeMode] == ["dark", "light"]
    assert [v.value for v in Pigment] == ["neutral", "moss", "terracotta", "dusty_blue", "ochre"]
    assert json.loads(json.dumps([ThemeMode.DARK, Pigment.DUSTY_BLUE])) == ["dark", "dusty_blue"]
    assert AppearanceState() == AppearanceState(ThemeMode.DARK, Pigment.NEUTRAL)


@pytest.mark.parametrize("mode", list(ThemeMode))
@pytest.mark.parametrize("pigment", list(Pigment))
def test_all_combinations_complete_deterministic_and_contrast(mode, pigment):
    import re
    state = AppearanceState(mode, pigment)
    theme = resolve_theme(state)
    assert theme == resolve_theme(state)
    assert {field.name for field in fields(theme)} == TOKENS
    assert all(isinstance(getattr(theme, name), str) and
               re.fullmatch(r"#[0-9A-F]{6}", getattr(theme, name)) for name in TOKENS)
    assert contrast(theme.text_primary, theme.bg_canvas) >= 4.5
    assert contrast(theme.text_secondary, theme.bg_canvas) >= 4.5
    assert contrast(theme.focus_ink, theme.selected_fill) >= 3
    assert contrast(theme.pigment_primary, theme.selected_fill) >= 3


@pytest.mark.parametrize("mode", list(ThemeMode))
def test_pigments_only_change_accent_contract(mode):
    base = resolve_theme(AppearanceState(mode))
    for pigment in Pigment:
        theme = resolve_theme(AppearanceState(mode, pigment))
        for name in TOKENS - ACCENTS:
            assert getattr(theme, name) == getattr(base, name)
        if pigment is not Pigment.NEUTRAL:
            assert theme.pigment_primary != base.pigment_primary
            assert theme.selected_edge == theme.progress_accent == theme.favorite_active == theme.playing_marker
    moss = resolve_theme(AppearanceState(mode, Pigment.MOSS))
    terra = resolve_theme(AppearanceState(mode, Pigment.TERRACOTTA))
    assert moss.pigment_primary != terra.pigment_primary


@pytest.mark.parametrize("pigment", list(Pigment))
def test_central_pigment_adaptation_and_neutral(pigment):
    dark = resolve_theme(AppearanceState(ThemeMode.DARK, pigment))
    light = resolve_theme(AppearanceState(ThemeMode.LIGHT, pigment))
    assert luminance(dark.pigment_primary) > luminance(light.pigment_primary)
    if pigment is Pigment.NEUTRAL:
        assert dark.pigment_primary == dark.ink_secondary
        assert light.pigment_primary == light.ink_secondary


def test_state_and_tokens_are_immutable():
    state = AppearanceState()
    theme = resolve_theme(state)
    with pytest.raises(FrozenInstanceError):
        state.mode = ThemeMode.LIGHT
    with pytest.raises(FrozenInstanceError):
        theme.text_primary = "#000000"
    assert not hasattr(state, "__dict__") and not hasattr(theme, "__dict__")
    assert isinstance(hash(state), int) and isinstance(hash(theme), int)


@pytest.mark.parametrize("mode,pigment", [("dark", Pigment.NEUTRAL), (True, Pigment.MOSS),
                                         (ThemeMode.DARK, "moss"), (ThemeMode.LIGHT, None)])
def test_state_rejects_untyped_values(mode, pigment):
    with pytest.raises(TypeError):
        AppearanceState(mode, pigment)


@pytest.mark.parametrize("value", [None, {}, "dark", True])
def test_resolver_rejects_non_state(value):
    with pytest.raises(TypeError):
        resolve_theme(value)


def test_resolver_without_application_or_backend():
    # A fresh interpreter proves resolution needs no QApplication/Qt objects.
    subprocess.run([sys.executable, "-c", """
from PyQt6.QtWidgets import QApplication
assert QApplication.instance() is None
from ui.appearance import AppearanceState, resolve_theme
assert resolve_theme(AppearanceState()).bg_canvas == '#181614'
assert QApplication.instance() is None
"""], check=True, timeout=15)


@pytest.fixture
def manager(qapp):
    parent = QObject()
    value = ThemeManager(parent)
    yield value
    if not isdeleted(parent):
        delete(parent)


def test_manager_initial_state_and_read_only_properties(manager):
    assert manager.state == AppearanceState()
    assert manager.theme == resolve_theme(manager.state)
    assert manager.thread() == QThread.currentThread()
    assert manager.findChildren(QTimer) == []
    with pytest.raises(AttributeError):
        manager.state = AppearanceState(ThemeMode.LIGHT)
    with pytest.raises(AttributeError):
        manager.theme = resolve_theme(AppearanceState(ThemeMode.LIGHT))


def test_set_mode_signal(manager):
    themes, pigments = QSignalSpy(manager.themeChanged), QSignalSpy(manager.pigmentChanged)
    manager.set_mode(ThemeMode.LIGHT)
    assert manager.state == AppearanceState(ThemeMode.LIGHT)
    assert manager.theme == resolve_theme(manager.state)
    assert len(themes) == 1 and len(pigments) == 0
    assert themes[0][0] is manager.theme


def test_set_pigment_signal_and_order(manager):
    seen = []
    manager.pigmentChanged.connect(lambda pigment: seen.append(("pigment", pigment, manager.state, manager.theme)))
    manager.themeChanged.connect(lambda theme: seen.append(("theme", theme, manager.state, manager.theme)))
    manager.set_pigment(Pigment.MOSS)
    assert manager.theme.pigment_primary == "#8D9A67"
    assert [row[0] for row in seen] == ["pigment", "theme"]
    assert seen[0][1] is Pigment.MOSS and seen[1][1] is manager.theme
    assert all(row[2] == manager.state and row[3] is manager.theme for row in seen)


def test_no_op_does_not_resolve_or_emit(manager):
    themes, pigments = QSignalSpy(manager.themeChanged), QSignalSpy(manager.pigmentChanged)
    original_state, original_theme = manager.state, manager.theme
    with patch.object(manager_module, "resolve_theme", wraps=resolve_theme) as resolver:
        manager.set_mode(ThemeMode.DARK)
        manager.set_pigment(Pigment.NEUTRAL)
        manager.set_state(AppearanceState())
        resolver.assert_not_called()
    assert len(themes) == len(pigments) == 0
    assert manager.state is original_state and manager.theme is original_theme


def test_atomic_batch_resolves_once_and_all_callbacks_see_final(manager):
    target = AppearanceState(ThemeMode.LIGHT, Pigment.MOSS)
    observed = []
    manager.pigmentChanged.connect(lambda _: observed.append((manager.state, manager.theme)))
    manager.themeChanged.connect(lambda _: observed.append((manager.state, manager.theme)))
    with patch.object(manager_module, "resolve_theme", wraps=resolve_theme) as resolver:
        manager.set_state(target)
        resolver.assert_called_once_with(target)
    assert len(observed) == 2
    assert all(state == target and theme == resolve_theme(target) for state, theme in observed)


@pytest.mark.parametrize("method,value", [("set_mode", "light"), ("set_mode", None),
                                         ("set_pigment", "moss"), ("set_pigment", ThemeMode.DARK),
                                         ("set_state", {}), ("set_state", None)])
def test_invalid_manager_input_keeps_state_and_emits_nothing(manager, method, value):
    themes, pigments = QSignalSpy(manager.themeChanged), QSignalSpy(manager.pigmentChanged)
    before = manager.state, manager.theme
    with pytest.raises(TypeError):
        getattr(manager, method)(value)
    assert (manager.state, manager.theme) == before
    assert not len(themes) and not len(pigments)


def test_resolution_failure_does_not_partially_commit(manager):
    before = manager.state, manager.theme
    themes = QSignalSpy(manager.themeChanged)
    with patch.object(manager_module, "resolve_theme", side_effect=ValueError("resolution failed")):
        with pytest.raises(ValueError, match="resolution failed"):
            manager.set_state(AppearanceState(ThemeMode.LIGHT, Pigment.OCHRE))
    assert (manager.state, manager.theme) == before and len(themes) == 0


def test_owner_thread_guard(manager):
    import threading
    failures = []
    def mutate():
        try:
            manager.set_mode(ThemeMode.LIGHT)
        except RuntimeError as error:
            failures.append(str(error))
    worker = threading.Thread(target=mutate)
    worker.start(); worker.join(timeout=5)
    assert not worker.is_alive() and failures == ["appearance mutations must run on the owner thread"]
    assert manager.state == AppearanceState()


def test_manager_destroyed_with_supplied_parent(qapp):
    parent = QObject()
    owner = ThemeManager(parent)
    assert owner.parent() is parent
    destroyed = QSignalSpy(owner.destroyed)
    delete(parent)
    assert isdeleted(owner) and len(destroyed) == 1


@pytest.fixture
def production_window(qapp, tmp_path, monkeypatch):
    import ui.main_window as main
    from test_release_scenarios import SilentEngine, drain
    from utils.cover_loader import CoverLoader
    monkeypatch.setenv("LITEPLAYER_DATA_DIR", str(tmp_path))
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    legacy = {"volume": 47, "muted": False, "shuffle": False,
              "repeat_mode": 0, "close_to_tray": True, "legacy_unknown": "preserved"}
    seed = main.PlaylistManager()
    seed.set_tracks([
        main.TrackMetadata("Saved A", "Artist", "", "", "saved-a", 123),
        main.TrackMetadata("Saved B", "Artist", "", "", "saved-b", 150),
    ])
    seed.play_at_index(1)
    legacy["queue_state"] = json.dumps({
        "version": 1, "index": 1, "items": [{key: value for key, value in vars(track).items() if key in ("title", "artist", "cover_url", "stream_url", "video_id", "duration_s", "webpage_url", "track_id", "album", "artist_browse_id", "album_browse_id")}
                                                     for track in seed.items],
        "session": seed.session_snapshot(),
    }, ensure_ascii=False)
    delete(seed)
    for key, value in legacy.items():
        settings.setValue(key, value)
    settings.sync()
    with patch.object(main, "QSettings", return_value=settings), \
         patch.object(main, "AudioEngine", SilentEngine), \
         patch.object(main, "GlobalHotkeys", return_value=None), \
         patch.object(CoverLoader, "load_cover"), \
         patch("requests.sessions.Session.request", side_effect=AssertionError("network disabled")):
        window = main.MainWindow()
        window._tick.stop()
        # Appearance starts from the conservatively migrated queue, not its v1 seed.
        legacy['queue_state'] = settings.value('queue_state')
        yield window, settings, legacy
        if isdeleted(window):
            return
        window._library_service.shutdown()
        window._lyrics_manager.clear()
        window._streamer.shutdown(0)
        window._recommendations.shutdown(0)
        window._discord_rpc.cleanup()
        for timer in window.findChildren(QTimer):
            timer.stop()
        window.hide(); window.deleteLater(); drain()


def test_main_window_theme_refresh_preserves_legacy_widgets_and_behavior(production_window, qapp):
    from test_release_scenarios import drain
    from ui.styles import get_default_stylesheet
    window, settings, legacy = production_window
    manager = window._appearance
    assert manager.parent() is window
    assert manager.state == AppearanceState()
    from ui.appearance.surfaces import window_stylesheet
    assert window.styleSheet() == get_default_stylesheet()
    assert window._appearance_settings_content.styleSheet() == window_stylesheet(manager.state.mode)
    assert window._player_bar.height() == 92 and window._sidebar.width() == 84
    assert window._queue_widget.model() is window._queue_page.view.model() is window._queue_model
    assert [track.title for track in window._playlist.items] == ["Saved A", "Saved B"]
    assert window._playlist.current_index == 1 and not window._engine.has_source()
    window.show(); drain()
    before = (window._playlist.session_snapshot(), window._current_track_info,
              window._player_bar.volume_slider.value(), window._stacked_widget.currentIndex(),
              window._lyrics_widget._current_lyrics_data.copy())
    prefs = {key: settings.value(key) for key in settings.allKeys()}
    with patch.object(window._engine, "set_volume") as audio, \
         patch.object(window._engine, "play") as play, \
         patch.object(window._engine, "stop") as stop, \
         patch.object(window._streamer, "search") as search, \
         patch.object(window._library_service, "search") as library, \
         patch.object(window._library_service, "rescan") as scan, \
         patch.object(window._library_store, "tracks") as store, \
         patch.object(window._lyrics_manager, "fetch_lyrics") as lyrics, \
         patch.object(window._recommendations, "request_for_you") as recommendations, \
         patch.object(window._recommendations, "request_similar_to") as similar, \
         patch.object(window._recommendations, "request_mix") as mix:
        for mode in ThemeMode:
            for pigment in Pigment:
                manager.set_state(AppearanceState(mode, pigment))
        assert all(mock.call_count == 0 for mock in
                   (audio, play, stop, search, library, scan, store, lyrics, recommendations, similar, mix))
    assert before == (window._playlist.session_snapshot(), window._current_track_info,
                      window._player_bar.volume_slider.value(), window._stacked_widget.currentIndex(),
                      window._lyrics_widget._current_lyrics_data)
    # Queue is a theme consumer since 11B.5; behavioral guards above remain.
    assert {key: settings.value(key) for key in settings.allKeys()} == prefs
    assert all(settings.value(key) == value for key, value in legacy.items())
    assert not any(key.startswith("appearance/") for key in settings.allKeys())


def test_main_window_close_and_parent_destruction(production_window, qapp, qtbot, monkeypatch):
    from test_release_scenarios import drain
    window, settings, legacy = production_window
    manager = window._appearance
    destroyed = QSignalSpy(manager.destroyed)
    monkeypatch.setattr(qapp, "quit", lambda: None)
    window._close_to_tray = False
    window.show(); window.close()
    qtbot.waitUntil(lambda: window._engine._closed, timeout=5000)
    assert window._shutdown_started and not window.isVisible()
    assert not any(key.startswith("appearance/") for key in settings.allKeys())
    assert settings.value("volume") == legacy["volume"]
    window.deleteLater(); drain()
    assert isdeleted(manager) and len(destroyed) == 1
