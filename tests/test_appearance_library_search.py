"""Offline production Library/Search appearance characterization and regression."""
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QObject, Qt, QPoint
from PyQt6.QtWidgets import QWidget, QScrollArea, QStyleOptionViewItem
from PyQt6.QtTest import QSignalSpy, QTest

from test_appearance_foundation import production_window
from test_library_scenarios import library_row
from test_release_scenarios import drain
from ui.spotify_search_widget import AlbumCard, ArtistCard, SearchResultItemWidget


def evidence():
    value=os.environ.get('LITEPLAYER_LIBRARY_SEARCH_EVIDENCE_DIR')
    if value:
        path=Path(value);path.mkdir(parents=True,exist_ok=True);return path


def snapshot(count):
    rows=[]
    for i in range(count):
        row=library_row(Path(f'/fixture/music/Track-{i:05}.mp3'))
        row.update(title=f'Композиция {i:05}',artist=f'Исполнитель {i%7}',album=f'Альбом {i%11}',
                   album_artist=f'Исполнитель {i%7}',track_no=i%12+1,disc_no=1,
                   search_key=f'композиция {i:05} исполнитель {i%7} альбом {i%11}',
                   availability='MISSING' if i==1 else 'AVAILABLE')
        rows.append(row)
    from core.local_library import group_tracks
    return dict(tracks=rows,folders=[{'path':'/fixture/music/Очень длинный путь к музыкальной библиотеке','warning':''}],**group_tracks(rows))


def results(count):
    categories=('Songs','Artists','Albums','Playlists','Local');out={key:[] for key in categories}
    for i in range(count):
        key=categories[i%5];kind={'Songs':'Song','Artists':'Artist','Albums':'Album','Playlists':'Playlist','Local':'Song'}[key]
        item=dict(title=f'{key} — Композиция {i}',name=f'Исполнитель {i}',artist='Исполнитель',subtitle='Исполнитель · 2026',
                  album='Альбом',type=kind,video_id=f'video-{i}',browse_id=f'browse-{i}',duration_ms=123000,cover_url='')
        if key=='Local':item.update(library_row(Path(f'/fixture/music/Search-{i}.mp3')),title=f'Local — Композиция {i}')
        out[key].append(item)
    return out


def test_library_search_characterization(production_window):
    w,_,_=production_window;library=w._library_page;search=w._spotify_search
    library.set_snapshot(snapshot(3))
    assert library.table.model() is library.model and library.model.columnCount()==5
    assert library.model.HEADERS==('Название','Исполнитель','Альбом','Длительность','Доступность')
    assert library.table.verticalHeader().defaultSectionSize()==48
    assert not library.table.isSortingEnabled()
    assert [library.tabs.tabText(i) for i in range(4)]==['Треки','Альбомы','Исполнители','Папки']
    assert library.model.data(library.model.index(1,4))=='Файл отсутствует'
    reset=QSignalSpy(library.model.modelReset);library.filter.setText('00002')
    assert len(reset)==1 and library.model.rowCount()==1
    assert list(library.actions)==['Воспроизвести','Следующим','В очередь','Избранное']
    assert list(search._tabs)==['All','Local','Albums','Songs','Artists','Playlists']
    search.set_search_results(results(100));assert all(len(items)==20 for items in search._search_results.values())
    assert len(search.findChildren(SearchResultItemWidget))==15
    search._on_tab_clicked('Songs');drain()
    assert len(search.findChildren(SearchResultItemWidget))==20
    assert search.findChildren(SearchResultItemWidget)[0].height()==64
    search._on_tab_clicked('Albums');drain()
    assert all(card.size().width()==180 and card.height()==260 for card in search.findChildren(AlbumCard))


