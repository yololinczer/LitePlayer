"""11B.9: real production window, isolated INI profiles and offline evidence."""
import json
import os
from pathlib import Path
from time import perf_counter
from statistics import median
from unittest.mock import patch
from contextlib import ExitStack

import pytest
from PyQt6.QtCore import QObject, QSettings, QTimer, Qt, qInstallMessageHandler
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QWidget, QMenu, QInputDialog, QMessageBox, QFileDialog, QLabel
from PyQt6.QtTest import QTest, QSignalSpy
from PyQt6.sip import delete, isdeleted
from ui.appearance import AppearanceState, ThemeMode, Pigment, ThemeManager, resolve_theme
from ui.appearance.settings import load_appearance, save_appearance, AppearanceSettingsController, KEYS
from ui.appearance.surfaces import retint_stylesheet, window_stylesheet
from test_appearance_foundation import production_window, contrast, luminance
from test_release_scenarios import SilentEngine, drain


def prefs(settings):
    return {key: settings.value(key) for key in settings.allKeys()}


@pytest.fixture
def profile(tmp_path):
    value = QSettings(str(tmp_path/'appearance.ini'), QSettings.Format.IniFormat)
    value.setValue('legacy_unknown', 'keep'); value.setValue('volume',47); value.sync()
    return value


@pytest.mark.parametrize('mode', list(ThemeMode))
@pytest.mark.parametrize('pigment', list(Pigment))
def test_serialization_and_restart(profile, mode, pigment):
    state=AppearanceState(mode,pigment,False)
    assert save_appearance(profile,state)
    fresh=QSettings(profile.fileName(),QSettings.Format.IniFormat)
    assert load_appearance(fresh)==state
    assert fresh.value('appearance/theme_mode')==mode.value
    assert fresh.value('appearance/pigment')==pigment.value
    assert fresh.value('appearance/schema_version',type=int)==2
    assert fresh.value('legacy_unknown')=='keep' and fresh.value('volume',type=int)==47
    assert set(fresh.allKeys())=={'legacy_unknown','volume',*KEYS.values(),'appearance/schema_version'}


def test_default_profile_is_read_only(profile):
    before=prefs(profile)
    assert load_appearance(profile)==AppearanceState()
    assert prefs(profile)==before


@pytest.mark.parametrize('raw',[None,123,'???','banana',[],{'bad':True}])
def test_corrupt_values_are_safe(profile,raw):
    for key in KEYS.values(): profile.setValue(key,raw)
    before=prefs(profile)
    assert load_appearance(profile)==AppearanceState()
    assert prefs(profile)==before


@pytest.mark.parametrize('raw,expected',[(False,False),('false',False),('0',False),(0,False),('true',True),('1',True),('maybe',True)])
def test_animation_read_validation(profile,raw,expected):
    profile.setValue(KEYS['animations_enabled'],raw)
    assert load_appearance(profile).animations_enabled is expected


def test_future_schema_and_unknown_keys_preserved(profile):
    profile.setValue('appearance/schema_version',999)
    profile.setValue('appearance/future_feature','preserve')
    profile.setValue('appearance/theme_mode','light')
    assert load_appearance(profile).mode is ThemeMode.LIGHT
    before=prefs(profile)
    assert save_appearance(profile,AppearanceState(ThemeMode.LIGHT,Pigment.MOSS),('pigment',))
    assert prefs(profile)=={**before,'appearance/pigment':'moss'}


class RecordingSettings:
    def __init__(self, inner, failure=None):
        self.inner=inner; self.writes=[];self.syncs=0;self.failure=failure
    def value(self,*args,**kwargs): return self.inner.value(*args,**kwargs)
    def setValue(self,*args): self.writes.append(args);self.inner.setValue(*args)
    def sync(self):
        self.syncs+=1
        if self.failure=='exception': raise OSError('injected disk error')
        self.inner.sync()
    def status(self):return QSettings.Status.AccessError if self.failure=='status' else self.inner.status()


