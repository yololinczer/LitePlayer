"""Offline production contextual-page presentation regression and evidence."""
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt, QObject
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QWidget, QScrollArea, QPushButton
from PyQt6.QtTest import QSignalSpy, QTest
from test_appearance_foundation import production_window
from test_release_scenarios import drain
from ui.artist_view import ArtistViewWidget
from ui.album_view import AlbumViewWidget, AlbumInfo
from ui.lyrics_widget import LyricsWidget
from ui.spotify_search_widget import AlbumCard


def complete_album(view):
    end = perf_counter() + 10
    while not view.render_complete and perf_counter() < end:
        QTest.qWait(5)
    assert view.render_complete
    drain()


def tracks(count):
    return [dict(title=f'Композиция {i} — 漢字 🎵',artist='Исполнитель',video_id=f'context-{i}',duration_ms=123000,duration_seconds=123) for i in range(count)]


def artist_data():
    return dict(name='Исполнитель — Artist',browse_id='artist-id',top_tracks=tracks(12),albums=[dict(title=f'Релиз {i}',artist='Исполнитель',browse_id=f'album-{i}',year='2026',type='Album') for i in range(24)])


def album_data(count=10):
    return dict(title='Альбом — Album',artist='Исполнитель',cover_url='',year='2026',track_count=count,tracks=tracks(count))


def synced(count=50):
    return dict(type='synced',lines=[(i*2000,f'Строка {i} — Lyrics / 漢字 🎵') for i in range(count)],offset_ms=250)


@pytest.fixture
def pages(production_window):
    w,settings,legacy=production_window
    w._on_artist_fetch_completed(artist_data());w._on_album_fetch_completed(album_data());complete_album(w._album_view)
    return w,w._artist_view,w._album_view,w._lyrics_widget,settings


def test_characterization(pages):
    w,artist,album,lyrics,_=pages
    assert len(artist._top_tracks)==10 and len(artist._albums)==20
    assert artist.track_table.columnCount()==2 and artist.track_table.rowHeight(0)==40
    assert len(artist.findChildren(AlbumCard))==20
    assert len(album._track_items)==10 and all(row.height()==56 for row in album._track_items)
    assert [a.text() for a in album._track_items[0].track_menu().actions()]==['Воспроизвести','Следующим','В очередь']
    lyrics.set_lyrics(synced());lyrics.update_current_line(9750)
    assert lyrics._current_line_index==5
    spy=QSignalSpy(lyrics.line_clicked);QTest.mouseClick(lyrics._line_labels[5],Qt.MouseButton.LeftButton)
    assert spy[0][0]==9750
    lyrics.set_lyrics(dict(type='plain',text='Plain\n[00:05] remains plain'))
    assert len(lyrics._line_labels)==1 and not lyrics._lyric_times
    assert not lyrics._line_labels[0].textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    w._on_album_back();assert w._stacked_widget.currentWidget() is w._artist_view_page
    w._on_artist_back();assert w._stacked_widget.currentWidget() is w._dashboard_page


def evidence():
    value=os.environ.get('LITEPLAYER_CONTEXT_EVIDENCE_DIR')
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


def test_artist_performance(pages):
    w,artist,_,_,_=pages;w.resize(1280,720);w._navigate_to_page(w._artist_view_page);w.show();drain()
    bar=artist.content_scroll.verticalScrollBar()
    values={'repaint':measured(artist.content_scroll.viewport().repaint),
            'scroll':measured(lambda:(bar.setValue((bar.value()+10)%max(1,bar.maximum())),artist.content_scroll.viewport().grab())),
            'theme':measured(switcher(w)),
            'objects':len(artist.findChildren(QObject)),'widgets':len(artist.findChildren(QWidget))}
    # Rebuilding releases is the existing data-render path, not theme refresh.
    start=perf_counter();artist._populate_albums();drain()
    if hasattr(artist,'apply_theme'):artist.apply_theme(w._appearance.theme)
    values['releases_render']=(perf_counter()-start)*1000
    assert len(artist.findChildren(AlbumCard))==20
    record('artist-performance',values)


