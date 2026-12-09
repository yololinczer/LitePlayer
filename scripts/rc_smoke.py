"""Run with an installed wheel's Python, outside the checkout.

Default: import/resources/storage. --gui-smoke: native Qt window/event loop,
with a silent test engine (does NOT certify native audio or real providers).
All writes require an explicit disposable LITEPLAYER_DATA_DIR.
"""
import argparse
import hashlib
import importlib
import importlib.metadata
import os
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--gui-smoke', action='store_true')
args = parser.parse_args()
assert os.environ.get('LITEPLAYER_DATA_DIR'), 'Set a disposable LITEPLAYER_DATA_DIR'
import main
from utils.paths import asset_path, data_root, package_root
root = package_root()
assert root != Path(__file__).resolve().parents[1], 'Expected installed wheel, not checkout'
assert 'site-packages' in str(root)
assert importlib.metadata.version('liteplayer') == '1.0.0rc1'
ep = next(ep for ep in importlib.metadata.distribution('liteplayer').entry_points if ep.name == 'liteplayer')
assert ep.group == 'gui_scripts' and ep.load() is main.main
for module in ('audio.engine', 'core.local_library', 'services.library_service',
               'integrations.lyrics_providers', 'ui.library_view', 'ui.queue_view'):
    assert Path(importlib.import_module(module).__file__).resolve().is_relative_to(root)
assert asset_path('style.qss').is_file()
assert not data_root().is_relative_to(root)
from core.database import DatabaseManager
from core.recommendations import PlayStatsStore
DatabaseManager()
PlayStatsStore()


def payload():
    files = [root / 'main.py', root / 'cache_manager.py']
    for name in ('assets', 'audio', 'core', 'integrations', 'services', 'ui', 'utils'):
        files.extend((root / name).rglob('*'))
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files
            if p.is_file() and '__pycache__' not in p.parts}

before = payload()
if args.gui_smoke:
    from PyQt6.QtCore import QObject, QTimer
    module = main.ui.main_window
    class SilentEngine(module.AudioEngine):
        def __init__(self, parent=None, equalizer_controller=None):
            QObject.__init__(self, parent)
            self._volume, self._muted = 0.8, False
        def set_volume(self, value): self._volume = value
        def volume(self): return self._volume
        def set_muted(self, value): self._muted = value
        def is_muted(self): return self._muted
        def has_source(self): return False
        def stop(self): pass
        def cancel_fade(self): pass
        def cleanup(self): pass
        def position_ms(self): return 0
        def duration_ms(self): return 0
        def position(self): return 0
        def duration(self): return 0
        @property
        def backend(self): return 'qt'
    original = module.MainWindow
    class SmokeWindow(original):
        def __init__(self):
            super().__init__()
            assert Path(self._settings.fileName()).parent == data_root()
            QTimer.singleShot(250, self._quit_application)
    module.AudioEngine = SilentEngine
    module.GlobalHotkeys = lambda *a, **kw: None
    module.MainWindow = SmokeWindow
    assert main.main() == 0
    assert (data_root() / 'settings.ini').is_file()
assert payload() == before, 'Runtime modified installed package'
print('PASS: installed imports/resources/storage/entrypoint' +
      ('/Qt window and shutdown (silent engine)' if args.gui_smoke else ''))