@pytest.mark.parametrize('count',[100,1000,50000])
def test_library_benchmark(production_window,count,record_property):
    w,_,_=production_window;view=w._library_page
    start=perf_counter();data=snapshot(count);prepare=(perf_counter()-start)*1000
    start=perf_counter();view.set_snapshot(data);attach=(perf_counter()-start)*1000
    w.resize(1280,720);w._navigate_to_page(view);w.show();drain()
    assert view.model.rowCount()==count
    values={'attach':attach,'fixture_prepare':prepare,'objects':len(view.findChildren(QObject)),'widgets':len(view.findChildren(QWidget))}
    from ui.appearance import Pigment
    pigments=iter(list(Pigment)*6)
    for name,operation in (
        ('repaint',view.table.viewport().repaint),
        ('scroll',lambda:(view.table.verticalScrollBar().setValue((view.table.verticalScrollBar().value()+3)%view.table.verticalScrollBar().maximum()),view.table.viewport().grab())),
        ('refresh',lambda:view.apply_theme(w._appearance.theme) if hasattr(view,'apply_theme') else view.update()),
        ('pigment_refresh',lambda:w._appearance.set_pigment(next(pigments))),
    ):
        measured=[]
        for _ in range(30):
            start=perf_counter();operation();measured.append((perf_counter()-start)*1000)
        values[name]=median(measured);values[name+'_p95']=sorted(measured)[int(len(measured)*.95)]
    assert values['widgets']<100 and values['objects']<150
    record_property(f'library_{count}',values)
    if evidence():(evidence()/f'library-performance-{count}.json').write_text(json.dumps(values,indent=2))


@pytest.mark.parametrize('count',[10,50,100])
def test_search_benchmark(production_window,count,record_property):
    w,_,_=production_window;search=w._spotify_search;w.resize(1280,720);w.show();drain()
    start=perf_counter();search.set_search_results(results(count));drain();render=(perf_counter()-start)*1000
    scroll=search.findChild(QScrollArea);values={'render':render,'rendered_all_rows':len(search.findChildren(SearchResultItemWidget))}
    from ui.appearance import Pigment
    pigments=iter(list(Pigment)*6)
    for name,operation in (
        ('repaint',scroll.viewport().repaint),
        ('scroll',lambda:(scroll.verticalScrollBar().setValue(min(scroll.verticalScrollBar().maximum(),scroll.verticalScrollBar().value()+10)),scroll.viewport().grab())),
        ('refresh',lambda:search.apply_theme(w._appearance.theme) if hasattr(search,'apply_theme') else search.update()),
        ('pigment_refresh',lambda:w._appearance.set_pigment(next(pigments))),
    ):
        samples=[]
        for _ in range(30):
            start=perf_counter();operation();samples.append((perf_counter()-start)*1000)
        values[name]=median(samples)
    start=perf_counter();search._on_tab_clicked('Songs');drain();values['category_switch']=(perf_counter()-start)*1000
    values['objects']=len(search.findChildren(QObject));values['widgets']=len(search.findChildren(QWidget))
    record_property(f'search_{count}',values)
    if evidence():(evidence()/f'search-performance-{count}.json').write_text(json.dumps(values,indent=2))


def test_capture_library_search(production_window):
    if evidence() is None:return
    w,_,_=production_window;w.resize(1280,720);w.show();library=w._library_page;library.set_snapshot(snapshot(20))
    def save(name):
        for _ in range(4):drain()
        assert w.grab().save(str(evidence()/f'11b6-{name}.png'))
    w._navigate_to_page(library)
    for i,name in enumerate(('tracks','albums','artists','folders')):
        library.tabs.setCurrentIndex(i);save('library-'+name)
    library.tabs.setCurrentIndex(0);library.table.setCurrentIndex(library.model.index(0,0));library.table.setFocus()
    local=library.tracks[0];w._playing_queue_key=local['track_id'];w._queue_model.accepted=True;w._queue_model.playing=True
    library.table.viewport().update();save('library-selected-playing')
    library.set_snapshot(snapshot(50000));save('library-50k')
    w._navigate_to_page(w._dashboard_page);search=w._spotify_search;search.set_search_results(results(100))
    for category in ('All','Songs','Artists','Albums','Playlists','Local'):
        search._on_tab_clicked(category);save('search-'+category.lower())
    search.clear_results();search.set_search_status('Ничего не найдено.');save('search-empty')
    search.set_search_status('Не удалось выполнить поиск. Проверьте подключение и повторите запрос.');save('search-error')
    search.set_search_status('Поиск…');save('search-loading')
    search.set_search_status('');search.set_search_results(results(10));search._on_tab_clicked('All')
    w.resize(1100,680);save('minimum')
    if os.environ.get('QT_SCALE_FACTOR')=='2':save('200dpi')
    from ui.appearance import ThemeMode
    w._appearance.set_mode(ThemeMode.LIGHT);save('light-search-internal');w._navigate_to_page(library);save('light-library-internal')


