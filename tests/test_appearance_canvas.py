"""11B.11 artwork, publication and dialog lifecycle; no live/network providers."""
from dataclasses import replace
from pathlib import Path
from threading import Event
import hashlib
import errno

import pytest
from PyQt6.QtCore import QPoint, QPointF, QSize, Qt, QSettings
from PyQt6.QtGui import QImage, QColor
from PyQt6.QtTest import QTest, QSignalSpy
from PyQt6.sip import delete, isdeleted
from ui.appearance import ThemeManager, ThemeMode, Pigment
from ui.appearance.state import BackgroundMode, BackgroundScaling
from ui.appearance.canvas import CanvasEditor, Tool, brush_mask, HISTORY_BUDGET, HISTORY_LIMIT, COLORS
from ui.appearance.canvas_dialog import CanvasEditorDialog
from ui.appearance.settings import AppearanceSettingsController, ASSET_PATH_KEYS, BACKGROUND_PATH_KEY, load_appearance
from ui.appearance.background import BackgroundController, compose, CACHE_BUDGET
from ui.appearance.background_storage import BackgroundStorage, DISK_BUDGET
from test_appearance_foundation import production_window
from test_appearance_background import background, wait_until, import_ready, picture


def digest(image):
    return hashlib.sha256(image.constBits().asstring(image.sizeInBytes())).hexdigest()


def stroke(editor, start=(100,100), end=(300,100)):
    editor.begin_stroke(QPointF(*start)); editor.move_stroke(QPointF(*end)); editor.end_stroke()


@pytest.fixture
def editor(qapp):
    manager = ThemeManager()
    widget = CanvasEditor(manager)
    yield widget
    delete(widget); delete(manager)


@pytest.mark.parametrize('tool', list(Tool))
def test_tools_pixels_color_opacity(editor, tool):
    editor.tool = tool; editor.brush_size = 40; editor.color = '#FF5533'
    if tool is Tool.ERASER: editor.image.fill(QColor('#FF5533'))
    before = digest(editor.image); stroke(editor)
    assert digest(editor.image) != before
    pixel = editor.image.pixelColor(180,100)
    if tool is Tool.ERASER: assert pixel.alpha() == 0
    elif tool is Tool.INK: assert pixel.name() == '#ff5533' and pixel.alpha() == 255
    else: assert any(editor.image.pixelColor(180,y).alpha() for y in range(80,120))
    editor.opacity = 0; before = digest(editor.image); count = len(editor.undo_stack)
    stroke(editor, (400,200),(500,200))
    assert digest(editor.image) == before and len(editor.undo_stack) == count


@pytest.mark.parametrize('tool', list(Tool))
def test_deterministic_sequence_100_repetitions(editor, tool):
    editor.tool = tool; editor.brush_size = 32; editor.opacity = 65
    hashes = set()
    for _ in range(100):
        editor.clear()
        if tool is Tool.ERASER: editor.image.fill(QColor('#899766'))
        stroke(editor, (90,90),(190,160)); hashes.add(digest(editor.image))
    assert len(hashes) == 1


def test_size_alpha_and_eraser_partial(editor):
    editor.brush_size = 4; editor.opacity = 40; stroke(editor)
    assert 95 <= editor.image.pixelColor(150,100).alpha() <= 110
    assert editor.image.pixelColor(150,110).alpha() == 0
    editor.brush_size = 40; stroke(editor,(100,200),(300,200))
    assert editor.image.pixelColor(150,210).alpha() > 0
    editor.tool = Tool.ERASER; editor.opacity = 50; stroke(editor)
    assert 40 <= editor.image.pixelColor(150,100).alpha() <= 60


def test_chalk_dry_brush_distinct_masks(editor):
    chalk = brush_mask(Tool.CHALK,60); dry = brush_mask(Tool.DRY_BRUSH,60)
    assert digest(chalk) != digest(dry)
    assert sum(dry.pixelColor(x,y).alpha()>0 for x in range(60) for y in range(60)) < sum(chalk.pixelColor(x,y).alpha()>0 for x in range(60) for y in range(60))