def test_user_action_signal_counts_and_no_feedback(production_window):
    w,settings,_=production_window; recorder=RecordingSettings(settings)
    w._appearance_settings.settings=recorder
    theme=QSignalSpy(w._appearance.themeChanged);pigment=QSignalSpy(w._appearance.pigmentChanged)
    w._appearance_panel.pigment_buttons[Pigment.MOSS].click()
    assert len(theme)==len(pigment)==1 and recorder.syncs==1
    assert recorder.writes==[('appearance/pigment','moss'),('appearance/schema_version',2)]
    w._appearance_panel.pigment_buttons[Pigment.MOSS].click()
    assert recorder.syncs==1
    w._appearance.set_mode(ThemeMode.LIGHT)
    assert w._appearance_panel.theme_buttons[ThemeMode.LIGHT].isChecked()
    assert recorder.syncs==1
    w._appearance_panel.animations_button.click()
    assert not w._appearance.state.animations_enabled
    assert recorder.writes[-1]==('appearance/animations',False) and recorder.syncs==2


@pytest.mark.parametrize('failure',['exception','status'])
def test_write_failure_is_nonblocking(production_window,failure):
    w,settings,_=production_window
    w._appearance_settings.settings=RecordingSettings(settings,failure)
    w._appearance_panel.theme_buttons[ThemeMode.LIGHT].click()
    assert w._appearance.state.mode is ThemeMode.LIGHT
    assert w._appearance_panel.error.kind=='ERROR'
    assert 'Не удалось сохранить' in w._appearance_panel.error.text()
    w._appearance_settings.settings=RecordingSettings(settings)
    w._appearance_panel.pigment_buttons[Pigment.MOSS].click()
    assert not w._appearance_panel.error.text()


def test_invalid_path_write_failure(tmp_path):
    directory=tmp_path/'is-directory';directory.mkdir()
    settings=QSettings(str(directory),QSettings.Format.IniFormat)
    assert not save_appearance(settings,AppearanceState(ThemeMode.LIGHT))
    assert directory.is_dir()


def test_read_only_profile_write_failure(tmp_path):
    # /proc is read-only even for privileged test runners; no real user profile.
    settings=QSettings('/proc/liteplayer-appearance-test/settings.ini',QSettings.Format.IniFormat)
    assert not save_appearance(settings,AppearanceState())


def test_animation_only_change_does_not_repaint_or_resolve(qapp,profile):
    manager=ThemeManager();theme=manager.theme
    visual=QSignalSpy(manager.themeChanged);flag=QSignalSpy(manager.animationSettingsChanged)
    with patch('ui.appearance.manager.resolve_theme') as resolve:
        manager.set_animations_enabled(False);manager.set_animations_enabled(False)
    assert manager.theme is theme and not resolve.called
    assert len(visual)==0 and len(flag)==1 and flag[0]==[False]
    with pytest.raises(TypeError):manager.set_animations_enabled(0)
    assert not any(key.startswith('appearance/') for key in profile.allKeys())
    delete(manager)


@pytest.fixture
def window_factory(qapp,tmp_path,monkeypatch):
    import ui.main_window as main
    from utils.cover_loader import CoverLoader
    monkeypatch.setenv('LITEPLAYER_DATA_DIR',str(tmp_path))
    settings=QSettings(str(tmp_path/'settings.ini'),QSettings.Format.IniFormat)
    windows=[]
    with patch.object(main,'QSettings',return_value=settings),patch.object(main,'AudioEngine',SilentEngine),patch.object(main,'GlobalHotkeys',return_value=None),patch.object(CoverLoader,'load_cover'),patch('requests.sessions.Session.request',side_effect=AssertionError('network disabled')):
        def construct():
            w=main.MainWindow();w._tick.stop();windows.append(w);return w
        yield construct,settings
        for w in windows:
            if isdeleted(w):continue
            w._library_service.shutdown();w._lyrics_manager.clear();w._streamer.shutdown(0)
            w._recommendations.shutdown(0);w._discord_rpc.cleanup()
            for timer in w.findChildren(QTimer):timer.stop()
            w.hide();w.deleteLater();drain()