def test_hundred_themes_preserve_all_state_and_no_requests(production_window,qapp):
    from contextlib import ExitStack
    from ui.appearance import AppearanceState, Pigment, ThemeMode
    from utils.cover_loader import CoverLoader
    w,settings,_=production_window;w.show();w._library_service._query_pool.waitForDone(1000);drain()
    library=w._library_page;search=w._spotify_search
    library.set_snapshot(snapshot(50000));library.filter.setText('композиция');library.table.setCurrentIndex(library.model.index(30000,0));library.table.scrollTo(library.table.currentIndex())
    with patch.object(w._library_service,'search'):
        w._dashboard_search.setText('Cyrillic — Кириллица')
    search.set_search_results(results(100));search._on_tab_clicked('Songs');search.set_search_status('Поиск…')
    scroll=search.findChild(QScrollArea);scroll.verticalScrollBar().setValue(100)
    w._dashboard_search.setFocus();drain()
    library_state=(library.model,library.model.rows,library.table.currentIndex(),library.table.selectionModel().selectedIndexes(),library.table.verticalScrollBar().value(),library.filter.text(),library.tabs.currentIndex(),library._busy,library._scan_error,library.status.text(),library.folder_list.count(),library.table.horizontalHeader().saveState())
    search_state=(search._current_tab,search._search_results,search._search_raw_results,search._top_artist,search._search_status.text(),search._search_status.isHidden(),scroll.verticalScrollBar().value(),w._dashboard_search.text(),dict(w._streamer._generations),dict(w._library_service._generations))
    identities=tuple(search.findChildren(SearchResultItemWidget));counts=len(w.findChildren(QObject));focus=qapp.focusWidget();saved={key:settings.value(key) for key in settings.allKeys()}
    spies=[QSignalSpy(library.model.modelReset),QSignalSpy(library.table.selectionModel().selectionChanged),QSignalSpy(w._dashboard_search.textChanged)]
    with ExitStack() as stack:
        guards=[stack.enter_context(patch.object(obj,name)) for obj,names in (
            (w._library_service,('rescan','search','refresh','configure')),
            (w._library_service.scanner,('scan','reader')),
            (w._library_store,('tracks','snapshot')),
            (w._streamer,('search','resolve')),
            (settings,('setValue',)),
            (w._engine,('play','stop','pause','set_volume')),
            (CoverLoader,('load_cover',)),
        ) for name in names]
        guards.append(stack.enter_context(patch('utils.sqlite_store.sqlite3.connect',side_effect=AssertionError('theme DB access'))))
        guards.append(stack.enter_context(patch('services.library_service.read_metadata',side_effect=AssertionError('theme metadata IO'))))
        for i in range(100):
            w._appearance.set_state(AppearanceState(list(ThemeMode)[i%2],list(Pigment)[i%5]))
            assert library_state==(library.model,library.model.rows,library.table.currentIndex(),library.table.selectionModel().selectedIndexes(),library.table.verticalScrollBar().value(),library.filter.text(),library.tabs.currentIndex(),library._busy,library._scan_error,library.status.text(),library.folder_list.count(),library.table.horizontalHeader().saveState())
            assert search_state==(search._current_tab,search._search_results,search._search_raw_results,search._top_artist,search._search_status.text(),search._search_status.isHidden(),scroll.verticalScrollBar().value(),w._dashboard_search.text(),dict(w._streamer._generations),dict(w._library_service._generations))
        assert all(guard.call_count==0 for guard in guards)
    assert tuple(search.findChildren(SearchResultItemWidget))==identities
    assert len(w.findChildren(QObject))==counts and qapp.focusWidget() is focus
    assert all(len(spy)==0 for spy in spies)
    assert saved=={key:settings.value(key) for key in settings.allKeys()}