def test_history_clear_and_branch(editor):
    empty = digest(editor.image); stroke(editor); painted = digest(editor.image)
    editor.undo(); assert digest(editor.image) == empty
    editor.redo(); assert digest(editor.image) == painted
    editor.clear(); assert digest(editor.image) == empty
    editor.undo(); assert digest(editor.image) == painted
    editor.undo(); stroke(editor,(500,400),(700,400)); assert not editor.redo_stack
    assert editor.dirty


def test_500_strokes_2000_moves_memory(editor):
    maximum = 0
    for i in range(500):
        editor.tool = list(Tool)[i%4]; editor.brush_size = 2+i%79
        editor.begin_stroke(QPointF(i%900, i%500))
        for j in range(4):
            editor.move_stroke(QPointF((i*13+j*4)%960,(i*7+j*3)%540))
            maximum = max(maximum, editor.history_bytes)
        editor.end_stroke()
        assert len(editor.undo_stack)+len(editor.redo_stack) <= HISTORY_LIMIT
    assert maximum <= HISTORY_BUDGET and editor.history_bytes <= HISTORY_BUDGET
    assert brush_mask.cache_info().currsize <= 32
    before = digest(editor.image); editor.undo(); editor.redo(); assert digest(editor.image)==before
    editor.clear(); editor.undo(); assert digest(editor.image)==before


def test_no_snapshot_per_move(editor, monkeypatch):
    editor.begin_stroke(QPointF(10,10))
    monkeypatch.setattr(QImage,'copy',lambda *a,**k:pytest.fail('snapshot during mouse move'))
    for i in range(100): editor.move_stroke(QPointF(i+11,20))
    editor.end_stroke()


def test_outside_clip_resize_backing_stable(editor):
    editor.resize(700,500); editor.show()
    QTest.mouseClick(editor, Qt.MouseButton.LeftButton, pos=QPoint(1,1))
    assert not editor.undo_stack
    stroke(editor,(-10000,200),(10000,200)); before=digest(editor.image)
    editor.resize(900,600); editor.grab()
    assert editor.image.size()==QSize(960,540) and editor.image.devicePixelRatio()==1
    assert digest(editor.image)==before


@pytest.mark.parametrize('mode',list(ThemeMode))
@pytest.mark.parametrize('pigment',list(Pigment))
def test_theme_changes_artwork_history_never(editor,mode,pigment):
    stroke(editor); before=digest(editor.image); history=[digest(v[0]) for v in editor.undo_stack]
    editor.manager.set_state(replace(editor.manager.state,mode=mode,pigment=pigment)); editor.grab()
    assert digest(editor.image)==before and [digest(v[0]) for v in editor.undo_stack]==history


def test_draft_apply_independent_imported(background):
    owner,manager,settings,_,_=background
    external=picture(owner.storage.directory.parent/'input.png'); import_ready(owner,external)
    imported=owner.path; oldsettings={k:settings.value(k) for k in settings.allKeys()}
    editor=CanvasEditor(manager); stroke(editor)
    draftgen=owner.save_custom(editor.image,draft=True); wait_until(owner.is_idle)
    assert owner.path==imported and manager.state.background_mode is BackgroundMode.IMPORTED
    assert {k:settings.value(k) for k in settings.allKeys()}==oldsettings
    draft=owner.storage.directory/'custom-draft.png'; assert draft.is_file()
    owner.save_custom(editor.image); wait_until(owner.is_idle)
    custom=owner.path
    assert manager.state.background_mode is BackgroundMode.CUSTOM and custom != imported
    assert settings.value(ASSET_PATH_KEYS[BackgroundMode.IMPORTED])==imported
    assert settings.value(ASSET_PATH_KEYS[BackgroundMode.CUSTOM])==custom
    assert Path(imported).is_file() and QImage(custom).pixelColor(900,500).alpha()==0
    controller=AppearanceSettingsController(manager,settings);controller.background=owner
    owner.choose_mode(BackgroundMode.IMPORTED,controller); assert owner.path==imported
    owner.choose_mode(BackgroundMode.CUSTOM,controller); assert owner.path==custom
    delete(editor)


def test_empty_custom_valid(background):
    owner,manager,_,_,_=background
    editor=CanvasEditor(manager); owner.save_custom(editor.image); wait_until(owner.is_idle)
    assert manager.state.background_mode is BackgroundMode.CUSTOM and QImage(owner.path).convertToFormat(editor.image.format())==editor.image
    delete(editor)


