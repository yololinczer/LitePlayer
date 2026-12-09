"""Shell routing characterization and scoped appearance regression."""
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QPushButton

from test_appearance_foundation import production_window
from test_release_scenarios import drain

ROUTES = {
    '_nav_dashboard': '_dashboard_page', '_nav_favorites': '_favorites_page',
    '_nav_history': '_history_page', '_nav_artist': '_artist_page',
    '_nav_playlists': '_playlists_page', '_nav_lyrics': '_lyrics_page',
    '_nav_settings': '_settings_page', '_nav_recommendations': '_recommendations_page',
    '_nav_queue': '_queue_page',
}
SIZES = ((1100, 680), (1280, 720), (1440, 900), (1920, 1080))


def evidence_dir():
    value = os.environ.get('LITEPLAYER_SHELL_EVIDENCE_DIR')
    if value:
        directory = Path(value)
        directory.mkdir(parents=True, exist_ok=True)
        return directory


def test_shell_routing_characterization(production_window):
    window, _, _ = production_window
    assert window.minimumWidth() == 1100 and window.minimumHeight() == 680
    assert window._sidebar.width() == 84
    assert len(window._nav_buttons) == 7
    assert len(window._nav_pages) == 9
    assert len(window._sidebar.findChildren(QPushButton)) == 12  # Back/Forward join the existing sidebar.
    assert window._stacked_widget.count() == 12
    assert window._stacked_widget.currentWidget() is window._dashboard_page
    assert window._nav_dashboard.isChecked()
    with patch.object(window, '_refresh_recommendations'):
        for button_name, page_name in ROUTES.items():
            button, page = getattr(window, button_name), getattr(window, page_name)
            assert window._nav_pages[button] is page
            button.click()
            assert window._stacked_widget.currentWidget() is page
            assert button.isChecked()
    window._navigate_to_page(window._library_page)
    assert window._stacked_widget.currentWidget() is window._library_page
    # Characterized legacy behavior: exclusive group retains its last checked
    # button for the Library destination, which is not part of _nav_pages.
    assert window._nav_queue.isChecked()


@pytest.mark.parametrize('width,height', SIZES)
def test_shell_geometry_characterization(production_window, width, height):
    window, _, _ = production_window
    window.resize(width, height)
    window.show(); drain()
    root = window.centralWidget()
    geometry = {}
    for name in ('_sidebar', '_stacked_widget', '_queue_panel', '_player_bar'):
        widget = getattr(window, name)
        rect = widget.rect().translated(widget.mapTo(root, widget.rect().topLeft()))
        assert root.rect().contains(rect)
        geometry[name] = [rect.x(), rect.y(), rect.width(), rect.height()]
    assert window._sidebar.width() == 84
    assert window._queue_panel.width() == 300
    assert window._player_bar.height() == 92
    assert window._stacked_widget.width() == width - 384
    for button in window._sidebar.findChildren(QPushButton):
        assert window._sidebar.rect().contains(button.geometry())
    directory = evidence_dir()
    if directory:
        (directory/f'geometry-{width}x{height}.json').write_text(json.dumps(geometry, indent=2))


def test_capture_shell_screenshots(production_window):
    directory = evidence_dir()
    if directory is None:
        return
    window, _, _ = production_window
    window.resize(1280, 720)
    window.show(); drain()
    for name, page in (('home', window._dashboard_page), ('search', window._dashboard_page),
                       ('library', window._library_page), ('settings', window._settings_page)):
        window._navigate_to_page(page)
        if name == 'search':
            # Existing search UI lives on Dashboard; no new destination is introduced.
            window._dashboard_search.setFocus()
        drain()
        assert window.grab().save(str(directory/f'11b3-dark-{name}.png'))
    window.resize(1100, 680)
    window._navigate_to_page(window._settings_page)
    drain()
    assert window.grab().save(str(directory/'11b3-dark-minimum.png'))
    if hasattr(window, '_wordmark'):
        from ui.appearance import ThemeMode
        window._appearance.set_mode(ThemeMode.LIGHT)
        window.resize(1280, 720)
        drain()
        assert window.grab().save(str(directory/'11b3-light-shell-internal.png'))
        window._appearance.set_mode(ThemeMode.DARK)


def test_shell_stylesheet_scope_is_pure():
    from ui.appearance import AppearanceState, resolve_theme
    from ui.appearance.shell import build_shell_stylesheet
    theme = resolve_theme(AppearanceState())
    assert build_shell_stylesheet(theme) == build_shell_stylesheet(theme)
    for block in build_shell_stylesheet(theme).split('}'):
        if '{' in block:
            selector = block.split('{')[0]
            assert 'appearance' in selector
    assert 'QApplication' not in build_shell_stylesheet(theme)


