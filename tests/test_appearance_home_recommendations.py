"""Offline characterization/evidence of the actual Dashboard and recommendations."""
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QWidget, QScrollArea, QPushButton
from PyQt6.QtTest import QSignalSpy, QTest
from test_appearance_foundation import production_window
from test_release_scenarios import drain
from test_appearance_library_search import results
from ui.spotify_search_widget import SearchResultItemWidget

TAGS=('for_you','similar','mix')
SEED=dict(title='Текущий трек',artist='Исполнитель',video_id='home-seed',duration_ms=123000)


def items(count=20):
    return [dict(title=f'Рекомендация {i} — 漢字 🎵',artist='Исполнитель',subtitle='Исполнитель · Альбом',video_id=f'rec-{i}',duration_ms=123000,reason=f'Причина {i}: потому что вы слушали исполнителя',cover_url='') for i in range(count)]


def rows(page,tag='for_you'):
    layout=page.sections[tag][1]
    return [layout.itemAt(i).widget() for i in range(layout.count())]


def test_characterization(production_window):
    w,_,_=production_window;home=w._dashboard_page;page=w._recommendations_page
    assert home.layout().indexOf(w._spotify_search)>=0 and home.layout().indexOf(w._library_button)>=0
    assert home.layout().indexOf(w._now_card)==-1 and home.layout().indexOf(w._dashboard_results)==-1
    assert tuple(page.sections)==TAGS
    page.set_context(SEED);data=items(25);page.set_results('for_you',data)
    assert len(rows(page))==20 and [r._raw_data for r in rows(page)]==data[:20]
    assert rows(page)[0].toolTip()==data[0]['reason'] and rows(page)[0]._add_btn.isHidden() and rows(page)[0]._type_label.isHidden()
    page.set_state('similar','ERROR');assert page.states['for_you']=='READY' and page.states['similar']=='ERROR'
    page.set_context(dict(SEED));assert len(rows(page))==20


def evidence():
    value=os.environ.get('LITEPLAYER_HOME_EVIDENCE_DIR')
    if value:
        path=Path(value);path.mkdir(parents=True,exist_ok=True);return path


def record(name,values):
    if evidence():(evidence()/f'{name}.json').write_text(json.dumps(values,indent=2))


def measured(operation,n=20):
    samples=[]
    for _ in range(n):
        start=perf_counter();operation();samples.append((perf_counter()-start)*1000)
    return dict(median=median(samples),p95=sorted(samples)[int(n*.95)])


def switcher(w):
    from ui.appearance import Pigment
    pigments=iter(list(Pigment)*4)
    return lambda:w._appearance.set_pigment(next(pigments))


@pytest.mark.parametrize('sections,count',[(1,10),(3,10),(3,20)])
def test_recommendations_performance(production_window,sections,count):
    w,_,_=production_window;page=w._recommendations_page;page.set_context(SEED)
    w.resize(1280,720);w._stacked_widget.setCurrentWidget(page);w.show();drain()
    def render():
        for tag in TAGS[:sections]:page.set_results(tag,items(count))
        drain()
    start=perf_counter();render();cold=(perf_counter()-start)*1000
    scroll=page.findChild(QScrollArea);bar=scroll.verticalScrollBar()
    values={'cold':cold,'warm':measured(render,5),'repaint':measured(scroll.viewport().repaint),
            'scroll':measured(lambda:(bar.setValue((bar.value()+40)%max(1,bar.maximum())),scroll.viewport().grab())),
            'theme':measured(switcher(w)), 'objects':len(page.findChildren(QObject)), 'widgets':len(page.findChildren(QWidget))}
    assert sum(len(rows(page,t)) for t in TAGS)==sections*count
    record(f'recommendations-performance-{sections}-{count}',values)


@pytest.mark.parametrize('populated',[False,True])
def test_home_performance(production_window,populated):
    w,_,_=production_window;w.resize(1280,720);w.show();drain()
    if populated:
        w._spotify_search.set_search_results(results(20))
        for tag in TAGS:w._recommendations_page.set_results(tag,items(20))
    scroll=w._spotify_search.findChild(QScrollArea);bar=scroll.verticalScrollBar()
    values={'repaint':measured(w._dashboard_page.repaint),
            'scroll':measured(lambda:(bar.setValue((bar.value()+40)%max(1,bar.maximum())),scroll.viewport().grab())),
            'theme':measured(switcher(w)), 'objects':len(w._dashboard_page.findChildren(QObject))}
    record(f'home-performance-{populated}',values)