def test_edit_cancel_then_apply_previous(background):
    owner,manager,_,_,_=background
    editor=CanvasEditor(manager); stroke(editor); owner.save_custom(editor.image);wait_until(owner.is_idle)
    original=owner.path; originalbytes=Path(original).read_bytes()
    dialog=owner.open_editor();stroke(dialog.editor,(400,300),(600,300));dialog.reject();QTest.qWait(10)
    assert Path(original).read_bytes()==originalbytes and owner.path==original
    dialog=owner.open_editor();stroke(dialog.editor,(400,300),(600,300));dialog.save(False)
    wait_until(owner.is_idle);QTest.qWait(10)
    assert owner.path!=original and Path(original).read_bytes()==originalbytes
    assert isdeleted(dialog) and owner.editor_dialog is None
    delete(editor)


def test_first_time_custom_cancel_default(background):
    owner,manager,settings,_,_=background
    controller=AppearanceSettingsController(manager,settings);controller.background=owner
    owner.choose_mode(BackgroundMode.CUSTOM,controller)
    assert owner.editor_dialog is not None and manager.state.background_mode is BackgroundMode.DEFAULT
    owner.editor_dialog.reject();QTest.qWait(10)
    assert manager.state.background_mode is BackgroundMode.DEFAULT


@pytest.mark.parametrize('error',[errno.ENOSPC,errno.EACCES])
def test_save_failure_keeps_editor_active_asset(background,monkeypatch,error):
    owner,manager,_,_,_=background
    import_ready(owner,picture(owner.storage.directory.parent/'input.png'));old=owner.path
    def fail(image): raise OSError(error,'simulated disk error')
    monkeypatch.setattr(owner.storage,'stage',fail)
    dialog=owner.open_editor();stroke(dialog.editor);dialog.save(False)
    wait_until(owner.is_idle)
    assert owner.path==old and manager.state.background_mode is BackgroundMode.IMPORTED
    assert not isdeleted(dialog) and dialog.editor.isEnabled() and 'simulated' in dialog.note.text()
    dialog.reject();QTest.qWait(10)


def test_close_during_save_no_apply(background,monkeypatch):
    owner,manager,_,_,_=background
    entered,release=Event(),Event(); original=owner.storage.stage
    def slow(image):
        entered.set();assert release.wait(5);return original(image)
    monkeypatch.setattr(owner.storage,'stage',slow)
    dialog=owner.open_editor();stroke(dialog.editor);dialog.save(False)
    wait_until(entered.is_set);dialog.reject();QTest.qWait(10);release.set();wait_until(owner.is_idle)
    assert isdeleted(dialog) and manager.state.background_mode is BackgroundMode.DEFAULT
    assert not list(owner.storage.directory.glob('custom-*.png'))
    assert not list(owner.storage.directory.glob('pending-*.png'))


def test_shutdown_during_save(background,monkeypatch):
    owner,manager,_,_,_=background
    entered,release=Event(),Event();original=owner.storage.stage
    def slow(image):entered.set();assert release.wait(5);return original(image)
    monkeypatch.setattr(owner.storage,'stage',slow)
    dialog=owner.open_editor();stroke(dialog.editor);dialog.save(False)
    wait_until(entered.is_set);owner.shutdown();release.set();wait_until(owner.is_idle);QTest.qWait(10)
    assert isdeleted(dialog) and manager.state.background_mode is BackgroundMode.DEFAULT
    assert not list(owner.storage.directory.glob('custom-*.png'))


@pytest.mark.parametrize('missing',['deleted','corrupt'])
def test_restart_and_missing_custom_safe(background,missing):
    owner,manager,settings,_,_=background
    import_ready(owner,picture(owner.storage.directory.parent/'input.png')); imported=owner.path
    editor=CanvasEditor(manager);stroke(editor);owner.save_custom(editor.image);wait_until(owner.is_idle)
    custom=owner.path
    fresh=ThemeManager();fresh.set_state(load_appearance(settings)); restored=BackgroundController(fresh,settings,storage=owner.storage)
    wait_until(restored.is_idle);assert fresh.state.background_mode is BackgroundMode.CUSTOM
    assert digest(restored.renderer.source)==digest(editor.image)
    restored.shutdown();delete(restored);delete(fresh)
    if missing=='deleted':Path(custom).unlink()
    else:Path(custom).write_bytes(b'bad png')
    fresh=ThemeManager();fresh.set_state(load_appearance(settings));restored=BackgroundController(fresh,settings,storage=owner.storage)
    wait_until(restored.is_idle)
    assert fresh.state.background_mode is BackgroundMode.DEFAULT and Path(imported).is_file()
    restored.shutdown();delete(restored);delete(fresh);delete(editor)