@pytest.mark.parametrize('pigment_name', ['NEUTRAL', 'MOSS', 'TERRACOTTA', 'DUSTY_BLUE', 'OCHRE'])
def test_dark_pigment_updates_only_shell(production_window, pigment_name):
    from ui.appearance import Pigment, ThemeMode
    window, settings, _ = production_window
    window.show(); drain()
    window._nav_settings.click()
    ids = [id(window._stacked_widget.widget(i)) for i in range(window._stacked_widget.count())]
    before = window._nav_settings.grab().toImage()
    window._appearance.set_pigment(getattr(Pigment, pigment_name))
    assert window._appearance.state.mode is ThemeMode.DARK
    assert window._sidebar._theme is window._appearance.theme
    assert window._nav_settings._theme is window._appearance.theme
    if pigment_name != 'NEUTRAL':
        assert window._nav_settings.grab().toImage() != before
    assert ids == [id(window._stacked_widget.widget(i)) for i in range(window._stacked_widget.count())]
    assert window._stacked_widget.currentWidget() is window._settings_page
    assert window._nav_settings.isChecked()
    assert not any(key.startswith('appearance/') for key in settings.allKeys())


def test_repeated_theme_refresh_no_behavior_or_object_growth(production_window, qapp, record_property):
    from contextlib import ExitStack
    from time import perf_counter
    from PyQt6.QtCore import QObject
    from PyQt6.QtWidgets import QAbstractScrollArea
    from ui.appearance import Pigment, ThemeMode
    from ui.appearance import icons, sketch, texture
    window, settings, _ = production_window
    window.show(); drain()
    window._nav_settings.click()
    window._nav_settings.setFocus(); drain()
    pages = [window._stacked_widget.widget(i) for i in range(window._stacked_widget.count())]
    nav = list(window._shell_nav_buttons)
    widgets = [page for page in pages if page not in (window._queue_page, window._library_page, window._dashboard_page, window._recommendations_page)]  # Migrated appearance consumers.
    styles = [(w.styleSheet(), w.font()) for w in widgets]  # Palette is now intentionally theme-aware (11B.9).
    count = len(window.findChildren(QObject))
    scroll = [(w, w.verticalScrollBar().value(), w.horizontalScrollBar().value())
              for w in window.findChildren(QAbstractScrollArea)]
    queue_state = window._playlist.session_snapshot()
    track = window._current_track_info
    models = (window._queue_widget.model(), window._queue_page.view.model(), window._library_page.table.model())
    settings_before = {key: settings.value(key) for key in settings.allKeys()}
    durations = {'pigment': [], 'mode': []}
    with ExitStack() as stack:
        mocks = [stack.enter_context(patch.object(obj, method)) for obj, methods in (
            (window._engine, ('play', 'pause', 'stop', 'set_volume')),
            (window._playlist, ('set_tracks', 'add_track')),
            (window._streamer, ('search',)),
            (window._library_service, ('search', 'rescan')),
            (window._lyrics_manager, ('fetch_lyrics',)),
            (window._recommendations, ('request_for_you', 'request_similar_to', 'request_mix')),
            (window._play_stats, ('record_play',)),
        ) for method in methods]
        for i in range(100):
            start = perf_counter()
            window._appearance.set_pigment(list(Pigment)[i % 5])
            durations['pigment'].append((perf_counter()-start)*1000)
            start = perf_counter()
            window._appearance.set_mode(ThemeMode.LIGHT if i % 2 == 0 else ThemeMode.DARK)
            durations['mode'].append((perf_counter()-start)*1000)
        assert all(mock.call_count == 0 for mock in mocks)
    assert window._stacked_widget.currentWidget() is window._settings_page
    assert window._nav_settings.isChecked() and qapp.focusWidget() is window._nav_settings
    assert pages == [window._stacked_widget.widget(i) for i in range(window._stacked_widget.count())]
    assert nav == window._shell_nav_buttons
    assert count == len(window.findChildren(QObject))
    assert styles == [(w.styleSheet(), w.font()) for w in widgets]
    assert queue_state == window._playlist.session_snapshot() and track is window._current_track_info
    assert models == (window._queue_widget.model(), window._queue_page.view.model(), window._library_page.table.model())
    assert all((w.verticalScrollBar().value(), w.horizontalScrollBar().value()) == (v, h) for w, v, h in scroll)
    assert settings_before == {key: settings.value(key) for key in settings.allKeys()}
    for cache, limit in ((icons._cache_info(), 128), (texture._cache_info(), 32)):
        assert cache['entries'] <= limit and cache['raster_bytes'] <= 4*1024*1024
    assert sketch._cache_info()['currsize'] <= 256
    evidence = {name: {'mean_ms': sum(values)/len(values), 'max_ms': max(values)}
                for name, values in durations.items()}
    record_property('refresh_performance', evidence)
    print('\nRefresh performance:', evidence)
    directory = evidence_dir()
    if directory:
        (directory/'refresh-performance.json').write_text(json.dumps(evidence, indent=2))


def test_shell_idle_repaint_uses_prepared_tiles(production_window, record_property):
    from time import perf_counter
    from ui.appearance import icons, texture
    window, _, _ = production_window
    window.show(); drain()
    window.grab()
    before = (icons._cache_info()['misses'], texture._cache_info()['misses'])
    with patch('ui.appearance.icons._read_svg', side_effect=AssertionError('paint-time SVG IO')), \
         patch('ui.appearance.shell.get_texture', side_effect=AssertionError('paint-time generation')):
        start = perf_counter()
        for _ in range(100):
            window.grab()
        mean_ms = (perf_counter()-start)*1000/100
    assert before == (icons._cache_info()['misses'], texture._cache_info()['misses'])
    record_property('full_window_capture_ms', mean_ms)
    print('\nFull-window capture ms:', mean_ms)
    directory = evidence_dir()
    if directory:
        (directory/'repaint-performance.json').write_text(json.dumps({'capture_mean_ms': mean_ms}))