def test_atomic_restore_before_setup_and_first_frame(window_factory):
    import ui.main_window as main
    construct,settings=window_factory
    save_appearance(settings,AppearanceState(ThemeMode.LIGHT,Pigment.MOSS,False))
    observed=[];original=main.MainWindow._setup_ui
    def setup(w):
        observed.append(w._appearance.state);original(w)
    start=perf_counter()
    with patch.object(main.MainWindow,'_setup_ui',setup):w=construct()
    construction_ms=(perf_counter()-start)*1000
    assert observed==[AppearanceState(ThemeMode.LIGHT,Pigment.MOSS,False)]
    assert w._appearance_panel.theme_buttons[ThemeMode.LIGHT].isChecked()
    w._stacked_widget.setCurrentWidget(w._settings_page);w.show();drain()
    image=w.grab().toImage()
    # The panel is transparent over the textured canvas, so test the composed
    # first frame, allowing paper grain rather than expecting a flat fill.
    assert luminance(image.pixelColor(int(95*w.devicePixelRatioF()),int(50*w.devicePixelRatioF())).name())>.6
    w._appearance_panel.pigment_buttons[Pigment.TERRACOTTA].click()
    second=construct()
    assert second._appearance.state==AppearanceState(ThemeMode.LIGHT,Pigment.TERRACOTTA,False)
    assert not second._engine.has_source()
    if evidence():(evidence()/'startup.json').write_text(json.dumps({'restored_window_construction_ms':construction_ms,'state_before_setup':'light/moss/false','first_frame':'light','restart':'light/terracotta/false'}))


def test_keyboard_and_accessibility(production_window):
    w,settings,_=production_window;p=w._appearance_panel
    w._stacked_widget.setCurrentWidget(w._settings_page);w.show();drain()
    dark=p.theme_buttons[ThemeMode.DARK];dark.setFocus()
    QTest.keyClick(dark,Qt.Key.Key_Right)
    assert p.theme_buttons[ThemeMode.LIGHT].hasFocus() and w._appearance.state.mode is ThemeMode.LIGHT
    QTest.keyClick(p.theme_buttons[ThemeMode.LIGHT],Qt.Key.Key_Return)
    first=p.pigment_buttons[Pigment.NEUTRAL];first.setFocus()
    QTest.keyClick(first,Qt.Key.Key_Right)
    assert w._appearance.state.pigment is Pigment.MOSS
    QTest.keyClick(p.pigment_buttons[Pigment.MOSS],Qt.Key.Key_Tab)
    assert w.focusWidget() is not p.pigment_buttons[Pigment.MOSS]
    p.animations_button.setFocus();QTest.keyClick(p.animations_button,Qt.Key.Key_Space)
    assert not w._appearance.state.animations_enabled
    for button in (*p.theme_buttons.values(),*p.pigment_buttons.values(),p.animations_button):
        assert button.accessibleName() and button.toolTip() and button.focusPolicy()!=Qt.FocusPolicy.NoFocus
    assert p.pigment_buttons[Pigment.MOSS].focusPolicy() & Qt.FocusPolicy.TabFocus
    assert p.pigment_buttons[Pigment.MOSS].isChecked()


def populate(w):
    from test_appearance_library_search import results,snapshot
    from test_appearance_artist_album_lyrics import artist_data,album_data,synced,complete_album
    from test_appearance_home_recommendations import items
    w._spotify_search.set_search_results(results(20));w._library_page.set_snapshot(snapshot(50))
    w._on_artist_fetch_completed(artist_data());w._on_album_fetch_completed(album_data())
    complete_album(w._album_view)
    w._flush_queue_side_effects()
    w._lyrics_widget.set_lyrics(synced(50));w._lyrics_widget.update_current_line(9750)
    for tag in ('for_you','similar','mix'):w._recommendations_page.set_results(tag,items(20))
    w._stacked_widget.setCurrentWidget(w._settings_page);w.resize(1280,720);w.show();drain()


def evidence():
    value=os.environ.get('LITEPLAYER_SETTINGS_EVIDENCE_DIR')
    if value:
        p=Path(value);p.mkdir(parents=True,exist_ok=True);return p