def test_retention_bounded_families(background):
    owner,manager,_,_,_=background;editor=CanvasEditor(manager)
    for i in range(6):
        import_ready(owner,picture(owner.storage.directory.parent/f'input{i}.png'))
        stroke(editor,(30+i*40,30),(50+i*40,50));owner.save_custom(editor.image);wait_until(owner.is_idle)
    assert len(list(owner.storage.directory.glob('background-*.png')))==2
    assert len(list(owner.storage.directory.glob('custom-*.png')))==2
    assert sum(p.stat().st_size for p in owner.storage.directory.glob('*.png'))<=DISK_BUDGET
    delete(editor)


def test_stale_save_does_not_publish(background):
    owner,manager,_,_,_=background;editor=CanvasEditor(manager);stroke(editor)
    staged=owner.storage.stage(editor.image);owner.generation=2
    assert not owner.accept_result(1,(editor.image,staged,'',False,True,{'asset_mode':'custom'}))
    assert not Path(staged).exists() and manager.state.background_mode is BackgroundMode.DEFAULT
    delete(editor)


def test_settings_failure_no_custom_activation(background,monkeypatch):
    owner,manager,settings,_,_=background
    import_ready(owner,picture(owner.storage.directory.parent/'input.png'));old=owner.path
    before={k:settings.value(k) for k in settings.allKeys()}
    monkeypatch.setattr(settings,'status',lambda:QSettings.Status.AccessError)
    dialog=owner.open_editor();stroke(dialog.editor);dialog.save(False);wait_until(owner.is_idle)
    assert owner.path==old and manager.state.background_mode is BackgroundMode.IMPORTED
    assert {k:settings.value(k) for k in settings.allKeys()}==before
    assert dialog.editor.isEnabled();dialog.reject();QTest.qWait(10)


@pytest.mark.parametrize('mode',list(ThemeMode))
@pytest.mark.parametrize('color',['#FFFFFF','#000000','#FF00FF','#00FF00'])
def test_custom_dense_contrast_protection(editor, mode, color):
    from test_appearance_foundation import contrast
    image=QImage(960,540,QImage.Format.Format_ARGB32_Premultiplied);image.fill(QColor(color))
    state=replace(editor.manager.state,mode=mode,background_mode=BackgroundMode.CUSTOM,background_intensity=100)
    editor.manager.set_state(state)
    from ui.appearance.texture import get_texture,CanvasMaterial
    tile=get_texture(CanvasMaterial.DARK if mode is ThemeMode.DARK else CanvasMaterial.LIGHT,base_color='#181614' if mode is ThemeMode.DARK else '#F3EEE6',dpr=1).toImage()
    rendered,_=compose(image,QSize(640,360),1,state,tile)
    theme=editor.manager.theme
    assert contrast(theme.text_primary,rendered.pixelColor(320,180).name())>=4.5
    assert contrast(theme.text_secondary,rendered.pixelColor(320,180).name())>=4.5


def test_no_io_paint_100_pigment_500(background,monkeypatch):
    owner,manager,_,shell,_=background;editor=CanvasEditor(manager);stroke(editor)
    owner.save_custom(editor.image);wait_until(lambda:owner.is_idle() and not owner.renderer._timer.isActive())
    imagehash=digest(owner.renderer.source);prepared=owner.renderer.prepare_count
    import ui.appearance.background as module
    monkeypatch.setattr(module,'decode_image',lambda *a:pytest.fail('decode after Apply'))
    monkeypatch.setattr(Path,'open',lambda *a,**k:pytest.fail('IO in paint/pigment'))
    for i in range(500): manager.set_pigment(list(Pigment)[i%5])
    for _ in range(100): shell.grab()
    assert digest(owner.renderer.source)==imagehash and owner.renderer.prepare_count==prepared
    assert owner.renderer.cache_bytes<=CACHE_BUDGET
    delete(editor)