@pytest.mark.parametrize('count',[10,50,100])
def test_album_performance(production_window,count):
    w,_,_=production_window;start=perf_counter();w._on_album_fetch_completed(album_data(count));complete_album(w._album_view);render=(perf_counter()-start)*1000
    album=w._album_view;w.resize(1280,720);w.show();drain();scroll=album.findChild(QScrollArea);bar=scroll.verticalScrollBar()
    values={'render':render,'repaint':measured(scroll.viewport().repaint),
            'scroll':measured(lambda:(bar.setValue(min(bar.maximum(),bar.value()+20)),scroll.viewport().grab())),
            'theme':measured(switcher(w)),'objects':len(album.findChildren(QObject)),'widgets':len(album.findChildren(QWidget))}
    assert len(album._track_items)==count
    record(f'album-performance-{count}',values)


@pytest.mark.parametrize('count',[50,200,1000])
def test_lyrics_performance(production_window,count):
    w,_,_=production_window;lyrics=w._lyrics_widget;w._navigate_to_page(w._lyrics_page);w.resize(1280,720);w.show()
    start=perf_counter();lyrics.set_lyrics(synced(count));drain();render=(perf_counter()-start)*1000
    indices=iter(range(1,21));bar=lyrics._scroll_area.verticalScrollBar()
    values={'render':render,'active_update':measured(lambda:lyrics.update_current_line(next(indices)*2000)),
            'scroll':measured(lambda:(bar.setValue(min(bar.maximum(),bar.value()+20)),lyrics._scroll_area.viewport().grab())),
            'theme':measured(switcher(w)),'objects':len(lyrics.findChildren(QObject)),'widgets':len(lyrics.findChildren(QWidget))}
    assert len(lyrics._line_labels)==count
    record(f'lyrics-performance-{count}',values)


def test_capture_context_pages(pages):
    if evidence() is None:return
    from ui.appearance import ThemeMode
    w,artist,album,lyrics,_=pages;w.resize(1280,720);w.show()
    art=QPixmap(200,200);art.fill(Qt.GlobalColor.blue)
    artist._on_avatar_loaded(art)
    from ui.widgets import apply_cover
    apply_cover(album._cover_label,art,200,8)
    def save(name):
        for _ in range(4):drain()
        assert w.grab().save(str(evidence()/f'11b7-{name}.png'))
    w._navigate_to_page(w._artist_view_page);save('artist-default');save('artist-tracks')
    artist.content_scroll.verticalScrollBar().setValue(artist.content_scroll.verticalScrollBar().maximum());save('artist-releases')
    artist.content_scroll.verticalScrollBar().setValue(0)
    # Existing full-text labels and production elided labels both support setText.
    title=next(label for label in artist.findChildren(__import__('PyQt6.QtWidgets',fromlist=['QLabel']).QLabel) if label.toolTip()==artist._artist_data['name']) if hasattr(artist,'apply_theme') else artist.findChildren(__import__('PyQt6.QtWidgets',fromlist=['QLabel']).QLabel)[2]
    title.setText('Очень длинное имя исполнителя / 漢字 🎵 '*20);save('artist-long-metadata')
    w._navigate_to_page(w._album_view_page);save('album-default')
    w._playing_queue_key='youtube:context-0';w._queue_model.accepted=True;w._queue_model.playing=True
    if hasattr(album,'_refresh_playing'):album._refresh_playing()
    save('album-playing');album._track_items[0]._play_btn.setFocus();save('album-selected')
    album._title_label.setText('Очень длинное название альбома / 漢字 🎵 '*20);save('album-long-title')
    w._navigate_to_page(w._lyrics_page);lyrics.set_lyrics(synced());save('lyrics-synced');lyrics.update_current_line(20000);save('lyrics-active-line')
    lyrics.set_lyrics(dict(type='plain',text='Несинхронизированный текст\nPlain lyrics — 漢字 🎵\n'*10));save('lyrics-plain')
    lyrics.show_no_lyrics();save('lyrics-empty');lyrics.set_lyrics(dict(type='error',message='fixture error'));save('lyrics-error');lyrics.show_loading();save('lyrics-loading')
    lyrics.set_lyrics(synced());lyrics.update_current_line(20000);w.resize(1100,680);save('minimum')
    if os.environ.get('QT_SCALE_FACTOR')=='2':save('200dpi')
    w._appearance.set_mode(ThemeMode.LIGHT)
    for page,name in ((w._artist_view_page,'artist'),(w._album_view_page,'album'),(w._lyrics_page,'lyrics')):
        w._navigate_to_page(page);save(f'light-{name}-internal')


