"""Iteration 6: offline appearance, compositor, drawing and lifecycle regressions."""
import pytest
from PyQt6.QtCore import QPointF,Qt,QObject,QEvent
from PyQt6.QtGui import QColor,QImage
from PyQt6.QtTest import QTest
from .theme_demo import ThemeWindow
from .theme_manager import ThemeManager,ThemeMode,BackgroundMode,PIGMENTS,resolve_theme,contrast
from .canvas_editor import CanvasEditor,brush_mask
from .background import load_image
from .tokens import DEFAULT_PALETTE,set_palette

@pytest.fixture
def window(qtbot):
    w=ThemeWindow();w.theme_manager.set_animations(False);qtbot.addWidget(w);w.show();qtbot.wait(1)
    yield w
    w.close();set_palette(DEFAULT_PALETTE)

def picture(color='#FFFFFF'):
    image=QImage(160,90,QImage.Format.Format_RGB32);image.fill(QColor(color));return image

@pytest.mark.parametrize('mode',['Dark','Light'])
@pytest.mark.parametrize('pigment',PIGMENTS)
def test_composition_and_contrast(mode,pigment):
    tokens=resolve_theme(mode,pigment);neutral=resolve_theme(mode,'Neutral')
    for token in ('deep','base','canvas','surface','elevated','text','secondary','muted','selected','focus'):
        assert tokens[token]==neutral[token]
    for bg in ('base','canvas','surface','selected','elevated','button_active'):
        for fg in ('text','secondary','muted','ink','focus'):
            assert contrast(tokens[fg],tokens[bg])>=4.5,(mode,pigment,fg,bg)
    assert contrast(tokens['accent'],tokens['selected'])>=3
    # Selected material includes +/-2 grain, including unavailable-row labels.
    base=QColor(tokens['selected'])
    for delta in (-2,2):
        grain=QColor(base.red()+delta,base.green()+delta,base.blue()+delta)
        assert contrast(tokens['muted'],grain)>=4.5

@pytest.mark.parametrize('count',[50,1000,50000])
def test_all_appearance_changes_preserve_state(window,qapp,count):
    window.model.set_count(count);window.view.setCurrentIndex(window.model.index(25))
    window.view.verticalScrollBar().setValue(580);window.accept_track(3);window.player.slider.setValue(100)
    window.player.volume.setValue(41);window.player.queue.setChecked(True);qapp.processEvents()
    def state():return (window.model.count,window.model.playing,window.view.currentIndex().row(),window.view.verticalScrollBar().value(),window.player.slider.value(),window.player.volume.value(),window.drawer_open)
    before=state();resets=[];window.model.modelReset.connect(lambda:resets.append(True))
    for mode in ('Light','Dark'):
        window.theme_manager.set_mode(mode)
        for pigment in PIGMENTS:
            window.theme_manager.set_pigment(pigment)
            window.theme_manager.set_background('Custom canvas',picture())
            window.theme_manager.set_intensity(100);qapp.processEvents()
            assert state()==before
    assert not resets and window.view.indexWidget(window.model.index(0)) is None

def test_backgrounds_retained_separately_and_across_theme(window,qapp):
    manager=window.theme_manager;manager.set_background('Imported image',picture('#FF0000'))
    imported=manager.image.copy();manager.set_background('Custom canvas',picture('#00FF00'))
    custom=manager.image.copy();manager.set_mode('Light');manager.set_pigment('Ochre')
    assert manager.image==custom
    manager.set_background('Imported image');assert manager.image==imported
    manager.set_background('Default');assert manager.image.isNull()
    manager.set_background('Custom canvas');assert manager.image==custom

