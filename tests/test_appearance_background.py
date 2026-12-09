"""11B.10: finite offline raster jobs, real settings and production consumers."""
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic
import json
import os
import struct
import zlib

import pytest
from PyQt6.QtCore import QBuffer, QIODevice, QSettings, QSize, QThreadPool, Qt
from PyQt6.QtGui import QColor, QImage, QImageReader
from PyQt6.QtWidgets import QWidget, QFileDialog
from PyQt6.QtTest import QTest, QSignalSpy
from PyQt6.sip import delete, isdeleted
from ui.appearance import AppearanceState, ThemeManager, ThemeMode, Pigment
from ui.appearance.state import BackgroundMode, BackgroundScaling
from ui.appearance.settings import load_appearance, save_appearance, AppearanceSettingsController, BACKGROUND_PATH_KEY
from ui.appearance.background_storage import BackgroundStorage, decode_image, MAX_ENCODED
from ui.appearance.background import BackgroundController, BackgroundRenderer, compose, effective_opacity, image_geometry, CACHE_BUDGET
from ui.appearance.texture import get_texture, CanvasMaterial
from test_appearance_foundation import production_window, contrast
from test_release_scenarios import drain


def wait_until(predicate, timeout=8):
    deadline = monotonic()+timeout
    while not predicate() and monotonic() < deadline:
        QTest.qWait(10)
    assert predicate(), 'Background job did not settle'
    drain()


def picture(path, color='#E75336', size=QSize(360, 240), fmt='PNG'):
    image = QImage(size, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    assert image.save(str(path), fmt)
    return path


@pytest.fixture
def background(qapp, tmp_path):
    manager = ThemeManager()
    settings = QSettings(str(tmp_path/'settings.ini'), QSettings.Format.IniFormat)
    owner = BackgroundController(manager, settings, storage=BackgroundStorage(tmp_path/'owned'))
    shell = QWidget(); shell.resize(640, 360)
    page = QWidget(shell); page.setGeometry(shell.rect())
    owner.renderer.attach(shell, [page]); shell.show(); drain()
    yield owner, manager, settings, shell, page
    owner.shutdown()
    wait_until(owner.is_idle)
    shell.hide(); delete(shell); delete(owner); delete(manager)


def import_ready(owner, path):
    owner.request(path)
    wait_until(lambda: owner.is_idle() and not owner.renderer._timer.isActive())
    wait_until(lambda: owner.renderer.raster is not None)


@pytest.mark.parametrize('fmt,suffix', [('PNG','png'),('JPEG','jpg'),('WEBP','webp')])
def test_formats_owned_copy_and_external_untouched(background, tmp_path, fmt, suffix):
    if fmt.lower().encode() not in {bytes(v) for v in QImageReader.supportedImageFormats()}:
        pytest.skip('Qt decoder unavailable: '+fmt)
    owner, manager, settings, _, _ = background
    source = picture(tmp_path/('original.'+suffix), fmt=fmt)
    before = source.read_bytes()
    import_ready(owner, source)
    assert manager.state.background_mode is BackgroundMode.IMPORTED
    assert owner.storage.owns(owner.path) and Path(owner.path).is_file()
    assert settings.value(BACKGROUND_PATH_KEY) == owner.path
    assert source.read_bytes() == before
    source.unlink()
    image, _ = decode_image(owner.path)
    assert not image.isNull()


@pytest.mark.parametrize('size', [QSize(32,32), QSize(500,1500), QSize(3000,1000), QSize(1920,1080)])
def test_normalization_preserves_aspect(tmp_path, size):
    source = picture(tmp_path/'shape.png', size=size)
    image, timing = decode_image(source)
    assert image.width() <= 1920 and image.height() <= 1080
    assert abs(image.width()/image.height()-size.width()/size.height()) < .005
    assert timing['source_size'] == [size.width(), size.height()]


def test_limits_reject_before_read_or_decode(tmp_path, monkeypatch):
    path = tmp_path/'huge.png'
    with path.open('wb') as handle:
        handle.truncate(MAX_ENCODED+1)
    monkeypatch.setattr(QImageReader, 'read', lambda self: pytest.fail('Must reject before decode'))
    with pytest.raises(ValueError, match='25'):
        decode_image(path)
    def chunk(kind, payload):
        return struct.pack('>I', len(payload))+kind+payload+struct.pack('>I', zlib.crc32(kind+payload))
    path.write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',4100,4000,8,6,0,0,0))+
                     chunk(b'IDAT',zlib.compress(b''))+chunk(b'IEND',b''))
    with pytest.raises(ValueError, match='16'):
        decode_image(path)