def test_capture_home_recommendations(production_window):
    if evidence() is None:return
    from PyQt6.QtGui import QPixmap
    from ui.appearance import ThemeMode
    from ui.widgets import apply_cover
    w,_,_=production_window;page=w._recommendations_page;w.resize(1280,720);w.show()
    def save(name):
        for _ in range(4):drain()
        assert w.grab().save(str(evidence()/f'11b8-{name}.png'))
    save('home-default');save('home-empty')
    w._player_bar.set_track_info(SEED['title'],SEED['artist']);w._player_bar.set_playing(True)
    art=QPixmap(200,200);art.fill(Qt.GlobalColor.blue);w._player_bar._cover.set_source(art);w._player_bar._cover._fade_timer.stop();w._player_bar._cover._opacity=1.0
    save('home-playing');w._spotify_search.set_search_results(results(10));save('home-with-search')
    w.resize(1100,680);save('home-minimum');w.resize(1280,720)
    w._stacked_widget.setCurrentWidget(page);save('recommendations-default');page.set_context(SEED)
    for tag in TAGS:page.set_results(tag,items(2))
    save('recommendations-three-sections');rows(page)[0]._play_btn.setFocus();save('recommendations-reason')
    # The existing reason lives in a native tooltip, outside the window grab.
    from PyQt6.QtWidgets import QToolTip, QApplication
    row=rows(page)[0];QToolTip.showText(row.mapToGlobal(row.rect().center()),row.toolTip(),row);drain()
    for tip in QApplication.topLevelWidgets():
        if tip.metaObject().className()=='QTipLabel':assert tip.grab().save(str(evidence()/'11b8-recommendations-reason-tooltip.png'))
    QToolTip.hideText()
    for tag in TAGS:page.set_results(tag,[])
    save('recommendations-empty');page.set_state('similar','ERROR');save('recommendations-error')
    page.set_state('for_you','LOADING');save('recommendations-loading')
    if os.environ.get('QT_SCALE_FACTOR')=='2':save('200dpi')
    w._appearance.set_mode(ThemeMode.LIGHT)
    for tag in TAGS:page.set_results(tag,items(2))
    for target,name in ((w._dashboard_page,'home'),(page,'recommendations')):
        w._stacked_widget.setCurrentWidget(target);save(f'light-{name}-internal')
    record('dpi-geometry',dict(dpr=w.devicePixelRatioF(),queue_width=w._queue_panel.width(),sidebar=w._sidebar.width(),player=w._player_bar.height()))


def populate(page):
    page.set_context(SEED)
    for tag in TAGS:page.set_results(tag,items())


@pytest.mark.parametrize('target',['home','recommendations'])
def test_hundred_refreshes_in_place_no_side_effects(production_window,qapp,target):
    from contextlib import ExitStack
    from ui.appearance import AppearanceState, Pigment, ThemeMode
    from utils.cover_loader import CoverLoader
    w,settings,_=production_window;page=w._recommendations_page;populate(page)
    w._spotify_search.set_search_results(results(20))
    with patch.object(w._library_service,'search'):w._dashboard_search.setText('Кириллица — query')
    w._library_service._query_pool.waitForDone(1000)
    w._stacked_widget.setCurrentWidget(w._dashboard_page if target=='home' else page);w.show();drain()
    page.set_state('similar','ERROR');page.set_state('mix','LOADING')
    bar=page.findChild(QScrollArea).verticalScrollBar();bar.setValue(120);(w._dashboard_search if target=='home' else page.refresh_button).setFocus();drain()
    def state():
        return (tuple(page.sections),page.context,dict(page.states),
                tuple((r,r._raw_data.copy(),r.toolTip(),r.accessibleDescription()) for tag in TAGS for r in rows(page,tag)),
                tuple(page.sections[tag][0].text() for tag in TAGS),bar.value(),qapp.focusWidget(),
                w._stacked_widget.currentWidget(),w._dashboard_search.text(),w._playlist.session_snapshot(),
                w._current_track_info,w._player_bar._title.full_text(),
                dict(w._recommendations._generations),dict(w._streamer._generations),dict(w._library_service._generations),
                len(w.findChildren(QObject)))
    before=state();saved={k:settings.value(k) for k in settings.allKeys()}
    with ExitStack() as stack:
        guards=[stack.enter_context(patch.object(obj,name)) for obj,names in (
            (w._recommendations,('request_for_you','request_similar_to','request_mix')),
            (w._recommendations.engine,('recommend_for_you','similar_to_artist','build_mix')),
            (w._play_stats,('record_play','all_stats','backfill_from_history','get_cached_similar')),
            (w._engine,('play','pause','stop','set_volume')),
            (w._playlist,('set_tracks','add_track','play_at_index')),
            (w._streamer,('search','resolve')),
            (w._library_service,('search','rescan','refresh','configure')),
            (settings,('setValue',)),(CoverLoader,('load_cover',)),
        ) for name in names]
        guards.append(stack.enter_context(patch('utils.sqlite_store.sqlite3.connect',side_effect=AssertionError('appearance DB access'))))
        for i in range(100):
            w._appearance.set_state(AppearanceState(list(ThemeMode)[i%2],list(Pigment)[i%5]))
            assert state()==before
        assert all(g.call_count==0 for g in guards)
    assert saved=={k:settings.value(k) for k in settings.allKeys()}