def save_image(widget,name):
    if evidence():assert widget.grab().save(str(evidence()/f'{name}.png'))


def test_ten_combinations_popups_and_screenshots(production_window):
    w,settings,_=production_window;populate(w);messages=[]
    previous=qInstallMessageHandler(lambda kind,context,message:messages.append(message))
    try:
        for mode in ThemeMode:
            for pigment in Pigment:
                state=AppearanceState(mode,pigment);w._appearance.set_state(state);drain()
                p=w._appearance_panel
                assert p.theme_buttons[mode].isChecked() and p.pigment_buttons[pigment].isChecked()
                save_image(w,f'11b9-settings-{mode.value}-{ "blue" if pigment is Pigment.DUSTY_BLUE else pigment.value}')
                menu=QMenu(w);menu.setStyleSheet('QMenu {background:#141414;color:#e8e8e8;}')
                menu.addAction('Воспроизвести');menu.addAction('Следующим');menu.addAction('Недоступно').setEnabled(False)
                menu.show();drain();assert menu.property('appearanceLegacySurface')
                assert menu.palette().color(QPalette.ColorRole.WindowText)==QColor(w._appearance.theme.text_primary)
                assert contrast(w._appearance.theme.text_primary,w._appearance.theme.bg_elevated)>=4.5
                menu.grab();menu.hide();delete(menu)
        warnings=[m for m in messages if any(x in m.lower() for x in ('unknown property','could not parse','stylesheet parser'))]
        assert not warnings,warnings
    finally:qInstallMessageHandler(previous)
    assert not any(key.startswith('appearance/') for key in settings.allKeys())


@pytest.mark.parametrize('width,height',[(1100,680),(1280,720),(1440,900),(1920,1080)])
def test_geometry_reachable_controls(production_window,width,height):
    w,_,_=production_window;w.resize(width,height);w._stacked_widget.setCurrentWidget(w._settings_page);w.show();drain()
    p=w._appearance_panel
    assert p.width()>=5*94+4*6
    assert all(b.width()>=94 and b.height()>=42 for b in p.pigment_buttons.values())
    scroll=w._settings_page;bar=scroll.verticalScrollBar();bar.setValue(bar.maximum());drain()
    assert scroll.widget().height()>=scroll.viewport().height()
    last=scroll.widget().layout().itemAt(scroll.widget().layout().count()-2).widget()
    assert last.isVisible()
    assert scroll.viewport().rect().intersects(last.geometry().translated(scroll.widget().pos()))


def test_surfaces_are_scoped_and_lifecycle_safe(production_window):
    w,_,_=production_window
    unrelated=QInputDialog();unrelated.setStyleSheet('QLabel {color:#123456;}');unrelated.show();drain()
    assert not unrelated.property('appearanceLegacySurface')
    w._show_equalizer_dialog();eq=w._eq_dialog;drain()
    from PyQt6.QtWidgets import QSlider,QComboBox
    values=[(s,s.value()) for s in eq.findChildren(QSlider)]
    presets=[(c,c.currentText()) for c in eq.findChildren(QComboBox)]
    dsp=(w._eq_manager.get_gains(),w._eq_manager.is_enabled())
    gain_changes=QSignalSpy(w._eq_manager.gainsChanged)
    enable_changes=QSignalSpy(w._eq_manager.enabledChanged)
    dialog=QInputDialog(w);dialog.setLabelText('Название плейлиста');dialog.show();drain()
    box=QMessageBox(w);box.setText('Удалить плейлист?');box.show();drain()
    file_dialog=QFileDialog(w);file_dialog.setOption(QFileDialog.Option.DontUseNativeDialog);file_dialog.show();drain()
    for mode in ThemeMode:
        w._appearance.set_mode(mode);drain()
        for surface in (eq,dialog,box,file_dialog):
            assert surface.property('appearanceLegacySurface')
            assert surface.palette().color(QPalette.ColorRole.WindowText)==QColor(w._appearance.theme.text_primary)
            surface.grab()
        assert [(s,s.value()) for s,_ in values]==values
        assert [(c,c.currentText()) for c,_ in presets]==presets
        assert (w._eq_manager.get_gains(),w._eq_manager.is_enabled())==dsp
        assert len(gain_changes)==len(enable_changes)==0
        save_image(eq,f'11b9-eq-{mode.value}')
        if mode is ThemeMode.LIGHT:save_image(dialog,'11b9-dialog-light');save_image(eq,'11b9-light-eq')
    for obj in (dialog,box,file_dialog,unrelated):obj.hide();delete(obj)
    w._appearance.set_pigment(Pigment.MOSS)
    assert not any(not isdeleted(s) and s in (dialog,box,file_dialog) for s in w._appearance_surfaces.surfaces)


