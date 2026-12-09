"""RC artwork regression checks: real painter, no network or provider credentials."""
from pathlib import Path
import tomllib
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.sip import delete, isdeleted

from ui.player_bar import PlayerBar
from test_release_scenarios import drain
from ui.appearance import AppearanceState, ThemeMode, resolve_theme


@pytest.fixture
def bar(qapp):
    widget = PlayerBar()
    widget.apply_theme(resolve_theme(AppearanceState()))
    widget.resize(1100, 92)
    widget.show()
    drain()
    yield widget
    if not isdeleted(widget):
        delete(widget)
    drain()


def artwork(color='red'):
    value = QPixmap(56, 56)
    value.fill(QColor(color))
    return value


def painted_center(bar):
    # Complete the existing fade deterministically; no sleeps or network.
    bar._cover._fade_timer.stop()
    bar._cover._opacity = 1.0
    return bar._cover.grab().toImage().pixelColor(28, 28)


def test_accepted_cover_reaches_actual_painter(bar):
    bar.set_cover(artwork())
    assert not bar._cover._source.isNull()
    assert painted_center(bar) == QColor('red')


def test_async_cover_generation_and_url_guards(bar):
    callbacks = []
    with patch('ui.player_bar.CoverLoader.instance') as factory:
        factory.return_value.load_cover.side_effect = lambda url, callback: callbacks.append(callback)
        for url in ('A', 'B', 'A'):
            bar.set_track_info('Title', 'Artist', {'thumbnail': url})
    assert len(callbacks) == 3
    callbacks[2](artwork('blue'))
    key = bar._cover._source.cacheKey()
    callbacks[1](artwork('green'))
    callbacks[0](artwork('red'))  # Same URL, older generation.
    bar.set_cover(artwork('green'), 'B')
    assert bar._cover._source.cacheKey() == key
    assert painted_center(bar) == QColor('blue')


@pytest.mark.parametrize('target', ['label', 'bar'])
def test_late_cover_after_target_deletion_is_safe(bar, target):
    bar.set_track_info('Title', 'Artist', {})
    generation = bar._cover_generation
    url = bar._current_cover_url
    delete(bar._cover if target == 'label' else bar)
    assert isdeleted(bar._cover if target == 'label' else bar)
    bar._update_cover(artwork(), url, generation)
    bar.set_cover(artwork())


@pytest.mark.parametrize('fallback', [None, QPixmap])
def test_cover_fallback_clears_source_and_fade(bar, fallback):
    bar.set_cover(artwork())
    bar.set_cover(fallback() if fallback is QPixmap else fallback)
    assert bar._cover._source.isNull()
    assert not bar._cover._fade_timer.isActive()
    assert painted_center(bar) != QColor('red')


def test_theme_change_preserves_accepted_artwork(bar):
    bar.set_cover(artwork('blue'))
    source = bar._cover._source.cacheKey()
    for mode in ThemeMode:
        bar.apply_theme(resolve_theme(AppearanceState(mode=mode)))
        drain()
        assert bar._cover._source.cacheKey() == source
        assert painted_center(bar) == QColor('blue')


def test_appearance_is_explicit_production_package():
    data = tomllib.loads((Path(__file__).parents[1] / 'pyproject.toml').read_text())
    assert 'ui.appearance' in data['tool']['setuptools']['packages']