@pytest.mark.parametrize('state',['IDLE','LOADING','EMPTY','ERROR','READY'])
def test_independent_state_presentation(production_window,state):
    from ui.appearance import ThemeMode
    from ui.appearance.states import StateBlock
    w,_,_=production_window;page=w._recommendations_page;populate(page);others=rows(page,'mix')
    page.set_state('similar',state);status=page.sections['similar'][0];message=status.text()
    w._appearance.set_mode(ThemeMode.LIGHT)
    assert isinstance(status,StateBlock) and status.kind==state and status.text()==message
    assert rows(page,'mix')==others and page.states['mix']=='READY'


@pytest.mark.parametrize('action',['play','next','queue','refresh'])
def test_action_once_after_hundred_updates(production_window,action):
    from ui.appearance import ThemeMode
    w,_,_=production_window;page=w._recommendations_page;page.set_results('for_you',items(1))
    row=rows(page)[0];spy=QSignalSpy(getattr(page,action+'_requested'))
    for i in range(100):w._appearance.set_mode(ThemeMode.LIGHT if i%2==0 else ThemeMode.DARK)
    with patch.object(w,'_on_spotify_track_selected'),patch.object(w,'_add_search_track_to_queue'),patch.object(w,'_play_search_track_next'),patch.object(w._recommendations._pool,'start'),patch.object(w._streamer._pool,'start'):
        # Native menu actions preserve the original signal dispatch, including payload normalization.
        if action=='refresh':page.refresh_button.click()
        else:
            menu=row.track_menu();menu.actions()[['play','next','queue'].index(action)].trigger();menu.deleteLater()
    assert len(spy)==1
    if action!='refresh':
        assert spy[0][0]['video_id']==items(1)[0]['video_id'] and spy[0][0]['reason']==items(1)[0]['reason']


def test_service_stale_generation_order_and_reasons(production_window):
    from ui.appearance import Pigment
    w,_,_=production_window;service=w._recommendations;page=w._recommendations_page
    with patch.object(service._pool,'start'):
        service.request_for_you();old=service._generations['for_you'];service.request_for_you()
    current=service._generations['for_you'];data=items(5)
    service._accept_result('for_you',current,data)
    refs=rows(page);w._appearance.set_pigment(Pigment.MOSS)
    service._accept_result('for_you',old,list(reversed(data)))
    assert rows(page)==refs and [r._raw_data for r in refs]==data
    assert [r.toolTip() for r in refs]==[d['reason'] for d in data]


def test_same_context_preserves_rows_and_order(production_window):
    w,_,_=production_window;page=w._recommendations_page;populate(page)
    before=[rows(page,t) for t in TAGS];page.set_context(dict(SEED));page.apply_theme(w._appearance.theme)
    assert [rows(page,t) for t in TAGS]==before
    assert page.context=='youtube:home-seed'


def test_cap_before_dedup_preserved(production_window):
    w,_,_=production_window;page=w._recommendations_page
    data=[items(1)[0]]*20+items(10)[1:];page.set_results('for_you',data)
    assert len(rows(page))==1 and rows(page)[0]._raw_data is data[0]


def test_repeated_data_refresh_bounded(production_window):
    from PyQt6.sip import isdeleted
    w,_,_=production_window;page=w._recommendations_page;populate(page);drain()
    count=len(page.findChildren(QObject));old=[r for t in TAGS for r in rows(page,t)]
    for _ in range(12):
        populate(page);drain();assert len(page.findChildren(QObject))==count
    assert all(isdeleted(r) for r in old)
    assert len(page.findChildren(SearchResultItemWidget))==60