@pytest.mark.parametrize('content',[b'broken', b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"/>', b''])
def test_corrupt_and_unsupported_rejected(tmp_path, content):
    path = tmp_path/'image.dat'; path.write_bytes(content)
    with pytest.raises(ValueError): decode_image(path)


def test_symlink_selection_makes_standalone_owned_copy(background, tmp_path):
    owner, _, _, _, _ = background
    original = picture(tmp_path/'кириллица.png')
    link = tmp_path/'link.png'; link.symlink_to(original)
    import_ready(owner, link)
    assert not Path(owner.path).is_symlink()
    link.unlink(); original.unlink()
    assert not decode_image(owner.path)[0].isNull()


def test_exif_rotation(tmp_path):
    source = picture(tmp_path/'exif.jpg',size=QSize(120,60),fmt='JPEG')
    # Valid little-endian TIFF, orientation 6 (90° clockwise).
    tiff = b'II'+struct.pack('<HI',42,8)+struct.pack('<H',1)+struct.pack('<HHI',274,3,1)+struct.pack('<H',6)+b'\0\0'+struct.pack('<I',0)
    app1 = b'Exif\0\0'+tiff
    data = source.read_bytes()
    source.write_bytes(data[:2]+b'\xff\xe1'+struct.pack('>H',len(app1)+2)+app1+data[2:])
    image, _ = decode_image(source)
    assert image.size() == QSize(60,120)


@pytest.mark.parametrize('intensity,expected',[ (0,0),(1,.001206),(25,.03375),(50,.075),(75,.12375),(99,.177606),(100,.18)])
def test_safe_opacity_mapping(intensity, expected):
    assert effective_opacity(intensity,True) == pytest.approx(expected)
    assert 0 <= effective_opacity(intensity,False) <= .25


@pytest.mark.parametrize('scaling',list(BackgroundScaling))
def test_fill_fit_geometry(scaling):
    target, source = image_geometry(QSize(400,200),QSize(200,200),scaling)
    if scaling is BackgroundScaling.FILL:
        assert target.width() == 200 and target.height() == 200
        assert source.x() == 100 and source.width() == 200
    else:
        assert target.y() == 50 and target.height() == 100
        assert source.width() == 400


@pytest.mark.parametrize('mode',list(ThemeMode))
@pytest.mark.parametrize('color',['#FFFFFF','#000000','#FF0000','#00FF00','#0000FF'])
@pytest.mark.parametrize('protection',[True,False])
def test_extreme_image_readability(qapp, mode, color, protection):
    state = replace(AppearanceState(mode),background_mode=BackgroundMode.IMPORTED,
                    background_intensity=100,contrast_protection=protection)
    manager = ThemeManager(); manager.set_state(state)
    image = QImage(32,32,QImage.Format.Format_ARGB32);image.fill(QColor(color))
    material = CanvasMaterial.DARK if mode is ThemeMode.DARK else CanvasMaterial.LIGHT
    tile = get_texture(material,base_color=manager.theme.bg_canvas,dpr=1).toImage()
    out,_ = compose(image,QSize(32,32),1,state,tile)
    assert contrast(manager.theme.text_primary,out.pixelColor(10,10).name()) >= 4.5
    assert contrast(manager.theme.text_secondary,out.pixelColor(10,10).name()) >= 4.5
    delete(manager)


def test_transparent_png_uses_theme_canvas(qapp, tmp_path):
    path = picture(tmp_path/'transparent.png',color='#00000000')
    source,_ = decode_image(path)
    for mode in ThemeMode:
        manager = ThemeManager(); manager.set_mode(mode)
        material = CanvasMaterial.DARK if mode is ThemeMode.DARK else CanvasMaterial.LIGHT
        tile = get_texture(material,base_color=manager.theme.bg_canvas,dpr=1).toImage()
        image,_ = compose(source,QSize(64,64),1,manager.state,tile)
        assert image.pixelColor(0,0).alpha() == 255
        assert abs(image.pixelColor(0,0).red()-QColor(manager.theme.bg_canvas).red()) <= 2
        delete(manager)


def test_import_generation_b_wins_even_if_a_arrives_last(background, tmp_path):
    owner, manager, _, _, _ = background
    image,_ = decode_image(picture(tmp_path/'x.png'))
    a, b = owner.storage.stage(image), owner.storage.stage(image)
    owner.generation = 2
    payload = lambda staged: (image,staged,'',False,True,{})
    assert owner.accept_result(2,payload(b))
    accepted = owner.path
    assert not owner.accept_result(1,payload(a))
    assert owner.path == accepted and not Path(a).exists()
    assert manager.state.background_mode is BackgroundMode.IMPORTED


def test_requests_bounded_and_latest_pending_wins(background, tmp_path, monkeypatch):
    import ui.appearance.background as module
    owner, _, _, _, _ = background
    entered, release = Event(), Event()
    original = module.decode_image
    path = picture(tmp_path/'a.png')
    def delayed(path):
        entered.set(); assert release.wait(5)
        return original(path)
    monkeypatch.setattr(module,'decode_image',delayed)
    owner.request(path)
    assert entered.wait(2)
    for _ in range(100): owner.request(path)
    assert owner._active and owner._pending[0] == owner.generation
    release.set()
    wait_until(lambda: owner.path != '' and owner.is_idle())
    assert len(list(owner.storage.directory.glob('background-*.png'))) == 1


def test_resize_generation_old_cannot_replace_new(background, tmp_path):
    owner, _, _, shell, _ = background
    import_ready(owner,picture(tmp_path/'img.png'))
    renderer = owner.renderer
    old_key, old_image = renderer.raster_key, renderer.raster.toImage()
    old_generation = renderer.generation
    shell.resize(800,450); drain()
    wait_until(lambda: renderer.raster_key is not None and renderer.raster_key[1:3] == (800,450))
    current = renderer.raster_key
    assert not renderer.accept_result(old_generation,(old_key,old_image,0))
    assert renderer.raster_key == current


def test_close_while_decode_active_no_dead_callback(qapp, tmp_path, monkeypatch):
    import ui.appearance.background as module
    manager = ThemeManager()
    settings = QSettings(str(tmp_path/'x.ini'),QSettings.Format.IniFormat)
    parent = QWidget()
    owner = BackgroundController(manager,settings,parent,BackgroundStorage(tmp_path/'owned'))
    entered, release = Event(), Event()
    original = module.decode_image
    def delayed(path):
        entered.set(); assert release.wait(5)
        return original(path)
    monkeypatch.setattr(module,'decode_image',delayed)
    owner.request(picture(tmp_path/'x.png'))
    assert entered.wait(2)
    owner.shutdown(); delete(parent)
    release.set()
    wait_until(lambda: QThreadPool.globalInstance().activeThreadCount() == 0)
    assert isdeleted(owner) and not list((tmp_path/'owned').glob('*.png'))
    assert not settings.contains(BACKGROUND_PATH_KEY)
    delete(manager)


def test_storage_retains_current_previous_and_foreign_files(background, tmp_path):
    owner, _, _, _, _ = background
    source = picture(tmp_path/'image.png')
    import_ready(owner,source); previous = owner.path
    foreign = owner.storage.directory/'user.png'; foreign.write_bytes(b'foreign')
    symlink = owner.storage.directory/('background-'+'f'*32+'.png'); symlink.symlink_to(source)
    import_ready(owner,source)
    assert Path(previous).exists()
    for _ in range(4): import_ready(owner,source)
    files = [p for p in owner.storage.directory.iterdir() if owner.storage.owns(p)]
    assert len(files) == 2 and sum(p.stat().st_size for p in files) <= 32*1024*1024
    assert foreign.read_bytes() == b'foreign' and symlink.is_symlink() and source.exists()


@pytest.mark.parametrize('failure',['decode','save','publish'])
def test_import_failure_preserves_active(background,tmp_path,monkeypatch,failure):
    import ui.appearance.background as module
    owner, manager, settings, _, _ = background
    source = picture(tmp_path/'image.png'); import_ready(owner,source)
    path, state, stored = owner.path,manager.state,settings.value(BACKGROUND_PATH_KEY)
    def fail(*args): raise OSError('injected ENOSPC / permission denied')
    if failure == 'decode': monkeypatch.setattr(module,'decode_image',fail)
    else: monkeypatch.setattr(owner.storage,'stage' if failure == 'save' else 'publish',fail)
    errors = QSignalSpy(owner.failed)
    owner.request(source);wait_until(owner.is_idle)
    assert errors and owner.path == path and manager.state == state
    assert settings.value(BACKGROUND_PATH_KEY) == stored and Path(path).exists()


def test_settings_sync_failure_preserves_old_keys_and_owned_file(background,tmp_path):
    from test_appearance_settings import RecordingSettings
    owner, _, settings, _, _ = background
    source = picture(tmp_path/'image.png'); import_ready(owner,source)
    old = owner.path
    owner.settings = RecordingSettings(settings,'status')
    errors = QSignalSpy(owner.failed)
    owner.request(source);wait_until(owner.is_idle)
    assert errors and owner.path != old
    assert settings.value(BACKGROUND_PATH_KEY) == old
    assert settings.value('appearance/background_mode') == 'imported'
    assert Path(old).exists() and Path(owner.path).exists()


def test_schema_one_additive_defaults_future_preserved(qapp,tmp_path):
    settings = QSettings(str(tmp_path/'old.ini'),QSettings.Format.IniFormat)
    for key,value in [('appearance/schema_version',1),('appearance/theme_mode','dark'),('appearance/pigment','moss'),('unknown',47)]:
        settings.setValue(key,value)
    before = settings.allKeys()
    state = load_appearance(settings)
    assert state.pigment is Pigment.MOSS and state.background_mode is BackgroundMode.DEFAULT
    assert settings.allKeys() == before
    assert save_appearance(settings,replace(state,background_intensity=72),('background_intensity',))
    assert settings.value('appearance/schema_version',type=int) == 2 and settings.value('unknown') == 47
    settings.setValue('appearance/schema_version',999)
    assert save_appearance(settings,state,('pigment',))
    assert settings.value('appearance/schema_version',type=int) == 999


@pytest.mark.parametrize('missing',[False,True])
def test_missing_corrupt_restore_safe_default(qapp,tmp_path,missing):
    storage = BackgroundStorage(tmp_path/'owned'); storage.directory.mkdir()
    path = storage.directory/('background-'+'a'*32+'.png')
    if not missing:path.write_bytes(b'corrupt')
    settings = QSettings(str(tmp_path/'x.ini'),QSettings.Format.IniFormat)
    save_appearance(settings,replace(AppearanceState(),background_mode=BackgroundMode.IMPORTED),background_path=str(path))
    manager = ThemeManager();manager.set_state(load_appearance(settings))
    owner = BackgroundController(manager,settings,storage=storage)
    wait_until(owner.is_idle)
    assert manager.state.background_mode is BackgroundMode.DEFAULT and owner.renderer.source.isNull()
    owner.shutdown();delete(owner);delete(manager)


def test_restart_fit_72_off_original_deleted(background,tmp_path):
    owner, manager, settings, _, _ = background
    original = picture(tmp_path/'source.png');import_ready(owner,original);original.unlink()
    controller = AppearanceSettingsController(manager,settings)
    for field,value in [('background_scaling',BackgroundScaling.FIT),('background_intensity',72),('contrast_protection',False)]:
        controller.choose(field,value)
    fresh_settings = QSettings(settings.fileName(),QSettings.Format.IniFormat)
    fresh = ThemeManager();fresh.set_state(load_appearance(fresh_settings))
    restored = BackgroundController(fresh,fresh_settings,storage=owner.storage)
    wait_until(lambda: restored.is_idle() and restored.path != '')
    assert restored.path == owner.path and fresh.state == manager.state
    restored.shutdown();delete(restored);delete(fresh);delete(controller)


def test_500_pigments_and_100_warm_modes_no_source_work(background,tmp_path,monkeypatch):
    import ui.appearance.background as module
    owner,manager,_,shell,_=background
    import_ready(owner,picture(tmp_path/'image.png'))
    manager.set_mode(ThemeMode.LIGHT)
    wait_until(lambda: owner.renderer.raster_key is not None and owner.renderer.raster_key[5] is ThemeMode.LIGHT)
    manager.set_mode(ThemeMode.DARK);drain()
    source = owner.renderer.source.cacheKey()
    count = owner.renderer.prepare_count
    def forbidden(*args,**kwargs): pytest.fail('Warm presentation must not decode/read')
    monkeypatch.setattr(module,'decode_image',forbidden)
    monkeypatch.setattr(Path,'open',forbidden)
    for n in range(500): manager.set_pigment(list(Pigment)[n%5])
    for n in range(100): manager.set_mode(list(ThemeMode)[n%2])
    for _ in range(100): shell.grab()
    assert owner.renderer.prepare_count == count and owner.renderer.source.cacheKey() == source
    assert owner.renderer.cache_bytes <= CACHE_BUDGET and len(owner.renderer.cache) <= 8


def test_cache_bounds_many_geometries_and_settings(background,tmp_path):
    owner,manager,_,shell,_=background;import_ready(owner,picture(tmp_path/'image.png'))
    for n in range(12):
        shell.resize(640+n*20,360+n*10)
        manager.set_state(replace(manager.state,background_intensity=n*8))
        wait_until(lambda: not owner.renderer._active and not owner.renderer._timer.isActive())
        assert owner.renderer.cache_bytes <= CACHE_BUDGET and len(owner.renderer.cache) <= 8
    # 200% DPR physical 3840x2160 is 31.64 MiB and must fit the budget.
    tile = get_texture(CanvasMaterial.DARK,base_color=manager.theme.bg_canvas,dpr=2).toImage()
    out,_=compose(owner.renderer.source,QSize(1920,1080),2,manager.state,tile)
    assert out.sizeInBytes() == 3840*2160*4 <= CACHE_BUDGET
    with pytest.raises(ValueError): compose(owner.renderer.source,QSize(1921,1200),2,manager.state,tile)


def test_ui_cancel_invalid_import_and_keyboard(production_window,tmp_path,monkeypatch):
    window,settings,_=production_window
    panel=window._appearance_panel;owner=window._appearance_settings.background
    before=settings.allKeys()
    monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *args: ('',''))
    panel.choose_image_button.click()
    assert settings.allKeys() == before and owner.generation == 0
    panel.background_buttons[BackgroundMode.IMPORTED].click()
    assert window._appearance.state.background_mode is BackgroundMode.DEFAULT
    assert panel.error.text()
    assert not panel.intensity_slider.isEnabled() and panel.choose_image_button.isEnabled()
    path=picture(tmp_path/'image.png')
    monkeypatch.setattr(QFileDialog,'getOpenFileName',lambda *args: (str(path),'PNG'))
    panel.choose_image_button.click();wait_until(lambda: owner.path != '' and owner.is_idle())
    assert panel.intensity_slider.isEnabled() and panel.scaling_buttons[BackgroundScaling.FIT].isEnabled()
    button=panel.scaling_buttons[BackgroundScaling.FIT]
    QTest.keyClick(button,Qt.Key.Key_Return)
    assert window._appearance.state.background_scaling is BackgroundScaling.FIT
    assert panel.intensity_slider.accessibleName() and panel.protection_button.accessibleName()
    owner.shutdown();wait_until(owner.is_idle)


def test_programmatic_100_changes_no_settings_backend_or_state_mutations(production_window,tmp_path,monkeypatch):
    from test_appearance_settings import prefs, state_snapshot, populate
    window,settings,_=production_window;owner=window._appearance_settings.background
    populate(window)
    import_ready(owner,picture(tmp_path/'image.png'))
    before=prefs(settings);state=state_snapshot(window)
    def forbidden(*args,**kwargs): pytest.fail('Background presentation touched backend')
    for target,names in [(window._engine,('play','pause','stop','set_volume')),
                         (window._streamer,('search','resolve')),
                         (window._playlist,('next','previous'))]:
        for name in names:
            if hasattr(target,name):monkeypatch.setattr(target,name,forbidden)
    for n in range(100):
        window._appearance.set_state(replace(window._appearance.state,background_intensity=n,
            background_scaling=list(BackgroundScaling)[n%2],contrast_protection=bool(n%2)))
    assert prefs(settings)==before and state_snapshot(window)==state
    owner.shutdown();wait_until(owner.is_idle)


def test_cmyk_jpeg_safe_conversion(tmp_path):
    import shutil
    import subprocess
    executable = shutil.which('convert')
    if not executable: pytest.skip('CMYK fixture generator unavailable')
    source=picture(tmp_path/'rgb.png',size=QSize(32,32))
    target=tmp_path/'cmyk.jpg'
    subprocess.run([executable,str(source),'-colorspace','CMYK',str(target)],check=True,timeout=10)
    image,_=decode_image(target)
    assert image.format() is QImage.Format.Format_ARGB32_Premultiplied
    assert image.size() == QSize(32,32)


@pytest.mark.parametrize('value',[None,123,[],{},'https://example.com/image.png','/tmp/external.png'])
def test_untrusted_stored_path_not_loaded(qapp,tmp_path,value,monkeypatch):
    import ui.appearance.background as module
    settings=QSettings(str(tmp_path/'x.ini'),QSettings.Format.IniFormat)
    settings.setValue(BACKGROUND_PATH_KEY,value)
    manager=ThemeManager();manager.set_state(replace(manager.state,background_mode=BackgroundMode.IMPORTED))
    monkeypatch.setattr(module,'decode_image',lambda *args: pytest.fail('Foreign path decoded'))
    owner=BackgroundController(manager,settings,storage=BackgroundStorage(tmp_path/'owned'))
    assert owner.is_idle() and manager.state.background_mode is BackgroundMode.DEFAULT
    owner.shutdown();delete(owner);delete(manager)


def test_crash_orphans_and_old_pending_safe_cleanup(tmp_path):
    import time
    storage=BackgroundStorage(tmp_path/'owned')
    image=QImage(32,32,QImage.Format.Format_RGB32);image.fill(QColor('red'))
    assets=[storage.publish(storage.stage(image)) for _ in range(5)]
    old_pending=Path(storage.stage(image));os.utime(old_pending,(time.time()-90000,time.time()-90000))
    fresh_pending=Path(storage.stage(image))
    storage.cleanup(assets[0])
    assert Path(assets[0]).exists() and not old_pending.exists() and fresh_pending.exists()
    assert sum(storage.owns(p) for p in storage.directory.iterdir()) == 2


def test_default_choice_invalidates_pending_import(background,tmp_path,monkeypatch):
    owner,manager,settings,_,_=background
    # An explicit Default action also cancels an import while state is already Default.
    owner._active=True;owner.generation=1
    appearance=AppearanceSettingsController(manager,settings)
    owner.choose_mode(BackgroundMode.DEFAULT,appearance)
    image,_=decode_image(picture(tmp_path/'x.png'))
    staged=owner.storage.stage(image)
    assert not owner.accept_result(1,(image,staged,'',False,True,{}))
    assert manager.state.background_mode is BackgroundMode.DEFAULT and not Path(staged).exists()
    owner._active=False
    delete(appearance)