@pytest.mark.parametrize('key', [Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_keyboard_navigation_and_accessibility(production_window, qtbot, qapp, key):
    from ui.appearance.shell import NavigationButton
    window, _, _ = production_window
    window.show(); drain()
    for button in window._shell_nav_buttons:
        assert button.accessibleName() and button.toolTip()
        # Qt manages TabFocus inside an exclusive button group; checked buttons
        # and the standalone Equalizer retain the group/standalone tab stops.
        assert button.focusPolicy() != Qt.FocusPolicy.NoFocus
    window._nav_dashboard.setFocus(); drain()
    qtbot.keyClick(window._nav_dashboard, Qt.Key.Key_Tab)
    assert isinstance(qapp.focusWidget(), NavigationButton)
    qtbot.keyClick(qapp.focusWidget(), Qt.Key.Key_Tab, modifier=Qt.KeyboardModifier.ShiftModifier)
    assert qapp.focusWidget() is window._nav_dashboard
    window._nav_settings.setFocus(); drain()
    qtbot.keyClick(window._nav_settings, key)
    assert window._stacked_widget.currentWidget() is window._settings_page
    assert window._nav_settings.isChecked()


def test_focus_and_navigation_states_have_visible_shape(qtbot, qapp, monkeypatch):
    from ui.appearance import AppearanceState, resolve_theme
    from ui.appearance.shell import NavigationButton
    from ui.appearance.paint import token_color
    button = NavigationButton('', asset='home')
    button.resize(64, 44)
    button.setCheckable(True)
    button.apply_theme(resolve_theme(AppearanceState()))
    qtbot.addWidget(button); button.show(); drain()
    monkeypatch.setattr(button, 'underMouse', lambda: False)
    button.clearFocus()
    normal = button.grab().toImage()
    button.setFocus(); drain()
    focused = button.grab().toImage()
    assert normal != focused
    # Focus uses ink color and corner geometry, independently of checked pigment.
    focus_color = token_color(button._theme.focus_ink)
    assert any(focused.pixelColor(x, y) == focus_color for x in range(2, 12) for y in range(2, 12))
    button.clearFocus()
    button.setChecked(True)
    active = button.grab().toImage()
    assert active != normal
    button.setChecked(False)
    monkeypatch.setattr(button, 'underMouse', lambda: True)
    hover = button.grab().toImage()
    button.setDown(True)
    pressed = button.grab().toImage()
    assert pressed != hover and hover != normal
    button.setDown(False); button.setEnabled(False)
    disabled = button.grab().toImage()
    assert disabled != normal


def test_current_dpr_resources_and_wordmark_fit(production_window):
    from PyQt6.QtGui import QFont, QFontMetrics
    window, _, _ = production_window
    window.show(); drain()
    dpr = window.devicePixelRatioF()
    for button in window._shell_nav_buttons:
        if button.asset:
            assert button._icon_dpr == dpr
            for icon in button._icons.values():
                assert icon.devicePixelRatio() == dpr
                assert icon.width() == round(24*dpr)
    assert window._sidebar._tile.devicePixelRatio() == dpr
    assert window.centralWidget()._tile.cacheKey() == window._sidebar._tile.cacheKey()
    font = QFont(window._wordmark.font()); font.setPixelSize(10); font.setWeight(QFont.Weight.DemiBold)
    assert QFontMetrics(font).horizontalAdvance('LitePlayer') <= window._wordmark.width()-8
    directory = evidence_dir()
    if directory:
        (directory/'dpr.json').write_text(json.dumps({'DPR': dpr, 'wordmark_fits': True}))


@pytest.mark.parametrize('scale', ['1', '1.25', '1.5', '2'])
def test_native_qt_scale_subprocess(tmp_path, scale):
    import subprocess
    import sys
    env = os.environ.copy()
    env['QT_SCALE_FACTOR'] = scale
    env['LITEPLAYER_DATA_DIR'] = str(tmp_path/'profile')
    directory = evidence_dir()
    env['LITEPLAYER_SHELL_EVIDENCE_DIR'] = str(directory/f'dpi-{scale}' if directory else tmp_path/'images')
    root = Path(__file__).parents[1]
    result = subprocess.run([sys.executable, '-m', 'pytest', '-q',
        'tests/test_appearance_shell.py::test_shell_geometry_characterization[1100-680]',
        'tests/test_appearance_shell.py::test_capture_shell_screenshots',
        'tests/test_appearance_shell.py::test_current_dpr_resources_and_wordmark_fit'],
        cwd=root, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    info = json.loads((Path(env['LITEPLAYER_SHELL_EVIDENCE_DIR'])/'dpr.json').read_text())
    assert info['DPR'] == float(scale)