def test_render_theme_no_io(production_window):
    from contextlib import ExitStack
    from ui.appearance import Pigment
    from utils.cover_loader import CoverLoader
    w,_,_=production_window;populate(w._recommendations_page);w.show();drain()
    with ExitStack() as stack:
        guards=[stack.enter_context(patch(name,side_effect=AssertionError('presentation IO'))) for name in
                ('builtins.open','pathlib.Path.open','pathlib.Path.stat','requests.sessions.Session.request')]
        guards.append(stack.enter_context(patch.object(CoverLoader,'load_cover',side_effect=AssertionError('cover refetch'))))
        for target in (w._dashboard_page,w._recommendations_page):
            w._stacked_widget.setCurrentWidget(target);w._appearance.set_pigment(Pigment.OCHRE);target.grab()
        assert all(g.call_count==0 for g in guards)


def test_destroyed_recommendations_disconnect(production_window):
    from PyQt6.sip import delete
    from ui.appearance import Pigment
    w,_,_=production_window;page=w._recommendations_page;populate(page)
    delete(page);w._appearance.set_pigment(Pigment.MOSS)
    w._queue_model.dataChanged.emit(w._queue_model.index(0,0),w._queue_model.index(0,0),[])
    w._engine.playback_state_changed.emit('paused')


def test_deleted_row_cover_dispatch_preserved(production_window):
    from PyQt6.sip import delete
    from PyQt6.QtGui import QPixmap
    from utils.cover_loader import CoverLoader
    w,_,_=production_window;page=w._recommendations_page;callbacks=[];url='https://fixture.invalid/recommendation'
    with patch.object(CoverLoader,'load_cover',side_effect=lambda source,cb:callbacks.append(cb)):
        page.set_results('for_you',[dict(items(1)[0],cover_url=url)])
    row=rows(page)[0];delete(row);loader=CoverLoader.instance();received=[];loader._pending[url]=callbacks+[received.append]
    art=QPixmap(16,16);art.fill(Qt.GlobalColor.blue);loader._resolve(url,art)
    assert len(received)==1 and url not in loader._pending
    # Remove the deleted layout item before subsequent appearance refresh.
    page.sections['for_you'][1].takeAt(0)


@pytest.mark.parametrize('width,height',[(1100,680),(1280,720),(1440,900),(1920,1080)])
def test_home_recommendations_geometry(production_window,width,height):
    w,_,_=production_window;populate(w._recommendations_page);w._spotify_search.set_search_results(results(20));w.resize(width,height);w.show()
    for page in (w._dashboard_page,w._recommendations_page):
        w._stacked_widget.setCurrentWidget(page);drain()
        assert (w._queue_panel.width(),w._player_bar.height(),w._sidebar.width())==(300,92,84)
        assert page.width()==width-384 and w.width()==width
    record(f'geometry-{width}',dict(width=width,height=height,queue=300,player=92,sidebar=84))


def test_long_metadata_accessibility(production_window):
    w,_,_=production_window;page=w._recommendations_page
    data=dict(items(1)[0],title='Очень длинное название 漢字 🎵 '*60,artist='Исполнитель '*40,reason='Причина '*200)
    page.set_results('for_you',[data]);w.resize(1100,680);w._stacked_widget.setCurrentWidget(page);w.show();drain();row=rows(page)[0]
    assert row.toolTip()==data['reason'] and row.accessibleDescription()==data['reason']
    assert row._title_label.full_text()==data['title'] and row._title_label.toolTip()==data['title']
    assert all(label.accessibleName()==label.full_text() for label in page._section_titles)
    assert w.width()==1100 and row.width()<=page.width()


def test_accepted_playing_marker(production_window):
    w,_,_=production_window;page=w._recommendations_page;page.set_results('for_you',items(2));row=rows(page)[0]
    w._playing_queue_key='youtube:rec-0';w._queue_model.playing=True;w._queue_model.accepted=False;page._refresh_playing()
    assert row.accessibleDescription()==row.toolTip()
    w._queue_model.accepted=True;page._refresh_playing()
    assert row.accessibleDescription()=='Воспроизводится. '+row.toolTip()
    w._queue_model.playing=False;page._refresh_playing();assert row.accessibleDescription()==row.toolTip()


def test_home_focus_search_and_route_preserved(production_window,qapp):
    from ui.appearance import Pigment
    w,_,_=production_window;w.show();drain();home=w._dashboard_page;search=w._spotify_search
    with patch.object(w._library_service,'search'):w._dashboard_search.setText('Запрос — 漢字')
    w._dashboard_search.setFocus();drain()
    chain=[];node=w._dashboard_search
    for _ in range(30):node=node.nextInFocusChain();chain.append(node)
    w._appearance.set_pigment(Pigment.MOSS);drain()
    assert qapp.focusWidget() is w._dashboard_search and w._dashboard_search.text()=='Запрос — 漢字'
    after=[];node=w._dashboard_search
    for _ in range(30):node=node.nextInFocusChain();after.append(node)
    assert after==chain and w._nav_pages[w._nav_buttons[0]] is home and search.parent() is home
    w._library_button.click();assert w._stacked_widget.currentWidget() is w._library_page