def test_native_stale_search_results_and_theme_generation(production_window):
    from core.cache import YTMusicTrack
    from ui.appearance import Pigment
    w,_,_=production_window
    with patch.object(w._streamer._pool,'start'),patch.object(w._library_service,'search'):
        w._dashboard_search.setText('A');w._on_search_triggered();a=w._streamer._generations['search']
        w._dashboard_search.setText('B');w._on_search_triggered();b=w._streamer._generations['search']
        generation=dict(w._streamer._generations)
        w._appearance.set_pigment(Pigment.MOSS)
        assert generation==w._streamer._generations
        w._streamer._on_search_completed(b,[YTMusicTrack('B','B',['Artist'])])
        rows=w._spotify_search._search_raw_results
        w._streamer._on_search_completed(a,[YTMusicTrack('A','A',['Artist'])])
        assert w._spotify_search._search_raw_results is rows
        assert rows['Songs'][0]['video_id']=='B' and not w._search_loading


@pytest.mark.parametrize('message,kind',[('Поиск…','LOADING'),('Ничего не найдено.','EMPTY'),('Не удалось выполнить поиск.','ERROR'),('Источник недоступен','UNAVAILABLE')])
def test_state_blocks_preserve_text(production_window,message,kind):
    w,_,_=production_window;search=w._spotify_search
    search.set_search_status(message)
    assert search._search_status.text()==message and search._search_status.kind==kind
    assert search._search_status.accessibleDescription()==kind
    assert 'appearanceState' in search._search_status.styleSheet()
    search.set_search_status('');assert search._search_status.isHidden()


def test_search_error_empty_retry_preserved(production_window):
    from core.cache import YTMusicTrack
    w,_,_=production_window
    with patch.object(w._streamer._pool,'start'),patch.object(w._library_service,'search'):
        w._dashboard_search.setText('A');w._on_search_triggered();a=w._streamer._generations['search']
        w._streamer._on_failed(a,'search','A','offline')
        assert not w._search_loading and w._spotify_search._search_status.kind=='ERROR'
        w._dashboard_search.setText('B');w._on_search_triggered();b=w._streamer._generations['search']
        w._streamer._on_failed(a,'search','A','old error')
        assert w._search_loading and w._spotify_search._search_status.kind=='LOADING'
        w._streamer._on_search_completed(b,[])
        assert not w._search_loading and w._spotify_search._search_status.kind=='EMPTY'
        w._dashboard_search.setText('   ')
        assert not w._spotify_search._search_results


def test_library_actions_roles_and_keyboard(production_window):
    w,_,_=production_window;library=w._library_page;library.set_snapshot(snapshot(3))
    w._navigate_to_page(library);w.show();library.table.setFocus();drain()
    library.table.setCurrentIndex(library.model.index(0,0))
    QTest.keyClick(library.table,Qt.Key.Key_Down)
    assert library.table.currentIndex().row()==1
    for name,signal in (('Воспроизвести',library.play_requested),('Следующим',library.next_requested),('В очередь',library.queue_requested),('Избранное',library.favorite_requested)):
        spy=QSignalSpy(signal)
        # Preserve payload and test presentation without real playback actions.
        with patch.object(w,'_on_spotify_track_selected'),patch.object(w,'_play_queue_item'),patch.object(w,'_play_search_track_next'):
            library.actions[name].click()
        assert len(spy)==1 and spy[-1][0]['track_id']==library.model.rows[1]['track_id']
    assert library.table.accessibleName()=='Локальные треки'
    assert 'Файл отсутствует'==library.model.data(library.model.index(1,4))


