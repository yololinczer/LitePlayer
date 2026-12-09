"""Deterministic memory ownership checks; no machine-dependent RSS asserts."""
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]


def isolated(code, tmp_path):
    environment = dict(os.environ, LITEPLAYER_DATA_DIR=str(tmp_path), QT_QPA_PLATFORM='offscreen')
    result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=environment,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_native_equalizer_does_not_load_unused_pcm_dependencies(tmp_path):
    isolated('''
import importlib.abc,sys
class BlockHeavy(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'numpy','scipy'}:
            raise AssertionError('Eager PCM dependency: '+fullname)
sys.meta_path.insert(0,BlockHeavy())
from PyQt6.QtCore import QCoreApplication
app=QCoreApplication([])
from audio.equalizer import EqualizerManager
manager=EqualizerManager()
assert 'numpy' not in sys.modules and 'scipy' not in sys.modules
''', tmp_path)


def test_pcm_first_use_still_loads_and_processes_audio(tmp_path):
    isolated('''
import sys
from audio.equalizer import DSPEqualizerBackend,dsp_available
assert 'numpy' not in sys.modules and 'scipy' not in sys.modules
dsp=DSPEqualizerBackend(auto_preamp=False)
assert dsp_available()
import numpy as np
x=np.linspace(-.25,.25,1024,dtype=np.float32)
assert np.allclose(dsp.process(x),x,atol=1e-6)
dsp.set_band_gain(4,6)
y=dsp.process(x)
assert y.shape==x.shape and y.dtype==x.dtype and np.isfinite(y).all()
assert np.max(np.abs(y))<=1
dsp.bypass(True)
assert np.array_equal(dsp.process(x),x)
''', tmp_path)


def test_missing_optional_dsp_dependency_keeps_native_path_usable(tmp_path):
    isolated('''
import importlib.abc,sys
class Missing(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0]=='numpy':raise ImportError('isolated missing numpy')
sys.meta_path.insert(0,Missing())
from audio.equalizer import dsp_available,DSPEqualizerBackend,EqualizerManager
manager=EqualizerManager()
assert dsp_available() is False
try:DSPEqualizerBackend()
except RuntimeError as error:assert 'numpy/scipy' in str(error)
else:raise AssertionError('Missing DSP dependencies must not construct backend')
''', tmp_path)


def pixmap(size=16, dpr=1):
    from PyQt6.QtGui import QPixmap, QColor
    image = QPixmap(size, size)
    image.fill(QColor('#594628'))
    image.setDevicePixelRatio(dpr)
    return image


def test_cover_cache_byte_bound_preserves_lru_and_displayed_copy(qapp):
    from utils.cover_loader import _PixmapCache
    from PyQt6.QtGui import QPixmap
    cache = _PixmapCache(2 * 16 * 16 * 4)
    cache['a'] = pixmap()
    displayed = QPixmap(cache['a'])
    cache['b'] = pixmap()
    cache['a'] = cache.pop('a')  # Same recency operation as load_cover().
    cache['c'] = pixmap()
    assert list(cache) == ['a', 'c']
    assert cache.bytes <= cache.budget
    assert displayed.cacheKey() == cache['a'].cacheKey()
    cache.clear()
    assert cache.bytes == 0 and not cache
    assert not displayed.isNull() and displayed.width() == 16


def test_cover_replacement_pop_and_clear_keep_byte_accounting(qapp):
    from utils.cover_loader import _PixmapCache
    cache = _PixmapCache(4096)
    cache['a'] = pixmap(16)
    cache['a'] = pixmap(24)
    assert cache.bytes == 24 * 24 * 4
    assert cache.pop('missing', None) is None
    assert cache.bytes == 24 * 24 * 4
    cache.pop('a')
    assert cache.bytes == 0
    with pytest.raises(KeyError):
        cache.pop('missing')
    cache.clear()
    assert cache.bytes == 0


def test_standard_cover_capacity_remains_64_and_is_not_downscaled(qapp):
    from utils.cover_loader import _PixmapCache
    cache = _PixmapCache()
    for i in range(100):
        cache[str(i)] = pixmap(512)
    assert len(cache) == 64
    assert cache.bytes == 64 * 1024 * 1024
    assert '0' not in cache and cache['99'].width() == 512


def test_oversized_cover_still_dispatched_unchanged(qapp):
    from utils.cover_loader import CoverLoader, _PixmapCache
    loader = CoverLoader()
    loader._cache = _PixmapCache(1024)
    received = []
    loader._pending['big'] = [received.append]
    image = pixmap(32, 2)
    loader._resolve('big', image)
    assert received == [image]
    assert not loader._cache and not loader._pending
    assert received[0].width() == 32 and received[0].devicePixelRatio() == 2
    assert received[0].toImage().pixelColor(0, 0).name() == '#594628'


def test_evicted_cover_is_read_from_existing_disk_without_network(qapp, tmp_path):
    from utils.cover_loader import CoverLoader, _PixmapCache
    from PyQt6.QtCore import QBuffer, QIODevice
    loader = CoverLoader()
    loader._disk_dir = tmp_path
    loader._cache = _PixmapCache(1024)
    image = pixmap()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, 'PNG')
    loader._save_to_disk('a', bytes(buffer.data()))
    buffer.close()
    loader._resolve('a', image)
    loader._resolve('b', pixmap())
    assert 'a' not in loader._cache
    loader._fetch = lambda *args, **kwargs: pytest.fail('Disk hit must not redownload')
    received = []
    loader.load_cover('a', received.append)
    assert received and received[0].width() == 16
    assert received[0].toImage().pixelColor(0, 0).name() == '#594628'


def test_dead_cover_callback_does_not_interrupt_real_qt_dispatch(qapp):
    from utils.cover_loader import CoverLoader
    from PyQt6.QtWidgets import QLabel
    from PyQt6.sip import delete
    loader = CoverLoader()
    label = QLabel()
    received = []
    loader._pending['a'] = [lambda image: label.setPixmap(image), received.append]
    delete(label)
    image = pixmap()
    loader._resolve('a', image)
    assert received == [image] and not loader._pending
