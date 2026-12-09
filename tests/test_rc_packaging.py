"""RC storage/metadata contracts; no live providers or native audio devices."""
import importlib
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

from utils import paths

ROOT = Path(__file__).resolve().parents[1]


def test_version_and_gui_entrypoint():
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
    assert project['version'] == '1.0.0rc1'
    module, name = project['gui-scripts']['liteplayer'].split(':')
    assert callable(getattr(importlib.import_module(module), name))


@pytest.mark.parametrize('cwd', ['tmp', 'arbitrary'])
def test_resource_outside_repository(tmp_path, monkeypatch, cwd):
    target = tmp_path / cwd
    target.mkdir()
    monkeypatch.chdir(target)
    assert paths.asset_path('style.qss').is_file()
    assert 'QWidget' in paths.read_asset_text('style.qss')


def test_default_database_and_stats_honor_explicit_profile(tmp_path, monkeypatch):
    from core.database import DatabaseManager
    from core.recommendations import PlayStatsStore
    monkeypatch.setenv('LITEPLAYER_DATA_DIR', str(tmp_path))
    db = DatabaseManager()
    stats = PlayStatsStore()
    assert db.db_path == stats.db_path == tmp_path / 'liteplayer.db'
    assert paths.config_path().parent == tmp_path
    assert paths.covers_cache_dir().is_relative_to(tmp_path)


def test_existing_native_profile_path_preserved(monkeypatch, tmp_path):
    monkeypatch.delenv('LITEPLAYER_DATA_DIR', raising=False)
    monkeypatch.setattr(paths, '_data_dir_override', None)
    monkeypatch.setattr(paths, 'is_portable', lambda: False)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    assert paths.database_path() == tmp_path / '.liteplayer' / 'liteplayer.db'


def test_set_data_dir_isolates_database(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, '_data_dir_override', tmp_path)
    assert paths.database_path() == tmp_path / 'liteplayer.db'


def test_settings_honor_explicit_profile(qapp, tmp_path, monkeypatch):
    from PyQt6.QtCore import QTimer
    import ui.main_window as main
    from test_release_scenarios import SilentEngine, drain
    monkeypatch.setenv('LITEPLAYER_DATA_DIR', str(tmp_path))
    with patch.object(main, 'AudioEngine', SilentEngine), patch.object(main, 'GlobalHotkeys', return_value=None):
        window = main.MainWindow()
        try:
            assert Path(window._settings.fileName()) == tmp_path / 'settings.ini'
            window._settings.setValue('rc_probe', 'preserved')
            window._settings.sync()
            assert (tmp_path / 'settings.ini').is_file()
        finally:
            window._library_service.shutdown()
            window._lyrics_manager.clear()
            window._streamer.shutdown(0)
            window._recommendations.shutdown(0)
            window._discord_rpc.cleanup()
            for timer in window.findChildren(QTimer):
                timer.stop()
            window.deleteLater()
            drain()


def test_optional_imports_absent_safe(tmp_path):
    code = '''
import sys
for name in ('vlc', 'syncedlyrics', 'lyricsgenius', 'pypresence'):
    sys.modules[name] = None
import main
from audio.engine import _VLC_AVAILABLE
from integrations.lyrics_providers import SyncedLyricsProvider
assert callable(main.main)
assert not _VLC_AVAILABLE
assert not SyncedLyricsProvider().available()
'''
    subprocess.run([sys.executable, '-c', code], cwd=ROOT, check=True, timeout=15)


def test_syncedlyrics_avoids_cwd_token_writer():
    import syncedlyrics
    from integrations.lyrics_providers import SyncedLyricsProvider
    observed = {}
    def search(query, allow_plain_format=False, providers=None):
        observed['providers'] = providers
        return '[00:00.00]safe'
    with patch.object(syncedlyrics, 'search', search):
        assert SyncedLyricsProvider().fetch('Title', 'Artist').is_synced
    assert observed['providers'] == ['Lrclib', 'Deezer', 'NetEase', 'Megalobiz', 'Genius']