def test_card_callbacks_and_sources_unchanged(production_window):
    w,_,_=production_window;search=w._spotify_search;search.set_search_results(results(10))
    search.album_selected.disconnect();search.artist_selected.disconnect()
    for category,card_type,signal in [('Albums',AlbumCard,search.album_selected),('Artists',ArtistCard,search.artist_selected),('Playlists',AlbumCard,search.album_selected)]:
        search._on_tab_clicked(category);drain();card=search.findChildren(card_type)[0]
        spy=QSignalSpy(signal)
        # Navigation is observed at the production widget signal boundary.
        with patch.object(w,'_on_spotify_album_selected'),patch.object(w,'_on_spotify_artist_selected'):
            QTest.keyClick(card,Qt.Key.Key_Return)
        assert len(spy)==1
    search._on_tab_clicked('Local');drain();row=search.findChildren(SearchResultItemWidget)[0]
    for button,signal in ((row._next_btn,row.next_requested),(row._queue_btn,row.queue_requested)):
        spy=QSignalSpy(signal);button.click();assert len(spy)==1 and spy[0][0]['source']=='local'
    menu=row.track_menu();assert [a.text() for a in menu.actions()]==['Воспроизвести','Следующим','В очередь'];menu.deleteLater()


def test_library_paint_sizehint_theme_no_io(production_window):
    from contextlib import ExitStack
    from PyQt6.QtGui import QPixmap,QPainter,QIcon
    from utils.cover_loader import CoverLoader
    w,_,_=production_window;library=w._library_page;library.set_snapshot(snapshot(2))
    row=library.model.rows[0];row['cover_url']='ready';art=QPixmap(36,36);art.fill(Qt.GlobalColor.blue);library.model._icons['ready']=QIcon(art)
    option=QStyleOptionViewItem();option.rect=library.table.rect();option.font=library.table.font();image=QPixmap(500,100);painter=QPainter(image)
    try:
        with ExitStack() as stack:
            guards=[stack.enter_context(patch(target,side_effect=AssertionError('presentation IO'))) for target in ('builtins.open','pathlib.Path.open','requests.sessions.Session.request','PyQt6.QtGui.QImage.fromData','PyQt6.QtGui.QImage.load','PyQt6.QtGui.QPixmap.load')]
            guards.append(stack.enter_context(patch.object(CoverLoader,'load_cover',side_effect=AssertionError('paint cover request'))))
            for _ in range(100):
                library.apply_theme(w._appearance.theme)
                for column in range(5):
                    index=library.model.index(0,column);library.table.itemDelegate().sizeHint(option,index);library.table.itemDelegate().paint(painter,option,index)
            assert all(guard.call_count==0 for guard in guards)
    finally:painter.end()


def test_search_paint_and_theme_no_io(production_window):
    from contextlib import ExitStack
    from utils.cover_loader import CoverLoader
    w,_,_=production_window;search=w._spotify_search;w.show();search.set_search_results(results(10));search._on_tab_clicked('Albums');drain()
    with ExitStack() as stack:
        guards=[stack.enter_context(patch(target,side_effect=AssertionError('search presentation IO'))) for target in ('builtins.open','pathlib.Path.open','requests.sessions.Session.request','PyQt6.QtGui.QImage.fromData','PyQt6.QtGui.QImage.load','PyQt6.QtGui.QPixmap.load')]
        guards.append(stack.enter_context(patch.object(CoverLoader,'load_cover',side_effect=AssertionError('theme cover request'))))
        for _ in range(20):search.apply_theme(w._appearance.theme);search.grab()
        assert all(guard.call_count==0 for guard in guards)