@pytest.mark.parametrize('mode',['Dark','Light'])
@pytest.mark.parametrize('source',['#000000','#FFFFFF'])
@pytest.mark.parametrize('protected',[True,False])
def test_background_extremes_keep_text_readable(window,mode,source,protected):
    manager=window.theme_manager;manager.set_mode(mode);manager.set_background('Custom canvas',picture(source))
    manager.set_protection(protected);manager.set_intensity(100)
    image=window.background_renderer.render(window.view.viewport().size(),1).toImage()
    for y in range(0,image.height(),17):
        for x in range(0,image.width(),17):
            for fg in ('text','secondary','muted'):
                assert contrast(manager.tokens[fg],image.pixelColor(x,y))>=4.5

def test_background_cache_bounded_and_not_rebuilt_on_repaint(window,qapp):
    window.theme_manager.set_background('Custom canvas',picture());qapp.processEvents()
    misses=window.background_renderer.misses
    for _ in range(100):window.view.viewport().repaint();window.page.repaint()
    assert window.background_renderer.misses==misses
    for i in range(100):window.theme_manager.set_intensity(i)
    info=window.background_renderer.cache_info();assert info['size']<=8 and info['bytes']<=info['byte_limit']

def test_pigment_does_not_reprocess_artwork(window,qapp):
    from .delegates import artwork
    qapp.processEvents();misses=artwork.cache_info().misses;old=window.player.cover.pixmap().toImage()
    for pigment in PIGMENTS:window.theme_manager.set_pigment(pigment);qapp.processEvents()
    assert old==window.player.cover.pixmap().toImage() and misses==artwork.cache_info().misses

def test_animation_reused_reduce_motion_and_shutdown(window,qapp):
    manager=window.theme_manager;manager.set_animations(True);manager.set_mode('Light');qapp.processEvents()
    animation=window.transition.animation
    assert window.transition.isVisible()
    manager.set_mode('Dark');assert animation is window.transition.animation
    manager.set_animations(False);assert not window.transition.isVisible() and window.transition.snapshot.isNull()
    manager.set_mode('Light');assert not window.transition.isVisible()
    manager.set_animations(True);manager.set_mode('Dark');window.close()
    assert not window.transition.isVisible()

def test_controls_keyboard_and_sync(window,qapp):
    window.theme_button.setFocus();QTest.keyClick(window.theme_button,Qt.Key.Key_Space)
    assert window.theme_manager.mode==ThemeMode.LIGHT
    window.swatches[1].setFocus();QTest.keyClick(window.swatches[1],Qt.Key.Key_Space)
    assert window.theme_manager.pigment=='Moss'
    assert all(w.accessibleName() and w.toolTip() for w in window.swatches)
    window.show_appearance();window.theme_manager.set_mode('Dark');qapp.processEvents()
    assert window.appearance_dialog.mode.currentText()=='Dark'

def test_file_decode_rejections(tmp_path,qapp):
    path=tmp_path/'bad.png';path.write_bytes(b'not an image')
    with pytest.raises(ValueError):load_image(path)
    with pytest.raises(OSError):load_image(tmp_path/'missing.png')
    source=picture();assert source.save(str(tmp_path/'valid.png'))
    assert not load_image(tmp_path/'valid.png').isNull()

@pytest.mark.parametrize('tool',['Ink','Chalk','Dry Brush','Eraser'])
def test_brush_determinism_and_history(qtbot,tool):
    editors=[]
    for _ in range(2):
        editor=CanvasEditor();qtbot.addWidget(editor);editor.tool=tool
        if tool=='Eraser':editor.image.fill(QColor('#FFFFFF'))
        before=editor.image.copy();editor.begin_stroke(QPointF(50,50));editor.stroke_to(QPointF(90,80));editor.end_stroke()
        assert editor.image!=before;editors.append(editor)
    assert editors[0].image==editors[1].image
    editor=editors[0];result=editor.image.copy();editor.undo();editor.redo();assert editor.image==result