def test_editor_keyboard_access_and_draft_dirty(background):
    owner,manager,_,_,_=background;dialog=owner.open_editor();stroke(dialog.editor)
    painted=digest(dialog.editor.image)
    dialog.activateWindow();dialog.editor.setFocus();QTest.qWait(20);QTest.keyClick(dialog.editor,Qt.Key.Key_Z,Qt.KeyboardModifier.ControlModifier)
    assert digest(dialog.editor.image)!=painted
    QTest.keyClick(dialog.editor,Qt.Key.Key_Y,Qt.KeyboardModifier.ControlModifier)
    assert digest(dialog.editor.image)==painted
    assert all(b.accessibleName() and b.focusPolicy()==Qt.FocusPolicy.StrongFocus for b in dialog.buttons)
    assert dialog.size_slider.accessibleName() and dialog.opacity_slider.accessibleName()
    dialog.save(True);wait_until(owner.is_idle)
    assert not dialog.editor.dirty and not isdeleted(dialog)
    assert manager.state.background_mode is BackgroundMode.DEFAULT
    stroke(dialog.editor,(300,300),(600,300)); assert dialog.editor.dirty
    QTest.keyClick(dialog,Qt.Key.Key_Escape);QTest.qWait(10);assert isdeleted(dialog)


def test_dialog_theme_updates_and_resize_preserve(background):
    owner,manager,_,_,_=background;dialog=owner.open_editor();stroke(dialog.editor)
    before=digest(dialog.editor.image);count=len(dialog.editor.undo_stack)
    for mode in ThemeMode:
        for pigment in Pigment:
            manager.set_state(replace(manager.state,mode=mode,pigment=pigment));dialog.resize(1200,850);dialog.grab()
            assert digest(dialog.editor.image)==before and len(dialog.editor.undo_stack)==count
    dialog.reject();QTest.qWait(10)


def test_restart_inactive_custom_edit_keeps_imported(background):
    owner,manager,settings,_,_=background;editor=CanvasEditor(manager);stroke(editor)
    owner.save_custom(editor.image);wait_until(owner.is_idle); custom=owner.path
    import_ready(owner,picture(owner.storage.directory.parent/'input.png'));imported=owner.path
    fresh=ThemeManager();fresh.set_state(load_appearance(settings))
    restored=BackgroundController(fresh,settings,storage=owner.storage);wait_until(restored.is_idle)
    restored.open_editor();wait_until(lambda:restored.editor_dialog is not None)
    assert fresh.state.background_mode is BackgroundMode.IMPORTED and restored.path==imported
    assert digest(restored.editor_dialog.editor.image)==digest(editor.image)
    restored.editor_dialog.reject();QTest.qWait(10)
    restored.choose_mode(BackgroundMode.CUSTOM,AppearanceSettingsController(fresh,settings))
    assert restored.path==custom and settings.value(BACKGROUND_PATH_KEY)==custom
    restored.shutdown();wait_until(restored.is_idle);delete(restored);delete(fresh);delete(editor)


def test_backend_500_strokes_apply_settings_isolated(production_window):
    from test_appearance_settings import populate,state_snapshot
    from unittest.mock import patch
    from contextlib import ExitStack
    window,settings,_=production_window;populate(window)
    owner=window._appearance_settings.background
    before=state_snapshot(window);prefs={k:settings.value(k) for k in settings.allKeys()}
    with ExitStack() as stack:
        mocks=[]
        for obj,names in ((window._engine,('set_volume','play','stop')), (window._playlist,('add_track','next_track','previous_track','set_tracks','play_at_index')),
                          (window._streamer,('search',)), (window._library_service,('search','rescan')),
                          (window._library_store,('tracks',)), (window._lyrics_manager,('fetch_lyrics',)),
                          (window._recommendations,('request_for_you','request_similar_to','request_mix')),
                          (window._play_stats,('record_play',))):
            for name in names:
                if hasattr(obj,name):mocks.append(stack.enter_context(patch.object(obj,name)))
        dialog=owner.open_editor()
        for i in range(500):
            dialog.editor.tool=list(Tool)[i%4];stroke(dialog.editor,(10+i%700,10+i%400),(20+i%700,20+i%400))
        dialog.save(False);wait_until(owner.is_idle)
        assert all(mock.call_count==0 for mock in mocks)
    assert state_snapshot(window)==before
    assert all(settings.value(k)==v for k,v in prefs.items())
    assert all(k.startswith('appearance/') for k in set(settings.allKeys())-set(prefs))