@pytest.mark.parametrize('category',['Songs','Artists','Albums','Playlists'])
def test_long_unicode_cards_fit(production_window,category):
    w,_,_=production_window;search=w._spotify_search;data=results(10)
    for row in data[category]:row.update(title='Очень длинное название — 漢字 🎵 '*100,name='Исполнитель 漢字 '*100,subtitle='Artist / Альбом '*100)
    search.set_search_results(data);search._on_tab_clicked(category);w.resize(1100,680);w.show();drain()
    for card in search.findChildren(AlbumCard)+search.findChildren(ArtistCard):
        for name in ('_title_label','_subtitle_label','_name_label'):
            label=getattr(card,name,None)
            if label is not None:
                assert label.toolTip() and card.rect().contains(label.geometry())
                assert label.isVisibleTo(card)
        if isinstance(card, ArtistCard):
            assert card._avatar_label.isVisibleTo(card)
    assert search.width()<=w.width()-384


@pytest.mark.parametrize('width,height',[(1100,680),(1280,720),(1440,900),(1920,1080)])
def test_library_search_geometry(production_window,width,height):
    w,_,_=production_window;w.resize(width,height);w.show();library=w._library_page;library.set_snapshot(snapshot(50))
    for page in (library,w._dashboard_page):
        w._navigate_to_page(page);drain()
        assert w._queue_panel.width()==300 and w._player_bar.height()==92 and w._sidebar.width()==84
        assert w._stacked_widget.width()==width-384
        assert page.rect().width()==width-384
    assert library.table.verticalHeader().defaultSectionSize()==48