def test_editor_bounds_clear_save_and_apply(window,qtbot,tmp_path):
    window.draw_canvas();editor=window.editor_dialog.editor
    for i in range(500):
        editor.begin_stroke(QPointF(i%900+10,i%500+10));editor.end_stroke()
    assert len(editor.history)<=editor.HISTORY_LIMIT and editor.history_bytes()<=editor.HISTORY_BYTES
    editor.save(tmp_path/'canvas.png');assert not load_image(tmp_path/'canvas.png').isNull()
    old=editor.image.copy();editor.clear();editor.undo();assert editor.image==old
    window.editor_dialog.apply();assert window.theme_manager.background==BackgroundMode.CUSTOM
    assert window.theme_manager.image==editor.image
    assert brush_mask.cache_info().currsize<=32

def test_no_history_snapshot_on_mouse_move(qtbot):
    editor=CanvasEditor();qtbot.addWidget(editor);editor.begin_stroke(QPointF(10,10));count=len(editor.history)
    for i in range(100):editor.stroke_to(QPointF(i+20,i+20))
    assert len(editor.history)==count
    editor.end_stroke();assert len(editor.history)==count+1

def test_static_theme_repaints_deterministic(window,qapp):
    window.theme_manager.set_background('Custom canvas',picture('#E09050'))
    for mode in ('Dark','Light'):
        window.theme_manager.set_mode(mode);qapp.processEvents()
        expected=window.grab().toImage()
        for _ in range(30):window.repaint();assert window.grab().toImage()==expected

def test_editor_slider_visibility_and_keyboard(window,qapp):
    from .widgets import InkSlider
    window.draw_canvas();dialog=window.editor_dialog;qapp.processEvents()
    assert isinstance(dialog.size,InkSlider) and isinstance(dialog.opacity,InkSlider)
    dialog.size.setFocus();QTest.keyClick(dialog.size,Qt.Key.Key_Right)
    assert dialog.editor.brush_size==19
    window.show_appearance();assert isinstance(window.appearance_dialog.intensity,InkSlider)

def test_cancel_does_not_apply_editor(window,qapp):
    window.draw_canvas();editor=window.editor_dialog.editor
    editor.begin_stroke(QPointF(30,30));editor.end_stroke()
    window.editor_dialog.reject();assert window.theme_manager.background==BackgroundMode.DEFAULT

@pytest.mark.parametrize('scaling',['Fill','Fit'])
def test_image_scaling_is_prepared_and_deterministic(window,scaling):
    window.theme_manager.set_background('Imported image',picture('#FF0000'))
    window.theme_manager.set_scaling(scaling)
    a=window.background_renderer.render(window.view.viewport().size(),1)
    assert a.toImage()==window.background_renderer.render(window.view.viewport().size(),1).toImage()

def test_theme_transition_keeps_full_theme_regions_readable(window,qapp):
    manager=window.theme_manager;manager.set_animations(True);manager.set_mode('Light')
    animation=window.transition.animation;animation.pause();animation.setCurrentTime(110);qapp.processEvents()
    image=window.grab().toImage();dpr=window.devicePixelRatioF()
    left=image.pixelColor(round(window.width()*.25*dpr),round(10*dpr))
    right=image.pixelColor(round(window.width()*.9*dpr),round(10*dpr))
    assert contrast(resolve_theme('Light','Neutral')['text'],left)>4.5
    assert contrast(resolve_theme('Dark','Neutral')['text'],right)>4.5
    assert window.transition.reveal

def test_animation_ticks_do_not_repaint_rows_and_input_cancels(window,qapp):
    manager=window.theme_manager;manager.set_animations(True);manager.set_mode('Light');qapp.processEvents()
    animation=window.transition.animation;animation.pause();before=window.delegate.paint_count
    for time in (40,60,80,100):animation.setCurrentTime(time);qapp.processEvents()
    assert window.delegate.paint_count==before
    window.player.slider.setFocus();QTest.keyClick(window.player.slider,Qt.Key.Key_Right)
    assert not window.transition.isVisible()