def test_home_native_search_new_query_wins(production_window):
    from core.cache import YTMusicTrack
    from ui.appearance import Pigment
    w,_,_=production_window
    with patch.object(w._streamer._pool,'start'),patch.object(w._library_service,'search'):
        w._dashboard_search.setText('A');w._on_search_triggered();a=w._streamer._generations['search']
        w._dashboard_search.setText('B');w._on_search_triggered();b=w._streamer._generations['search']
        w._appearance.set_pigment(Pigment.MOSS)
        w._streamer._on_search_completed(b,[YTMusicTrack('B','B',['Artist'])]);data=w._spotify_search._search_raw_results
        w._streamer._on_search_completed(a,[YTMusicTrack('A','A',['Artist'])])
        assert w._spotify_search._search_raw_results is data and data['Songs'][0]['video_id']=='B'


def test_prepared_artwork_unchanged(production_window):
    from PyQt6.QtGui import QPixmap
    from ui.appearance import ThemeMode, Pigment
    from ui.widgets import apply_cover
    w,_,_=production_window;w.show();art=QPixmap(200,200);art.fill(Qt.GlobalColor.blue)
    w._player_bar._cover.set_source(art);w._player_bar._cover._fade_timer.stop();w._player_bar._cover._opacity=1.0;w._now_cover.set_source(art);w._now_cover._fade_timer.stop();w._now_cover._opacity=1.0
    for mode in ThemeMode:
        for pigment in Pigment:
            w._appearance.set_mode(mode);w._appearance.set_pigment(pigment);drain()
            image=w._player_bar._cover.grab().toImage();assert image.pixelColor(image.rect().center())==Qt.GlobalColor.blue
    assert w.devicePixelRatioF()==float(os.environ.get('QT_SCALE_FACTOR','1'))


@pytest.mark.parametrize('scale',['1','1.25','1.5','2'])
def test_home_recommendations_dpi(tmp_path,scale):
    import subprocess,sys,shutil
    env=os.environ.copy();env['QT_SCALE_FACTOR']=scale;env['LITEPLAYER_HOME_EVIDENCE_DIR']=str(tmp_path)
    r=subprocess.run([sys.executable,'-m','pytest','-q','tests/test_appearance_home_recommendations.py::test_capture_home_recommendations','tests/test_appearance_home_recommendations.py::test_prepared_artwork_unchanged'],env=env,capture_output=True,text=True,timeout=60)
    assert r.returncode==0,r.stdout+r.stderr
    if evidence():shutil.copytree(tmp_path,evidence()/f'dpi-{scale}',dirs_exist_ok=True)


def test_now_art_stale_url_still_rejected(production_window):
    from PyQt6.QtGui import QPixmap
    from ui.appearance import Pigment
    w,_,_=production_window;w.show();drain();blue=QPixmap(64,64);blue.fill(Qt.GlobalColor.blue)
    red=QPixmap(64,64);red.fill(Qt.GlobalColor.red)
    w._current_now_cover_url='B';w._player_bar._current_cover_url='B'
    w._update_album_art(blue,'B');key=w._now_cover._source.cacheKey()
    player_key=w._player_bar._cover._source.cacheKey()
    w._appearance.set_pigment(Pigment.MOSS);w._update_album_art(red,'A')
    assert w._now_cover._source.cacheKey()==key
    assert w._player_bar._cover._source.cacheKey()==player_key
    w._player_bar._cover._fade_timer.stop();w._player_bar._cover._opacity=1.0
    assert w._player_bar._cover.grab().toImage().pixelColor(30,30)==Qt.GlobalColor.blue


@pytest.mark.parametrize('mode',['DARK','LIGHT'])
def test_placeholder_ink_contrast(production_window,mode):
    from PyQt6.QtGui import QPalette, QColor
    from ui.appearance import ThemeMode
    w,_,_=production_window;page=w._recommendations_page;page.set_results('for_you',items(1))
    w._stacked_widget.setCurrentWidget(page);w.show();w._appearance.set_mode(getattr(ThemeMode,mode));drain()
    assert rows(page)[0]._cover_label.palette().color(QPalette.ColorRole.WindowText)==QColor(w._appearance.theme.text_primary)