def state_snapshot(w):
    return (w._playlist.session_snapshot(),w._stacked_widget.currentWidget(),w._current_track_info,
            w._player_bar.volume_slider.value(),w._lyrics_widget._current_line_index,
            w._lyrics_widget._current_lyrics_data.copy(),w._library_page.filter.text(),
            tuple(w._album_view._track_items),tuple(w._artist_view._top_tracks))


def test_hundred_themes_five_hundred_pigments_no_backend_or_persistence(production_window):
    w,settings,_=production_window;populate(w)
    before=state_snapshot(w);stored=prefs(settings);controls=tuple(w._appearance_panel.findChildren(QWidget))
    count=len(w.findChildren(QObject))
    with ExitStack() as stack:
        mocks=[stack.enter_context(patch.object(obj,method)) for obj,method in (
            (w._engine,'play'),(w._engine,'stop'),(w._engine,'set_volume'),
            (w._playlist,'set_tracks'),(w._playlist,'play_at_index'),
            (w._streamer,'search'),(w._library_service,'rescan'),(w._library_service,'search'),
            (w._lyrics_manager,'fetch_lyrics'),(w._recommendations,'request_for_you'),
            (w._recommendations,'request_similar_to'),(w._recommendations,'request_mix'),
            (settings,'setValue'),(settings,'sync'))]
        from utils.cover_loader import CoverLoader
        mocks.append(stack.enter_context(patch.object(CoverLoader,'load_cover')))
        mocks.append(stack.enter_context(patch.object(w._play_stats,'record_play')))
        mocks.append(stack.enter_context(patch('utils.sqlite_store.sqlite3.connect',side_effect=AssertionError('appearance DB access'))))
        for i in range(100):w._appearance.set_mode(list(ThemeMode)[(i+1)%2])
        for i in range(500):w._appearance.set_pigment(list(Pigment)[(i+1)%5])
        assert all(m.call_count==0 for m in mocks)
    drain();assert state_snapshot(w)==before and prefs(settings)==stored
    assert tuple(w._appearance_panel.findChildren(QWidget))==controls
    assert len(w.findChildren(QObject))==count
    from ui.appearance import icons,sketch,texture
    assert icons._cache_info()['entries']<=128 and sketch._cache_info()['currsize']<=256 and texture._cache_info()['entries']<=32
    assert retint_stylesheet.cache_info().currsize<=128 and window_stylesheet.cache_info().currsize<=2


def measured(fn,n=20):
    samples=[]
    for _ in range(n):
        start=perf_counter();fn();samples.append((perf_counter()-start)*1000)
    return dict(median_ms=median(samples),p95_ms=sorted(samples)[int(n*.95)])


