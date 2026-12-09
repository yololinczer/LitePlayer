"""Inert rendering building blocks; no providers, internet or native audio."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from math import ceil, isfinite
from pathlib import Path
from time import perf_counter

import pytest
from PyQt6.QtCore import QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QImage, QPainter, QPixmap

from ui.appearance import icons, sketch, texture
from ui.appearance.paint import draw_cached_texture, ink_pen, token_color
from test_appearance_foundation import production_window  # noqa: F401

DPRS = (1, 1.25, 1.5, 2)


def digest(pixmap):
    image = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    return sha256(image.constBits().asstring(image.sizeInBytes())).hexdigest()


@pytest.fixture(autouse=True)
def empty_caches(qapp):
    icons._CACHE.clear()
    texture._CACHE.clear()
    sketch._path.cache_clear()
    yield
    icons._CACHE.clear()
    texture._CACHE.clear()
    sketch._path.cache_clear()


def icon(**kwargs):
    return icons.get_icon(kwargs.pop('name', 'play'), size=kwargs.pop('size', QSize(24, 24)),
                          dpr=kwargs.pop('dpr', 1), color=kwargs.pop('color', '#B77761'), **kwargs)


def tile(**kwargs):
    return texture.get_texture(kwargs.pop('material', texture.CanvasMaterial.DARK),
                               base_color=kwargs.pop('base_color', '#292725'),
                               dpr=kwargs.pop('dpr', 1), **kwargs)


def render_path(kind, dpr=1):
    pixmap = QPixmap(ceil(64*dpr), ceil(32*dpr))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        sketch.draw_path(painter, kind, QRectF(3, 3, 58, 26), color='#B77761', dpr=dpr)
    finally:
        painter.end()
    return pixmap


@pytest.mark.parametrize('name', sorted(icons.ICON_NAMES))
def test_trusted_assets_load_render_and_tint(name):
    data = icons._read_svg(name)
    assert b'#FFF8EA' in data and b'<svg' in data
    image = icon(name=name, color='#CC4422').toImage()
    visible = [image.pixelColor(x, y) for y in range(image.height())
               for x in range(image.width()) if image.pixelColor(x, y).alpha() > 150]
    # Premultiplied antialiasing can round channels by one on alpha conversion.
    assert visible and all(abs(channel - expected) <= 1 for c in visible
                           for channel, expected in zip((c.red(), c.green(), c.blue()), (204, 68, 34)))


@pytest.mark.parametrize('dpr', DPRS)
def test_icon_hidpi_complete_logical_geometry(dpr):
    p = icon(dpr=dpr, size=QSize(25, 25))
    assert p.size() == QSize(ceil(25*dpr), ceil(25*dpr))
    assert p.devicePixelRatio() == dpr
    # The complete triangle remains centered rather than being clipped at high DPR.
    image = p.toImage()
    visible = [(x/dpr, y/dpr) for y in range(p.height()) for x in range(p.width())
               if image.pixelColor(x, y).alpha() > 150]
    assert min(x for x, y in visible) >= 5
    assert max(x for x, y in visible) <= 23
    assert min(y for x, y in visible) >= 2
    assert max(y for x, y in visible) <= 22


def test_icon_cache_key_copy_and_eviction():
    first = icon()
    assert icon().cacheKey() == first.cacheKey()
    first.fill(Qt.GlobalColor.transparent)
    assert digest(icon()) != digest(first)
    for kwargs in ({'state': 'hover'}, {'dpr': 1.25}, {'size': QSize(25, 24)},
                   {'color': '#FF0000'}, {'name': 'pause'}):
        icon(**kwargs)
    assert icons._cache_info()['entries'] == 6
    for i in range(150):
        icon(color=f'#{i:06x}')
    assert icons._cache_info()['entries'] == 128
    before = icons._cache_info()['misses']
    icon(color='#000000')
    assert icons._cache_info()['misses'] == before + 1


@pytest.mark.parametrize('name', ('../play', '/tmp/foo.svg', 'https://x/y.svg', '', None))
def test_icon_rejects_unknown_names(name):
    with pytest.raises(ValueError, match='identifier'):
        icon(name=name)


@pytest.mark.parametrize('kwargs', ({'dpr': float('nan')}, {'dpr': 0},
                                    {'size': QSize(0, 24)}, {'size': QSize(2048, 2048)},
                                    {'color': 'red'}, {'state': object()}))
def test_icon_invalid_geometry_color_state(kwargs):
    with pytest.raises(ValueError):
        icon(**kwargs)


@pytest.mark.parametrize('data', (None, b'<not-an-svg/>'))
def test_missing_or_invalid_asset_safe_cached_placeholder(monkeypatch, caplog, data):
    def missing(name):
        if data is None:
            raise FileNotFoundError(name)
        return data
    monkeypatch.setattr(icons, '_read_svg', missing)
    p = icon()
    assert not p.isNull()
    assert all(p.toImage().pixelColor(x, y).alpha() == 0
               for y in range(p.height()) for x in range(p.width()))
    assert len(caplog.records) == 1
    assert icon().cacheKey() == p.cacheKey()
    assert len(caplog.records) == 1


@pytest.mark.parametrize('kind', sorted(sketch.PRIMITIVES))
@pytest.mark.parametrize('dpr', DPRS)
def test_paths_finite_nonempty_small_zero_and_copy(kind, dpr):
    for w, h in ((64, 24), (.1, .2), (1, 1)):
        p = sketch.build_path(kind, w, h, dpr=dpr)
        assert not p.isEmpty()
        assert all(isfinite(getattr(p.elementAt(i), axis))
                   for i in range(p.elementCount()) for axis in ('x', 'y'))
        assert p.boundingRect().left() >= 0 and p.boundingRect().right() <= w + 1e-9
        assert p.boundingRect().top() >= 0 and p.boundingRect().bottom() <= h + 1e-9
        original = p.elementCount()
        p.lineTo(999, 999)
        assert sketch.build_path(kind, w, h, dpr=dpr).elementCount() == original
    assert sketch.build_path(kind, 0, 10, dpr=dpr).isEmpty()
    assert sketch.build_path(kind, 10, 0, dpr=dpr).isEmpty()


@pytest.mark.parametrize('args', (('unknown', 1, 1, 1), ('circle', float('nan'), 1, 1),
                                  ('circle', 1, float('inf'), 1), ('circle', -1, 1, 1),
                                  ('circle', 1, 1, float('nan'))))
def test_paths_invalid_input(args):
    with pytest.raises(ValueError):
        sketch.build_path(*args[:3], dpr=args[3])


def test_path_cache_bounded_and_thread_independent():
    for i in range(300):
        sketch.build_path('underline', i, 2)
    assert sketch._cache_info()['currsize'] == 256
    with ThreadPoolExecutor(1) as pool:
        p = pool.submit(sketch.build_path, 'brackets', 32, 16).result()
    assert not p.isEmpty()


@pytest.mark.parametrize('dpr', DPRS)
@pytest.mark.parametrize('material', list(texture.CanvasMaterial))
def test_texture_dimensions_subtle_grain_warmup_and_copy(material, dpr):
    p = tile(material=material, dpr=dpr)
    assert p.size() == QSize(ceil(64*dpr), ceil(64*dpr))
    assert p.devicePixelRatio() == dpr
    colors = {p.toImage().pixelColor(x, y).name() for x in range(p.width()) for y in range(p.height())}
    assert 1 < len(colors) <= 6
    for unused in range(100):
        assert tile(material=material, dpr=dpr).cacheKey() == p.cacheKey()
    assert texture._cache_info()['misses'] == 1
    assert texture._cache_info()['entries'] == 1
    p.fill(Qt.GlobalColor.red)
    assert digest(p) != digest(tile(material=material, dpr=dpr))


def test_texture_key_and_zero_intensity():
    base = digest(tile())
    assert digest(tile(material=texture.CanvasMaterial.LIGHT)) != base
    assert digest(tile(base_color='#302820')) != base
    assert digest(tile(intensity=2)) != base
    assert tile(tile_size=32).size() == QSize(32, 32)
    solid = tile(intensity=0).toImage()
    assert all(solid.pixelColor(x, y).name() == '#292725' for y in range(64) for x in range(64))
    assert texture._cache_info()['entries'] == 6


@pytest.mark.parametrize('kwargs', ({'tile_size': 0}, {'tile_size': 2**32},
                                    {'tile_size': True}, {'intensity': -1},
                                    {'intensity': float('nan')}, {'dpr': 0},
                                    {'material': 'dark_canvas'}, {'base_color': '#GGGGGG'}))
def test_texture_invalid_inputs(kwargs):
    with pytest.raises((ValueError, TypeError)):
        tile(**kwargs)


def test_raster_entry_and_memory_bounds():
    for i in range(40):
        tile(base_color=f'#{i:06x}', tile_size=16)
    assert texture._cache_info()['entries'] == 32
    # Two 4-MiB textures cannot coexist; raster bytes, not only entry count, evict.
    for i in range(3):
        tile(base_color=f'#{i:06x}', tile_size=256, dpr=4)
    assert texture._cache_info()['entries'] == 1
    assert texture._cache_info()['raster_bytes'] == 4*1024*1024
    for i in range(3):
        icon(size=QSize(1024, 1024), color=f'#{i:06x}')
    assert icons._cache_info()['entries'] == 1
    assert icons._cache_info()['raster_bytes'] == 4*1024*1024


@pytest.mark.parametrize('helper', (icon, tile))
def test_raster_worker_thread_rejected_before_qpixmap(helper):
    with ThreadPoolExecutor(1) as pool:
        with pytest.raises(RuntimeError, match='GUI application thread'):
            pool.submit(helper).result()


@pytest.mark.parametrize('dpr', DPRS)
@pytest.mark.parametrize('primitive', ('icon', 'underline', 'brackets', 'playing', 'circle', 'wash', 'separator', 'texture'))
def test_100_actual_redraws_one_hash(primitive, dpr):
    hashes = set()
    for unused in range(100):
        # Fresh raster creation on each iteration checks generators, not only cache hits.
        if primitive == 'icon':
            icons._CACHE.clear()
            p = icon(dpr=dpr)
        elif primitive == 'texture':
            texture._CACHE.clear()
            p = tile(dpr=dpr)
        else:
            sketch._path.cache_clear()
            p = render_path(primitive, dpr)
        hashes.add(digest(p))
    assert len(hashes) == 1


def test_paint_boundary_preserves_painter_and_uses_prepared_tile():
    p = QPixmap(128, 128)
    p.fill(Qt.GlobalColor.transparent)
    prepared = tile()
    painter = QPainter(p)
    before = (painter.pen(), painter.brush(), painter.transform(), painter.renderHints())
    sketch.draw_path(painter, 'wash', QRectF(4, 4, 30, 20), color='#8D9A67', dpr=1)
    assert (painter.pen(), painter.brush(), painter.transform(), painter.renderHints()) == before
    draw_cached_texture(painter, QRect(40, 40, 64, 64), prepared)
    painter.end()
    assert texture._cache_info()['misses'] == 1
    assert p.toImage().pixelColor(50, 50).alpha() == 255
    assert ink_pen('#FFFFFF', 2).widthF() == 2
    with pytest.raises(ValueError):
        token_color('rgb(1,2,3)')


def test_production_window_unaffected_by_primitives(production_window, qapp):
    from test_release_scenarios import drain
    window, settings, legacy = production_window
    window.show()
    drain()
    before_image = window.grab().toImage()
    before_settings = {key: settings.value(key) for key in settings.allKeys()}
    before_queue = window._playlist.session_snapshot()
    for dpr in DPRS:
        for name in icons.ICON_NAMES:
            icon(name=name, dpr=dpr)
        for kind in sketch.PRIMITIVES:
            render_path(kind, dpr)
        for material in texture.CanvasMaterial:
            tile(material=material, dpr=dpr)
    assert window.grab().toImage() == before_image
    assert {key: settings.value(key) for key in settings.allKeys()} == before_settings
    assert window._playlist.session_snapshot() == before_queue
    assert not window._engine.has_source()
    # Existing widgets have no consumer imports; appearance modules remain inert.
    root = Path(__file__).parents[1]
    for source in (root / 'ui').glob('*.py'):
        if source.name == 'main_window.py':
            continue  # Phase 11B.3 shell is now the first intentional consumer.
        text = source.read_text()
        assert not any(f'ui.appearance.{module}' in text for module in ('icons', 'sketch', 'texture', 'paint'))
        assert 'from ui.appearance import icons' not in text


def test_cached_performance_evidence(tmp_path, record_property):
    icon(); tile(); sketch.build_path('underline', 64, 4)
    measurements = {}
    for name, operation in (
        ('cached_icon', icon), ('cached_texture', tile),
        ('cached_path', lambda: sketch.build_path('underline', 64, 4)),
        ('isolated_draw', lambda: render_path('brackets')),
    ):
        start = perf_counter()
        for unused in range(1000):
            operation()
        measurements[name] = (perf_counter()-start)*1000/1000
    record_property('mean_ms', measurements)
    print('\nPrimitive mean ms:', measurements)
    assert icons._cache_info()['misses'] == 1 and texture._cache_info()['misses'] == 1


def test_raster_without_gui_application_fails_safely(tmp_path):
    import subprocess
    import sys
    code = '''
from PyQt6.QtCore import QSize
from ui.appearance.icons import get_icon
from ui.appearance.texture import CanvasMaterial, get_texture
for callback in (
    lambda: get_icon('play', size=QSize(24, 24), dpr=1, color='#FFFFFF'),
    lambda: get_texture(CanvasMaterial.DARK, base_color='#292725', dpr=1),
):
    try:
        callback()
    except RuntimeError as exc:
        assert 'GUI application thread' in str(exc)
    else:
        raise AssertionError('QPixmap created without GUI application')
'''
    subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).parents[1],
                   check=True, timeout=15)


def test_installed_wheel_resources_render_outside_checkout(tmp_path, record_property):
    """Install only the built app; reuse existing Qt binaries, never download deps."""
    import json
    import os
    import shutil
    import subprocess
    import sys
    import sysconfig
    import venv
    import zipfile

    root = Path(__file__).parents[1]
    staging = tmp_path / 'build'
    staging.mkdir()
    for name in ('audio', 'core', 'integrations', 'services', 'ui', 'utils', 'assets'):
        shutil.copytree(root/name, staging/name, ignore=shutil.ignore_patterns('__pycache__'))
    for name in ('main.py', 'cache_manager.py', 'README.md', 'pyproject.toml', 'MANIFEST.in', 'requirements.txt'):
        shutil.copy2(root/name, staging/name)
    shutil.copytree(root/'native', staging/'native', ignore=shutil.ignore_patterns(
        'target', 'tests', 'examples', '__pycache__'))
    result = subprocess.run([sys.executable, '-c',
                             "from setuptools.build_meta import build_wheel; build_wheel('.')"],
                            cwd=staging, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr
    (tmp_path/'wheel-build.log').write_text(result.stdout + result.stderr)
    record_property('appearance_package_warning', "Package 'ui.appearance' is absent" in result.stderr)
    wheel = next(staging.glob('*.whl'))
    with zipfile.ZipFile(wheel) as archive:
        members = set(archive.namelist())
        for module in ('__init__', 'manager', 'state', 'tokens', '_cache', 'paint', 'icons', 'sketch', 'texture', 'shell', 'player', 'track', 'library', 'search', 'states', 'context', 'lyrics', 'home', 'recommendations', 'settings', 'controls', 'surfaces', 'background', 'background_storage', 'background_worker', 'canvas', 'canvas_dialog'):
            assert f'ui/appearance/{module}.py' in members
        assert not any(name.startswith(('prototypes/', 'tests/')) or 'custom-draft.png' in name for name in members)
        for name in icons.ICON_NAMES:
            assert f'assets/icons/handdrawn/{name}.svg' in members
    environment = tmp_path/'installed'
    venv.EnvBuilder(with_pip=False).create(environment)
    executable = environment/'bin/python'
    env = os.environ.copy()
    env.pop('PYTHONPATH', None)
    install = subprocess.run([sys.executable, '-m', 'pip', '--python', str(executable),
                              'install', '--no-index', '--no-deps', str(wheel)],
                             cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert install.returncode == 0, install.stderr
    # Share only the existing native Qt package; no editable-project .pth files.
    site = Path(subprocess.check_output([str(executable), '-c',
                "import sysconfig; print(sysconfig.get_path('purelib'))"], cwd=tmp_path, env=env, text=True).strip())
    (site/'PyQt6').symlink_to(Path(sysconfig.get_path('purelib'))/'PyQt6', target_is_directory=True)
    smoke = '''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QSize
import ui.appearance
from ui.appearance import library, search, states, context, lyrics, home, recommendations, settings, controls, surfaces, background, background_storage, background_worker, canvas, canvas_dialog
from ui.appearance.icons import ICON_NAMES, _read_svg, get_icon
from ui.appearance.sketch import build_path
from ui.appearance.texture import CanvasMaterial, get_texture
assert Path(ui.appearance.__file__).is_relative_to(Path(sys.prefix))
assert not any('Документы/liteplayer' in entry for entry in sys.path)
app = QApplication([])
for name in ICON_NAMES:
    assert b'<svg' in _read_svg(name)
    p = get_icon(name, size=QSize(24, 24), dpr=1.5, color='#B77761')
    assert not p.isNull() and p.devicePixelRatio() == 1.5
    assert any(p.toImage().pixelColor(x, y).alpha() for x in range(p.width()) for y in range(p.height()))
assert not build_path('circle', 24, 24).isEmpty()
assert not get_texture(CanvasMaterial.LIGHT, base_color='#F0EADC', dpr=2).isNull()
editor=canvas.CanvasEditor(ui.appearance.ThemeManager())
editor.begin_stroke(__import__('PyQt6.QtCore',fromlist=['QPointF']).QPointF(20,20))
editor.end_stroke()
assert not editor.grab().isNull() and editor.image.size()==QSize(960,540)
print('installed import / CanvasEditor render / 18 SVG loads: PASS')
'''
    result = subprocess.run([str(executable), '-c', smoke], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    record_property('installed_resource_result', result.stdout.strip())
    # Persist compact verification evidence outside runtime sources.
    (tmp_path/'installed-result.json').write_text(json.dumps({
        'build': 'PASS', 'install': 'PASS', 'smoke': result.stdout.strip(),
        'qt_dependency': 'existing native PyQt6 reused; no editable project path',
    }, indent=2))