@pytest.mark.parametrize('scale',['1','1.25','1.5','2'])
def test_library_search_actual_dpi(tmp_path,scale):
    import subprocess,sys,shutil
    env=os.environ.copy();env['QT_SCALE_FACTOR']=scale;env['LITEPLAYER_LIBRARY_SEARCH_EVIDENCE_DIR']=str(tmp_path)
    result=subprocess.run([sys.executable,'-m','pytest','-q','tests/test_appearance_library_search.py::test_capture_library_search','tests/test_appearance_library_search.py::test_dpi_geometry'],env=env,capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stdout+result.stderr
    if evidence():shutil.copytree(tmp_path,evidence()/f'dpi-{scale}',dirs_exist_ok=True)


def test_dpi_geometry(production_window):
    w,_,_=production_window;w.resize(1100,680);w.show();library=w._library_page;library.set_snapshot(snapshot(1000));w._navigate_to_page(library);drain()
    ratio=w.devicePixelRatioF();assert ratio==float(os.environ.get('QT_SCALE_FACTOR','1'))
    assert library.table.rowHeight(0)==48
    assert library.table.horizontalHeader().sectionResizeMode(0)==__import__('PyQt6.QtWidgets',fromlist=['QHeaderView']).QHeaderView.ResizeMode.Stretch
    from PyQt6.QtGui import QPixmap,QIcon
    from math import ceil
    from utils.cover_loader import CoverLoader
    blue=QPixmap(ceil(148*ratio),ceil(148*ratio));blue.setDevicePixelRatio(ratio);blue.fill(Qt.GlobalColor.blue)
    library.model.rows[0]['cover_url']='prepared';library.model._icons['prepared']=QIcon(blue)
    library.table.viewport().update();drain()
    image=library.table.viewport().grab().toImage()
    assert image.pixelColor(int(26*ratio),int(24*ratio))==Qt.GlobalColor.blue
    search=w._spotify_search;search.set_search_results(results(10));search._on_tab_clicked('Albums');w._navigate_to_page(w._dashboard_page);drain()
    card=search.findChildren(AlbumCard)[0]
    # Network-decoded CoverLoader images have DPR 1, even on a scaled screen.
    # The table's prepared icon above deliberately exercises a DPR-aware icon.
    network_art=QPixmap(blue);network_art.setDevicePixelRatio(1)
    with patch.object(CoverLoader,'load_cover',side_effect=lambda url,callback:callback(network_art)):
        card._load_cover('prepared')
    art=card._cover_label.grab();center=art.toImage().rect().center()
    assert art.toImage().pixelColor(center)==Qt.GlobalColor.blue
    if evidence():
        assert art.save(str(evidence()/'dpi-artwork.png'))
        (evidence()/'dpi-geometry.json').write_text(json.dumps({'dpr':ratio,'library_row_height':48,'queue_width':300,'columns':5,'artwork_raster':[art.width(),art.height()]}))


@pytest.mark.parametrize('kind',['album','artist','song'])
def test_deleted_cover_consumer_dispatch_preserved(production_window,kind):
    from PyQt6.sip import delete
    from PyQt6.QtGui import QPixmap
    from utils.cover_loader import CoverLoader
    w,_,_=production_window;callbacks=[];url='https://fixture.invalid/'+kind
    with patch.object(CoverLoader,'load_cover',side_effect=lambda source,cb:callbacks.append(cb)):
        if kind=='album':card=AlbumCard('Album',url,parent=w._spotify_search)
        elif kind=='artist':card=ArtistCard('Artist',url,parent=w._spotify_search)
        else:card=SearchResultItemWidget(dict(title='Song',type='Song',cover_url=url),parent=w._spotify_search)
    delete(card)
    loader=CoverLoader.instance();received=[];loader._pending[url]=callbacks+[received.append]
    art=QPixmap(16,16);art.fill(Qt.GlobalColor.blue)
    loader._resolve(url,art)
    assert len(received)==1 and url not in loader._pending and len(loader._cache)<=64


def test_destroyed_library_disconnects_new_presentation_slots(production_window):
    from PyQt6.sip import delete
    from ui.appearance import Pigment
    w,_,_=production_window;view=w._library_page
    delete(view)
    # New theme/playback observers must not dispatch into a dead table.
    w._appearance.set_pigment(Pigment.MOSS)
    w._queue_model.modelReset.emit()


def test_library_visible_covers_bounded_and_bottom(production_window):
    from utils.cover_loader import CoverLoader
    from PyQt6.QtGui import QPixmap
    w,_,_=production_window;view=w._library_page;w._navigate_to_page(view);w.show();view.set_snapshot(snapshot(50000));drain()
    for i,row in enumerate(view.tracks):row['cover_url']=f'https://fixture.invalid/{i}'
    callbacks=[]
    with patch.object(CoverLoader,'load_cover',side_effect=lambda url,cb:callbacks.append((url,cb))):
        view._visible_covers.prepare()
        assert len(callbacks)<=view.table.viewport().height()//48+2
        count=len(callbacks);view.table.viewport().grab();assert len(callbacks)==count
        view.table.verticalScrollBar().setValue(view.table.verticalScrollBar().maximum());drain()
        assert any(int(url.rsplit('/',1)[1])>49950 for url,_ in callbacks)
    art=QPixmap(36,36);art.fill(Qt.GlobalColor.red)
    for _,callback in callbacks:callback(art)
    assert len(view.model._icons)<=32


def test_library_scanner_and_snapshot_error_preserved(production_window):
    w,_,_=production_window;view=w._library_page
    view._scan_status('Сканирование…');view.set_snapshot(snapshot(0))
    assert view._busy and view.status.kind=='LOADING'
    view._scan_status('Не удалось обновить библиотеку');view.set_snapshot(snapshot(0))
    assert view._scan_error and view.status.kind=='ERROR'
    view.set_snapshot({'error':'Offline error'})
    assert view.status.kind=='ERROR' and view.status.text()=='Offline error'


def test_repeated_categories_have_bounded_objects(production_window):
    from ui.appearance import Pigment
    from ui.appearance import icons,sketch,texture
    w,_,_=production_window;search=w._spotify_search;search.set_search_results(results(100))
    counts=[]
    for _ in range(3):
        for category in ('Songs','Artists','Albums','Playlists','Local','All'):
            search._on_tab_clicked(category);drain()
            w._appearance.set_pigment(Pigment.MOSS);drain()
        counts.append(len(search.findChildren(QObject)))
    assert counts[0]==counts[1]==counts[2]
    assert icons._cache_info()['entries']<=128 and sketch._cache_info()['currsize']<=256 and texture._cache_info()['entries']<=32


def test_library_visible_focus_scroll_preserved(production_window,qapp):
    from ui.appearance import AppearanceState,ThemeMode,Pigment
    w,_,_=production_window;view=w._library_page;view.set_snapshot(snapshot(50000));w._navigate_to_page(view);w.show();drain()
    view.table.setCurrentIndex(view.model.index(30000,0));view.table.scrollTo(view.table.currentIndex());view.table.setFocus();drain()
    state=(view.table.currentIndex(),view.table.verticalScrollBar().value(),view.table.selectionModel().selectedIndexes())
    reset=QSignalSpy(view.model.modelReset)
    for i in range(20):
        w._appearance.set_state(AppearanceState(list(ThemeMode)[i%2],list(Pigment)[i%5]))
        assert state==(view.table.currentIndex(),view.table.verticalScrollBar().value(),view.table.selectionModel().selectedIndexes())
        assert qapp.focusWidget() is view.table
    assert len(reset)==0 and view.model.rowCount()==50000


@pytest.mark.parametrize('state',['default','hover','selected','playing','focus','unavailable'])
def test_library_deterministic_cells_and_untinted_art(production_window,state):
    import hashlib
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QIcon,QPixmap,QPainter
    from PyQt6.QtWidgets import QStyle
    w,_,_=production_window;view=w._library_page;view.set_snapshot(snapshot(2));row=view.model.rows[0]
    row['cover_url']='ready';art=QPixmap(36,36);art.fill(Qt.GlobalColor.blue);view.model._icons['ready']=QIcon(art)
    if state=='playing':w._playing_queue_key=row['track_id'];w._queue_model.accepted=True;w._queue_model.playing=True
    if state=='unavailable':row['availability']='MISSING'
    option=QStyleOptionViewItem();option.rect=QRect(0,0,200,48);option.font=view.table.font();option.state=QStyle.StateFlag.State_Enabled
    for name,flag in [('hover',QStyle.StateFlag.State_MouseOver),('selected',QStyle.StateFlag.State_Selected),('focus',QStyle.StateFlag.State_HasFocus)]:
        if state==name:option.state|=flag
    hashes=set()
    for _ in range(100):
        canvas=QPixmap(200,48);painter=QPainter(canvas);view.table.itemDelegate().paint(painter,option,view.model.index(0,0));painter.end()
        image=canvas.toImage();bits=image.bits();bits.setsize(image.sizeInBytes());hashes.add(hashlib.sha256(bytes(bits)).hexdigest())
        assert image.pixelColor(35,24)==Qt.GlobalColor.blue
    assert len(hashes)==1


def test_focus_is_ink_independent_of_pigment(production_window):
    from ui.appearance import AppearanceState,Pigment,resolve_theme
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QPixmap,QPainter
    from PyQt6.QtWidgets import QStyle
    w,_,_=production_window;view=w._library_page;view.set_snapshot(snapshot(1))
    option=QStyleOptionViewItem();option.rect=QRect(0,0,200,48);option.state=QStyle.StateFlag.State_HasFocus;option.font=view.table.font()
    images=[]
    for pigment in (Pigment.NEUTRAL,Pigment.MOSS):
        view.apply_theme(resolve_theme(AppearanceState(pigment=pigment)))
        canvas=QPixmap(200,48);painter=QPainter(canvas);view.table.itemDelegate().paint(painter,option,view.model.index(0,0));painter.end();images.append(canvas.toImage())
    assert images[0]==images[1]