def test_cross_page_light_and_performance(production_window):
    w,settings,_=production_window;populate(w);report={}
    report['restore']=measured(lambda:resolve_theme(load_appearance(QSettings(settings.fileName(),QSettings.Format.IniFormat))),100)
    for name,page in (('home',w._dashboard_page),('library',w._library_page),('search',w._dashboard_page),
                      ('queue',w._queue_page),('artist',w._artist_view_page),('album',w._album_view_page),
                      ('lyrics',w._lyrics_page),('recommendations',w._recommendations_page),('settings',w._settings_page)):
        w._stacked_widget.setCurrentWidget(page);assert w._stacked_widget.currentWidget() is page
        before=state_snapshot(w)
        costs={}
        for mode in ThemeMode:
            w._appearance.set_mode(mode);drain()
            costs[mode.value]=measured(lambda:page.grab(),5)
            assert state_snapshot(w)==before
            if mode is ThemeMode.LIGHT:save_image(w,f'11b9-light-{name}')
        report['repaint_'+name]=costs
    def light():w._appearance.set_mode(ThemeMode.DARK);start=perf_counter();w._appearance.set_mode(ThemeMode.LIGHT);return (perf_counter()-start)*1000
    def dark():w._appearance.set_mode(ThemeMode.LIGHT);start=perf_counter();w._appearance.set_mode(ThemeMode.DARK);return (perf_counter()-start)*1000
    for label,operation in (('dark_to_light',light),('light_to_dark',dark)):
        samples=[operation() for _ in range(20)];report[label]={'median_ms':median(samples),'p95_ms':sorted(samples)[19]}
    iterator=iter(list(Pigment)*4);report['pigment']=measured(lambda:w._appearance.set_pigment(next(iterator)))
    # Characterize all consumers if the preferred 50 ms budget is exceeded.
    # Do not optimize unrelated row construction or introduce transitions here.
    if report['dark_to_light']['median_ms']>50:
        import cProfile,pstats
        w._appearance.set_mode(ThemeMode.DARK)
        profiler=cProfile.Profile();profiler.enable();w._appearance.set_mode(ThemeMode.LIGHT);profiler.disable()
        stats=pstats.Stats(profiler)
        report['consumer_profile_ms']={f'{Path(file).name}:{name}':round(values[3]*1000,3)
            for (file,line,name),values in stats.stats.items() if name in
            ('_apply_styles','_apply_shell_theme','apply_recommendations_theme','apply_search_theme','apply_context_theme')}
    if evidence():(evidence()/'performance.json').write_text(json.dumps(report,indent=2))


def test_dpi_capture(production_window):
    w,_,_=production_window;w.resize(1100,680);w._stacked_widget.setCurrentWidget(w._settings_page);w.show();drain()
    ratio=w.devicePixelRatioF();assert ratio==float(os.environ.get('QT_SCALE_FACTOR','1'))
    for mode in ThemeMode:
        w._appearance.set_mode(mode);w._appearance_panel.theme_buttons[mode].setFocus();drain()
        for button in w._appearance_panel.pigment_buttons.values():
            assert button.width()>=94 and button.height()>=42
            raster=button.grab();assert raster.width()>=button.width()*ratio-1
        save_image(w,f'11b9-settings-dpi-{mode.value}')
        w._show_equalizer_dialog();drain();save_image(w._eq_dialog,f'11b9-eq-dpi-{mode.value}');w._eq_dialog.hide()
    if evidence():(evidence()/'dpi.json').write_text(json.dumps({'dpr':ratio,'logical_size':[w.width(),w.height()]}))