@pytest.mark.parametrize('mode',['synced','plain','empty','error','loading'])
def test_theme_hundred_preserves_state_and_side_effects(pages,qapp,mode):
    from contextlib import ExitStack
    from ui.appearance import AppearanceState,ThemeMode,Pigment
    from utils.cover_loader import CoverLoader
    w,artist,album,lyrics,settings=pages;w.show();w._navigate_to_page(w._lyrics_page)
    if mode=='synced':lyrics.set_lyrics(synced(200));lyrics.update_current_line(20000)
    elif mode=='plain':lyrics.set_lyrics(dict(type='plain',text='Plain\n'*200))
    elif mode=='empty':lyrics.show_no_lyrics()
    elif mode=='error':lyrics.set_lyrics(dict(type='error',message='Offline'))
    else:lyrics.show_loading()
    drain();bar=lyrics._scroll_area.verticalScrollBar();bar.setValue(bar.maximum()//2)
    artist.track_table.selectRow(3);artist.track_table.setFocus();drain()
    def state():
        return (id(artist._artist_data),tuple(map(id,artist._top_tracks)),tuple(map(id,artist._albums)),
                artist.track_table.currentRow(),artist.content_scroll.verticalScrollBar().value(),
                id(album._album_info),tuple(map(id,album._album_info.tracks)),album._cover_label.pixmap().cacheKey(),
                tuple(map(id,lyrics._line_labels)),lyrics._current_lyrics_data.copy(),lyrics._current_line_index,lyrics._lyric_times,
                bar.value(),w._lyrics_manager._generation,w._lyrics_manager._cache.copy(),w._playlist.session_snapshot(),
                w._playing_queue_key,lyrics._placeholder.text(),lyrics._placeholder.isHidden(),qapp.focusWidget(),
                tuple((key,settings.value(key)) for key in settings.allKeys()),
                tuple(len(page.findChildren(QObject)) for page in (artist,album,lyrics)))
    before=state();seeks=QSignalSpy(lyrics.line_clicked)
    with ExitStack() as stack:
        guards=[stack.enter_context(patch.object(obj,method)) for obj,methods in (
            (w._engine,('play','pause','stop','seek_ms','set_volume')),
            (w._playlist,('add_track','set_tracks','play_at_index')),
            (w._streamer,('search',)),(w._lyrics_manager,('fetch_lyrics',)),
            (w._library_service,('search','rescan')),
            (settings,('setValue',)),(CoverLoader,('load_cover',)),
        ) for method in methods]
        guards += [stack.enter_context(patch(target)) for target in ('ui.main_window.fetch_album_tracks','ui.main_window.fetch_artist_details')]
        for i in range(100):w._appearance.set_state(AppearanceState(list(ThemeMode)[i%2],list(Pigment)[i%5]))
        assert all(guard.call_count==0 for guard in guards)
    drain();assert state()==before and len(seeks)==0


def test_lyrics_generation_stale_and_cache_unchanged(pages):
    w,_,_,lyrics,_=pages;m=w._lyrics_manager
    m._generation=10;m._track_id='youtube:A';m._request_key=('A',)
    m._accept_result(10,'youtube:A',dict(type='plain',text='A'))
    m._generation=11;m._track_id='youtube:B';m._request_key=('B',)
    m._accept_result(11,'youtube:B',dict(type='plain',text='B'))
    cache=m._cache.copy();w._appearance.set_pigment(__import__('ui.appearance',fromlist=['Pigment']).Pigment.MOSS)
    m._accept_result(10,'youtube:A',dict(type='plain',text='Late A'))
    assert lyrics._current_lyrics_data['text']=='B' and m._cache==cache


def test_lyrics_seek_pause_and_plain(pages):
    w,_,_,lyrics,_=pages;data=synced(50);lyrics.set_lyrics(data)
    for pos,index in ((19750,10),(3750,2),(0,0),(99750,49)):
        lyrics.update_current_line(pos);assert lyrics._current_line_index==index
    for _ in range(10):lyrics.update_current_line(99750)
    assert lyrics._current_line_index==49
    spy=QSignalSpy(lyrics.line_clicked);QTest.mouseClick(lyrics._line_labels[2],Qt.MouseButton.LeftButton);assert spy[0][0]==3750
    lyrics.set_lyrics(dict(type='plain',text='Plain text'));lyrics.update_current_line(99999)
    assert lyrics._current_line_index==-1 and len(lyrics._line_labels)==1


def test_artist_album_actions_and_navigation(pages):
    w,artist,album,_,_=pages
    # Observe public production signals without starting playback/network.
    for signal in (artist.play_song,artist.next_song,artist.add_song,artist.open_album,album.play_all_requested,album.play_next_requested,album.add_all_requested,album.track_selected,album.add_track_requested,album.track_next_requested):signal.disconnect()
    for button,signal in ((artist.play_radio_btn,artist.play_song),(artist.add_track_btn,artist.add_song),(artist.next_track_btn,artist.next_song),(album._play_btn,album.play_all_requested),(album._add_btn,album.add_all_requested),(album._next_btn,album.play_next_requested)):
        spy=QSignalSpy(signal);button.click();assert len(spy)==1
    row=album._track_items[2]
    for button,signal in ((row._play_btn,album.track_selected),(row._add_btn,album.add_track_requested)):
        spy=QSignalSpy(signal);button.click();assert spy[0][0]['video_id']=='context-2'
    menu=row.track_menu();spy=QSignalSpy(album.track_next_requested);menu.actions()[1].trigger();assert spy[0][0]['video_id']=='context-2';menu.deleteLater()
    card=artist.findChildren(AlbumCard)[3];spy=QSignalSpy(artist.open_album);QTest.keyClick(card,Qt.Key.Key_Return)
    assert spy[0][0]=='album-3' and spy[0][1]['browse_id']=='album-3'
    w._on_album_back();assert w._stacked_widget.currentWidget() is w._artist_view_page
    w._on_artist_back();assert w._stacked_widget.currentWidget() is w._dashboard_page
    w._navigate_to_page(w._album_view_page);album._back_btn.click();assert w._stacked_widget.currentWidget() is w._dashboard_page


@pytest.mark.parametrize('kind',['artist','album'])
def test_artist_album_stale_navigation(pages,kind):
    w,artist,album,_,_=pages;attr=f'_{kind}_generation';accept=getattr(w,f'_accept_{kind}_result')
    setattr(w,attr,21);accept(20,artist_data() if kind=='artist' else album_data())
    assert w._artist_view is artist and w._album_view is album


@pytest.mark.parametrize('width,height',[(1100,680),(1280,720),(1440,900),(1920,1080)])
def test_context_geometry(pages,width,height):
    w,artist,album,lyrics,_=pages;w.resize(width,height);w.show()
    for page in (w._artist_view_page,w._album_view_page,w._lyrics_page):
        w._navigate_to_page(page);drain()
        assert w._queue_panel.width()==300 and w._player_bar.height()==92 and w._sidebar.width()==84
        assert page.width()==width-384
    assert artist.track_table.rowHeight(0)==40 and album._track_items[0].height()==56


@pytest.mark.parametrize('scale',['1','1.25','1.5','2'])
def test_context_dpi(tmp_path,scale):
    import subprocess,sys,shutil
    env=os.environ.copy();env['QT_SCALE_FACTOR']=scale;env['LITEPLAYER_CONTEXT_EVIDENCE_DIR']=str(tmp_path)
    r=subprocess.run([sys.executable,'-m','pytest','-q','tests/test_appearance_artist_album_lyrics.py::test_capture_context_pages','tests/test_appearance_artist_album_lyrics.py::test_prepared_artwork'],env=env,capture_output=True,text=True,timeout=60)
    assert r.returncode==0,r.stdout+r.stderr
    if evidence():shutil.copytree(tmp_path,evidence()/f'dpi-{scale}',dirs_exist_ok=True)


def test_prepared_artwork(pages):
    from ui.widgets import apply_cover
    w,artist,album,lyrics,_=pages;w.show();art=QPixmap(200,200);art.fill(Qt.GlobalColor.blue)
    artist._on_avatar_loaded(art);apply_cover(album._cover_label,art,200,8)
    for mode in __import__('ui.appearance',fromlist=['ThemeMode']).ThemeMode:
        w._appearance.set_mode(mode)
        for page,label in ((w._artist_view_page,artist.avatar_label),(w._album_view_page,album._cover_label)):
            w._navigate_to_page(page);drain();image=label.grab().toImage();assert image.pixelColor(image.rect().center())==Qt.GlobalColor.blue
    ratio=w.devicePixelRatioF();assert ratio==float(os.environ.get('QT_SCALE_FACTOR','1'))
    record('dpi-geometry',dict(dpr=ratio,artist_cover=[180,180],album_cover=[200,200],artist_row=40,album_row=56,queue_width=300))


def test_render_and_theme_no_io(pages):
    from contextlib import ExitStack
    from utils.cover_loader import CoverLoader
    w,artist,album,lyrics,_=pages;lyrics.set_lyrics(synced());w.show();drain()
    with ExitStack() as stack:
        guards=[stack.enter_context(patch(target,side_effect=AssertionError('presentation IO'))) for target in ('builtins.open','pathlib.Path.open','requests.sessions.Session.request','PyQt6.QtGui.QPixmap.load','PyQt6.QtGui.QImage.fromData','PyQt6.QtGui.QImage.load')]
        guards.append(stack.enter_context(patch.object(CoverLoader,'load_cover',side_effect=AssertionError('cover request'))))
        for view in (artist,album,lyrics):
            view.apply_theme(w._appearance.theme);view.grab()
        assert all(guard.call_count==0 for guard in guards)


@pytest.mark.parametrize('kind',['artist','album','release'])
def test_late_cover_callback_deleted_consumer(pages,kind):
    from PyQt6.sip import delete
    from utils.cover_loader import CoverLoader
    _,artist,album,_,_=pages;callbacks=[]
    target=artist if kind=='artist' else album if kind=='album' else artist.findChildren(AlbumCard)[0]
    with patch.object(CoverLoader,'load_cover',side_effect=lambda url,cb:callbacks.append(cb)):
        if kind=='artist':artist._load_avatar()
        else:target._load_cover('https://fixture.invalid/cover')
    delete(target);art=QPixmap(200,200);art.fill(Qt.GlobalColor.blue)
    loader=CoverLoader.instance();good=[];url='https://fixture.invalid/late';loader._pending[url]=callbacks+[good.append]
    loader._resolve(url,art);assert len(good)==1 and url not in loader._pending


def test_deleted_page_theme_slots(pages):
    from PyQt6.sip import delete
    from ui.appearance import Pigment
    w,artist,album,lyrics,_=pages
    for view in (artist,album,lyrics):delete(view)
    w._appearance.set_pigment(Pigment.MOSS);w._queue_model.modelReset.emit()


@pytest.mark.parametrize('kind',['synced','plain'])
def test_long_lyrics_render(pages,kind):
    w,_,_,lyrics,_=pages;text='Очень длинная строка — 漢字 🎵 punctuation! '*100
    lyrics.set_lyrics(dict(type='synced',lines=[(0,text),(1000,'')]) if kind=='synced' else dict(type='plain',text=text))
    w.show();w._navigate_to_page(w._lyrics_page);lyrics.update_current_line(0);drain();assert not lyrics.grab().isNull()


def test_long_artist_album_metadata(pages):
    w,artist,album,_,_=pages;text='Длинное название — 漢字 🎵 '*100
    artist_data_copy=artist_data();artist_data_copy['name']=text;w._on_artist_fetch_completed(artist_data_copy)
    data=album_data();data.update(title=text,artist=text);data['tracks'][0]['title']=text;w._on_album_fetch_completed(data)
    w.resize(1100,680);w.show()
    for page in (w._artist_view_page,w._album_view_page):w._navigate_to_page(page);drain();assert page.width()==716
    assert w._album_view._title_label.toolTip()==text and w._album_view._track_items[0]._title_label.toolTip()==text
    assert w._album_view._title_label.width()<716


def test_caches_bounded(pages):
    from ui.appearance import icons,sketch,texture,Pigment
    w,artist,album,lyrics,_=pages;lyrics.set_lyrics(synced(1000));count=[len(v.findChildren(QObject)) for v in (artist,album,lyrics)]
    for _ in range(3):
        for pigment in Pigment:w._appearance.set_pigment(pigment)
    assert count==[len(v.findChildren(QObject)) for v in (artist,album,lyrics)]
    assert icons._cache_info()['entries']<=128 and sketch._cache_info()['currsize']<=256 and texture._cache_info()['entries']<=32


def test_current_track_marker_uses_source_identity(pages):
    from ui.appearance.context import is_playing
    w,artist,album,_,_=pages
    # Equal display metadata must not mark a different source as playing.
    album._track_items[1]._track_data['title']=album._track_items[0]._track_data['title']
    w._queue_model.accepted=True;w._queue_model.playing=True;w._playing_queue_key='youtube:context-0'
    album._refresh_playing()
    assert album._track_items[0]._title_label.property('contextPlaying')
    assert not album._track_items[1]._title_label.property('contextPlaying')
    assert is_playing(w,artist._presentation_keys[0]) and not is_playing(w,artist._presentation_keys[1])
    w._queue_model.playing=False;album._refresh_playing()
    assert not album._track_items[0]._title_label.property('contextPlaying')


def test_active_lyrics_hierarchy_and_original_interactions(pages):
    _,_,_,lyrics,_=pages;lyrics.set_lyrics(synced(20));lyrics.update_current_line(10000)
    line=lyrics._line_labels[5]
    assert line._is_active and line.font().bold() and line.font().pointSize()==14
    assert lyrics._line_labels[4].property('nearLyricsLine') and lyrics._line_labels[6].property('nearLyricsLine')
    assert not lyrics._line_labels[2].property('nearLyricsLine')
    assert line.focusPolicy()==Qt.FocusPolicy.NoFocus  # no new seek gesture introduced
    lyrics.update_current_line(2000)
    assert not lyrics._line_labels[4].property('nearLyricsLine')
    lyrics.set_lyrics(dict(type='plain',text='Plain text'))
    assert not lyrics._line_labels[0].textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse


def test_album_reuse_and_empty_pages(production_window):
    w,_,_=production_window;w._on_album_fetch_completed(album_data(10));album=w._album_view
    album.set_album(AlbumInfo(**album_data(2)));drain()
    assert len(album._track_items)==2 and len(album._presentation_keys)==2
    assert album._track_items[1]._presentation_key=='youtube:context-1'
    w._on_artist_fetch_completed(dict(name='Empty Artist',top_tracks=[],albums=[]))
    assert w._artist_view.track_table.rowCount()==0 and not w._artist_view.play_radio_btn.isEnabled()
    w._on_album_fetch_completed(album_data(0));assert not w._album_view._track_items


def test_cleared_album_presentation_observers_safe(pages):
    from ui.appearance import Pigment
    w,_,album,_,_=pages;album.clear();drain()
    w._appearance.set_pigment(Pigment.MOSS);w._queue_model.modelReset.emit()
    assert album._album_info is None


def test_outer_back_buttons_visible_and_clickable(pages):
    w,_,_,_,_=pages;w.show()
    for page,container in ((w._artist_view_page,w._artist_view_container),(w._album_view_page,w._album_view_container)):
        w._navigate_to_page(w._dashboard_page)
        w._navigate_to_page(page);drain()
        button=next(b for b in container.findChildren(QPushButton) if b.text()=='← Back')
        assert button.isVisible() and button.height()==40
        assert button.palette().color(button.palette().ColorRole.ButtonText).lightness()>100
        button.click();assert w._stacked_widget.currentWidget() is w._dashboard_page