def test_production_no_prototype_imports():
    import ast
    for path in (Path(__file__).parents[1]/'ui/appearance').glob('*.py'):
        tree=ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node,ast.Import): assert all(not v.name.startswith('prototypes') for v in node.names)
            elif isinstance(node,ast.ImportFrom): assert not (node.module or '').startswith('prototypes')


def test_deleted_dialog_during_save_no_apply(background,monkeypatch):
    owner,manager,_,_,_=background
    entered,release=Event(),Event();original=owner.storage.stage
    def slow(image):entered.set();assert release.wait(5);return original(image)
    monkeypatch.setattr(owner.storage,'stage',slow)
    dialog=owner.open_editor();stroke(dialog.editor);dialog.save(False)
    wait_until(entered.is_set);delete(dialog);release.set();wait_until(owner.is_idle)
    assert manager.state.background_mode is BackgroundMode.DEFAULT and owner.editor_dialog is None
    assert not list(owner.storage.directory.glob('custom-*.png'))


def test_corrupt_custom_can_open_fresh_editor(background):
    owner,manager,settings,_,_=background
    path=owner.storage.directory/('custom-'+'b'*32+'.png');path.parent.mkdir(exist_ok=True);path.write_bytes(b'bad')
    settings.setValue(ASSET_PATH_KEYS[BackgroundMode.CUSTOM],str(path))
    owner.open_editor();wait_until(lambda:owner.editor_dialog is not None)
    assert manager.state.background_mode is BackgroundMode.DEFAULT
    assert owner.editor_dialog.editor.image.pixelColor(200,200).alpha()==0
    owner.editor_dialog.reject();QTest.qWait(10)


def test_old_deferred_delete_cannot_cancel_replacement_editor(background,monkeypatch):
    owner,manager,_,_,_=background
    old=owner.open_editor();old.reject()
    new=owner.open_editor();stroke(new.editor);new.save(False)
    QTest.qWait(10);wait_until(owner.is_idle)
    assert manager.state.background_mode is BackgroundMode.CUSTOM


def test_storage_budget_refuses_before_replacing(tmp_path):
    storage=BackgroundStorage(tmp_path/'owned');storage.directory.mkdir()
    old=storage.directory/('custom-'+'a'*32+'.png')
    with old.open('wb') as handle:handle.truncate(15*1024*1024)
    staged=storage.directory/('pending-'+'b'*32+'.png')
    with staged.open('wb') as handle:handle.truncate(20*1024*1024)
    with pytest.raises(ValueError,match='32'):storage.publish(str(staged),'custom')
    assert old.stat().st_size==15*1024*1024 and staged.exists()
    storage.discard(str(staged))


def test_draft_publish_and_cleanup_failure_isolated(background,monkeypatch):
    owner,manager,_,_,_=background
    def fail(*a):raise PermissionError('publication/cleanup denied')
    monkeypatch.setattr(owner.storage,'publish',fail);monkeypatch.setattr(owner.storage,'discard',fail)
    dialog=owner.open_editor();stroke(dialog.editor);dialog.save(True);wait_until(owner.is_idle)
    assert manager.state.background_mode is BackgroundMode.DEFAULT and dialog.editor.isEnabled()
    dialog.reject();QTest.qWait(10)


def test_shortcuts_cannot_change_working_copy_while_saving(background,monkeypatch):
    owner,manager,_,_,_=background
    entered,release=Event(),Event();original=owner.storage.stage
    def slow(image):entered.set();assert release.wait(5);return original(image)
    monkeypatch.setattr(owner.storage,'stage',slow)
    dialog=owner.open_editor();stroke(dialog.editor);dialog.activateWindow();dialog.editor.setFocus();QTest.qWait(20)
    before=digest(dialog.editor.image);dialog.save(True);wait_until(entered.is_set)
    QTest.keyClick(dialog,Qt.Key.Key_Z,Qt.KeyboardModifier.ControlModifier)
    assert digest(dialog.editor.image)==before and not any(s.isEnabled() for s in dialog.shortcuts)
    release.set();wait_until(owner.is_idle)
    assert all(s.isEnabled() for s in dialog.shortcuts)
    dialog.reject();QTest.qWait(10)