@pytest.mark.parametrize('scale',['1','1.25','1.5','2'])
def test_actual_hidpi(tmp_path,scale):
    import subprocess,sys,shutil
    env=os.environ.copy();env['QT_SCALE_FACTOR']=scale;env['LITEPLAYER_SETTINGS_EVIDENCE_DIR']=str(tmp_path)
    result=subprocess.run([sys.executable,'-m','pytest','-q','tests/test_appearance_settings.py::test_dpi_capture'],env=env,capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stdout+result.stderr
    if evidence():shutil.copytree(tmp_path,evidence()/f'dpi-{scale}',dirs_exist_ok=True)


def test_removed_active_legacy_line_height(qapp):
    import re
    from ui.styles import get_default_stylesheet
    current=re.search(r'QLabel\[lyricsContent="true"\]\s*\{[^}]+\}',get_default_stylesheet()).group()
    assert 'line-height' not in current
    # Qt 6.8 silently parses line-height but QLabel ignores it. Check the
    # actual layout against the cleaned rule rather than inventing a warning.
    label=QLabel('Lyrics');label.setProperty('lyricsContent',True)
    messages=[];old=qInstallMessageHandler(lambda kind,ctx,text:messages.append(text))
    try:
        label.setStyleSheet(current.replace('}', 'line-height: 1.6; }'));label.show();drain();label.grab()
        old_hint=label.sizeHint()
        messages.clear();label.setStyleSheet(current);label.grab()
        assert label.sizeHint()==old_hint
        assert not any('Unknown property' in m for m in messages)
    finally:label.hide();delete(label);qInstallMessageHandler(old)


def test_actual_context_menus_actions_preserved(production_window):
    w,_,_=production_window;populate(w)
    from ui.spotify_search_widget import SearchResultItemWidget
    factories=(lambda:w._queue_widget.context_menu(w._queue_model.index(0)),
               lambda:w._album_view._track_items[0].track_menu(),
               lambda:w._spotify_search.findChildren(SearchResultItemWidget)[0].track_menu())
    for mode in ThemeMode:
        w._appearance.set_mode(mode)
        for n,factory in enumerate(factories):
            menu=factory();actions=tuple(menu.actions());labels=[a.text() for a in actions]
            menu.show();menu.setActiveAction(actions[0]);drain()
            assert tuple(menu.actions())==actions and [a.text() for a in menu.actions()]==labels
            assert menu.property('appearanceLegacySurface')
            assert menu.palette().color(QPalette.ColorRole.WindowText)==QColor(w._appearance.theme.text_primary)
            save_image(menu,f'11b9-menu-{mode.value}-{n}');menu.hide();delete(menu)


def test_corrupt_ini_does_not_destroy_legacy_profile(tmp_path):
    file=tmp_path/'broken.ini';file.write_text('[appearance\ntheme_mode=light\n')
    settings=QSettings(str(file),QSettings.Format.IniFormat)
    # QSettings salvages the valid known field from this malformed section.
    # Keep that validated value; never rewrite a corrupt file just to read it.
    assert load_appearance(settings)==AppearanceState(ThemeMode.LIGHT)
    assert settings.status()==QSettings.Status.FormatError
    assert file.read_text()=='[appearance\ntheme_mode=light\n'


def test_destroyed_panel_does_not_receive_controller_callbacks(production_window):
    w,settings,_=production_window;panel=w._appearance_panel
    delete(panel)
    w._appearance.set_mode(ThemeMode.LIGHT)
    w._appearance_settings.save_failed.emit('Не удалось сохранить')
    w._appearance_settings.saved.emit()
    assert isdeleted(panel)


def test_remaining_playlist_surface_light(production_window):
    from integrations.playlist_manager import Playlist
    from ui.playlist_widget import PlaylistItemWidget
    w,_,_=production_window
    w._stacked_widget.setCurrentWidget(w._playlists_page);w.show();drain()
    root=w._playlist_list_widget
    assert root.property('appearanceLegacySurface')
    # No DB mutation or cover network; a presentation-only existing row.
    playlist=Playlist(id=123,name='Плейлист — 夜')
    row=PlaylistItemWidget(playlist,root);row.show();drain()
    for mode in ThemeMode:
        w._appearance.set_mode(mode);drain()
        assert row.property('appearanceLegacySurface')
        assert row._name_label.palette().color(QPalette.ColorRole.WindowText)==QColor(w._appearance.theme.text_primary)
        if mode is ThemeMode.LIGHT:save_image(w,'11b9-light-playlists')
    row.hide();delete(row)


def test_eq_checked_indicator_remains_distinct_in_all_combinations():
    template='QCheckBox::indicator:checked {background-color:#3ddc84;border:1px solid #3ddc84;} QCheckBox::indicator {background-color:#262626;}'
    for mode in ThemeMode:
        for pigment in Pigment:
            theme=resolve_theme(AppearanceState(mode,pigment))
            style=retint_stylesheet(template,theme)
            assert f'background-color:{theme.pigment_primary}' in style
            assert f'border:1px solid {theme.selected_edge}' in style
            assert theme.pigment_primary!=theme.bg_elevated
