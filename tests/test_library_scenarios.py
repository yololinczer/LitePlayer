"""Phase 10: temporary files/storage, fake providers; never live network/audio."""
import base64
import os
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.sip import delete

from core.database import DatabaseManager
from core.local_library import LibraryStore, normalize_path, search_text
from services.library_service import LibraryScanner, LibraryService, ArtworkFiles, read_metadata
from ui.library_view import LibraryTrackModel, LibraryView, album_key, album_order
from utils.sqlite_store import connection
from utils.track_identity import track_id
from utils.cover_loader import CoverLoader
from test_product_ui_scenarios import window
from test_release_scenarios import drain


@pytest.fixture
def library(tmp_path):
    store=LibraryStore(DatabaseManager(tmp_path/'db.sqlite').db_path)
    folder=tmp_path/'music'; folder.mkdir(); store.add_folder(folder)
    reader=Mock(side_effect=lambda path,art: dict(title=Path(path).stem,artist='Исполнитель',album='Альбом',duration=42,track_no=1,disc_no=1))
    scanner=LibraryScanner(store,reader=reader,artwork_dir=tmp_path/'covers')
    return store,folder,reader,scanner


def png_bytes():
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QImage
    image=QImage(2,2,QImage.Format.Format_RGB32); image.fill(0xff334455)
    out=QBuffer(); out.open(QIODevice.OpenModeFlag.WriteOnly); image.save(out,'PNG')
    return bytes(out.data())


def files(folder,*names):
    for name in names: (folder/name).write_bytes(b'fake music')


def scan(lib):
    store,folder,reader,scanner=lib
    return scanner.scan(store.begin_scan())


def test_initial_scan_and_persistence(library):
    store,folder,reader,_=library; files(folder,'A.mp3','B.flac','C.wav','ignore.txt')
    result=scan(library)
    assert result['new']==3 and reader.call_count==3
    assert len(LibraryStore(store.db_path).tracks())==3
    assert LibraryStore(store.db_path).folders()[0]['path']==normalize_path(folder)


def test_incremental_unchanged_skips_reader(library):
    store,folder,reader,_=library; files(folder,'A.mp3'); scan(library)
    before=store.tracks(); reader.reset_mock(); result=scan(library)
    assert result['unchanged']==1; reader.assert_not_called(); assert store.tracks()==before


def test_changed_file_refreshes_metadata(library):
    store,folder,reader,_=library; files(folder,'A.mp3'); scan(library)
    (folder/'A.mp3').write_bytes(b'changed length')
    reader.side_effect=lambda *_:dict(title='New Title',artist='Other',album='New Album',duration=43)
    assert scan(library)['changed']==1
    assert store.tracks()[0]['title']=='New Title'


def test_missing_then_restored_same_signature(library):
    store,folder,reader,_=library; files(folder,'A.mp3'); scan(library)
    path=folder/'A.mp3'; stat=path.stat(); data=path.read_bytes(); path.unlink(); scan(library)
    assert store.tracks()[0]['availability']=='MISSING'; assert not store.tracks()[0]['playable']
    path.write_bytes(data); os.utime(path,ns=(stat.st_atime_ns,stat.st_mtime_ns)); reader.reset_mock(); scan(library)
    assert store.tracks()[0]['playable']; reader.assert_not_called()


def test_new_and_moved_files_are_distinct(library):
    store,folder,_,_=library; files(folder,'A.mp3'); scan(library)
    (folder/'A.mp3').rename(folder/'B.mp3'); files(folder,'C.mp3'); scan(library)
    rows=store.tracks(); assert len(rows)==3
    assert sum(r['playable'] for r in rows)==2
    assert len({r['track_id'] for r in rows})==3


def test_corrupt_reader_isolated_and_retryable(library):
    store,folder,reader,_=library; files(folder,'A.mp3','B.mp3')
    reader.side_effect=lambda p,*_: (_ for _ in ()).throw(ValueError()) if Path(p).stem=='A' else dict(title='B',artist='Artist',album='Album')
    assert scan(library)['errors']==1
    assert {r['availability'] for r in store.tracks()}=={'ERROR','AVAILABLE'}
    reader.side_effect=lambda *_:dict(title='Recovered',artist='Artist',album='Album')
    scan(library); assert all(r['playable'] for r in store.tracks())


def test_symlink_and_duplicate_roots_same_identity(library):
    store,folder,reader,_=library; files(folder,'A.mp3'); (folder/'Alias.mp3').symlink_to(folder/'A.mp3')
    store.add_folder(folder/'..'/'music'); scan(library)
    assert len(store.tracks())==1 and reader.call_count==1
    row=store.tracks()[0]; assert track_id({'file_path':str(folder/'Alias.mp3')})==row['track_id']


def test_overlap_memberships_and_folder_removal(library):
    store,folder,_,_=library; child=folder/'child'; child.mkdir(); files(child,'A.mp3'); store.add_folder(child); scan(library)
    store.remove_folder(folder); assert len(store.tracks())==1
    store.remove_folder(child); assert store.tracks()==[] and (child/'A.mp3').exists()


def test_stale_scan_cannot_resurrect_removed_folder(library):
    store,folder,_,scanner=library; files(folder,'A.mp3'); old=store.begin_scan(); store.remove_folder(folder)
    scanner.scan(old); assert store.tracks()==[] and store.folders()==[]


def test_removed_readded_folder_revision_not_reused(library):
    store,folder,_,scanner=library; files(folder,'A.mp3'); old=store.begin_scan()
    store.remove_folder(folder); store.add_folder(folder); latest=store.begin_scan()
    assert old[0]['revision']!=latest[0]['revision']
    scanner.scan(old); assert store.tracks()==[]
    scanner.scan(latest); assert len(store.tracks())==1


def test_cancelled_scan_no_publication(library):
    store,folder,reader,scanner=library; files(folder,'A.mp3','B.mp3')
    event=threading.Event(); reader.side_effect=lambda *_:(event.set() or dict(title='A',artist='A',album='A'))
    scanner.scan(store.begin_scan(),event); assert store.tracks()==[]


def test_drive_unavailable_marks_missing_retains_rows(library):
    store,folder,_,_=library; files(folder,'A.mp3'); scan(library); folder.rename(folder.with_name('away'))
    scan(library); assert store.tracks()[0]['availability']=='MISSING'
    assert 'недоступны' in store.folders()[0]['warning']


def test_permission_error_not_mistaken_for_delete(library):
    store,folder,_,scanner=library; files(folder,'A.mp3'); scan(library)
    def walk(path,**opts):
        opts['onerror'](PermissionError(13,'Denied',str(folder))); return iter([])
    with patch('services.library_service.os.walk',side_effect=walk): scan(library)
    assert store.tracks()[0]['availability']=='UNAVAILABLE'
    assert 'доступа' in store.folders()[0]['warning']


@pytest.mark.parametrize('query',[' a ','исполнитель','АЛЬБОМ','Альбом'])
def test_index_search_unicode_fields(library,query):
    store,folder,_,_=library; files(folder,'A.mp3'); scan(library); assert len(store.tracks(query))==1


def test_search_special_characters_literal(library):
    store,folder,_,_=library; files(folder,'A.mp3'); scan(library)
    assert store.tracks('%')==[] and store.tracks('_')==[]
    assert search_text(' Ａ  ß ')== 'a ss'


def test_schema_version_and_bad_optional_row(library):
    store,folder,_,_=library; files(folder,'A.mp3'); scan(library)
    with connection(store.db_path) as conn:
        conn.execute("UPDATE library_tracks SET duration='bad', track_no='bad'")
        assert conn.execute('PRAGMA user_version').fetchone()[0]==DatabaseManager.SCHEMA_VERSION
    row=store.tracks()[0]; assert row['duration_ms']==0 and row['track_no']==0
    with connection(store.db_path) as conn: conn.execute('UPDATE library_schema SET version=99')
    with pytest.raises(ValueError): LibraryStore(store.db_path)


def test_real_wav_metadata_fallback(tmp_path):
    path=tmp_path/'Песня.wav'
    with wave.open(str(path),'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(8000); wav.writeframes(b'\0\0'*800)
    result=read_metadata(path,tmp_path/'art')
    assert result['title']=='Песня' and result['artist']=='Unknown Artist'
    assert result['duration']==pytest.approx(.1)


@pytest.mark.parametrize('kind',['id3','flac','mp4','vorbis'])
def test_embedded_artwork_and_tags(tmp_path,kind):
    from mutagen.id3 import ID3, APIC, TIT2, TPE1, TALB, TRCK
    from mutagen.flac import Picture
    from mutagen._vorbis import VCommentDict
    from mutagen.mp4 import MP4Tags
    picture=Picture(); picture.type=3; picture.mime='image/png'; picture.data=png_bytes()
    tags=VCommentDict(); tags.update({'title':['Title'],'artist':['Artist'],'album':['Album'],'tracknumber':['2/10']})
    media=SimpleNamespace(tags=tags,info=SimpleNamespace(length=123))
    if kind=='id3': media.tags=ID3(); media.tags.add(TIT2(encoding=3,text=['Title'])); media.tags.add(TPE1(encoding=3,text=['Artist'])); media.tags.add(TALB(encoding=3,text=['Album'])); media.tags.add(TRCK(encoding=3,text=['2/10'])); media.tags.add(APIC(type=3,data=picture.data))
    elif kind=='flac': media.pictures=[picture]
    elif kind=='mp4': media.tags=MP4Tags(); media.tags.update({'\xa9nam':['Title'],'\xa9ART':['Artist'],'\xa9alb':['Album'],'trkn':[(2,10)],'covr':[picture.data]})
    else: tags['metadata_block_picture']=[base64.b64encode(picture.write()).decode()]
    with patch('mutagen.File',return_value=media): result=read_metadata(tmp_path/'A.mp3',tmp_path/'art')
    assert result['title']=='Title' and result['artist']=='Artist' and result['track_no']==2
    assert result['cover_url'].startswith('file:')


def test_bad_artwork_keeps_audio_metadata(tmp_path):
    from mutagen._vorbis import VCommentDict
    tags=VCommentDict(); tags['metadata_block_picture']=['%%%']
    media=SimpleNamespace(tags=tags,info=SimpleNamespace(length=1))
    with patch('mutagen.File',return_value=media): assert read_metadata(tmp_path/'A.ogg',tmp_path/'art')['cover_url']==''


def test_artwork_size_and_disk_budget(tmp_path):
    cache=ArtworkFiles(tmp_path); art=png_bytes(); cache.BUDGET=len(art)
    assert cache.save(art); assert cache.save(art); assert not cache.save(art+b'new')
    assert not cache.save(b'x'*10_000_001)
    assert sum(p.stat().st_size for p in tmp_path.iterdir())==len(art)


def test_service_scan_runs_off_gui_thread(library,qtbot):
    store,folder,reader,_=library; files(folder,'A.mp3'); service=LibraryService(store)
    thread=[]; main=threading.get_ident()
    service.scanner=LibraryScanner(store,reader=lambda *_:(thread.append(threading.get_ident()) or dict(title='A',artist='A',album='A')))
    received=[]; service.updated.connect(lambda data:received.append((threading.get_ident(),data)))
    service.rescan(); qtbot.waitUntil(lambda:bool(received),timeout=5000)
    assert thread and thread[0]!=main and received[-1][0]==main
    service.shutdown(); service._scan_pool.waitForDone(1000); service._query_pool.waitForDone(1000)


def test_stale_query_and_shutdown_publication(library,qapp):
    service=LibraryService(library[0]); published=[]; service.search_ready.connect(lambda *args:published.append(args))
    with patch.object(service._query_pool,'start'):
        service.search('A'); old=service._generations['search']; service.search('B'); latest=service._generations['search']
        service._done('search',old,{'query':'A','tracks':[1]}); assert published==[]
        service._done('search',latest,{'query':'B','tracks':[2]}); assert published==[('B',[2])]
        service.shutdown(); service._done('search',latest,{'query':'B','tracks':[3]}); assert published==[('B',[2])]


def test_empty_search_never_reads_store(library,qtbot):
    service=LibraryService(library[0]); results=[]; service.search_ready.connect(lambda *args:results.append(args))
    with patch.object(service.store,'tracks') as query:
        service.search('   '); qtbot.waitUntil(lambda:bool(results)); query.assert_not_called()
    assert results==[('',[])]; service.shutdown(); service._query_pool.waitForDone(1000)


def test_latest_pending_queries_bounded(library,qapp):
    service=LibraryService(library[0])
    with patch.object(service._query_pool,'start') as start:
        for n in range(100): service.search(str(n))
        assert start.call_count==1 and len(service._pending)==1
    service.shutdown()


def test_library_grouping_and_album_order(library,qtbot):
    store,folder,_,_=library; files(folder,'B.mp3','A.mp3'); scan(library)
    service=LibraryService(store); view=LibraryView(service); rows=store.tracks()
    rows[0].update(track_no=2,disc_no=1,album_artist='Band'); rows[1].update(track_no=1,disc_no=1,album_artist='Band')
    view.set_snapshot({'tracks':rows,'folders':store.folders()})
    assert list(view.albums)==[('Band','Альбом')]
    assert view.albums[('Band','Альбом')][0]['track_no']==1
    view.filter.setText('ИСПОЛНИТЕЛЬ'); assert view.model.rowCount()==2
    view.filter.setText('absent'); assert view.model.rowCount()==0
    view.deleteLater(); service.shutdown(); drain()


def library_row(path):
    return dict(title='Local Song',artist='Artist',album='Album',track_id=track_id({'file_path':str(path)}),file_path=str(path),url=str(path),stream_url=str(path),video_id='',source='local',duration_ms=123000,duration_s=123,cover_url='',type='Song',availability='AVAILABLE',search_key='local song artist album')


def test_unified_local_and_remote_results_survive_errors(window):
    row=library_row(Path('/tmp/local.mp3')); window._local_search_query='song'
    window._spotify_search.set_search_results({'Songs':[dict(title='Remote',artist='Artist',video_id='remote',type='Song')]})
    window._on_local_search_ready('song',[row])
    assert set(window._spotify_search._search_results)=={'Local','Songs'}
    window._on_local_search_ready('old',[dict(row,title='Old')])
    assert window._spotify_search._search_raw_results['Local'][0]['title']=='Local Song'
    window._active_search_query='song'; window._on_search_failed('song','offline')
    assert 'Local' in window._spotify_search._search_results


@pytest.mark.parametrize('action',['next','add','play'])
def test_local_queue_actions_no_remote_resolution(window,tmp_path,action,qtbot):
    path=tmp_path/'Local.mp3'; path.write_bytes(b'audio'); row=library_row(path)
    with patch.object(window._streamer,'resolve') as resolve, patch.object(window,'_on_track_found') as accepted:
        if action=='next': window._play_search_track_next(row)
        elif action=='add': window._add_search_track_to_queue(row)
        else:
            window._on_spotify_track_selected(row)
            qtbot.waitUntil(lambda: accepted.called)
            assert accepted.call_args[0][0].url==str(path)
        resolve.assert_not_called()
    current=window._playlist.items[0]
    assert current.track_id==row['track_id'] and current.album=='Album' and current.stream_url==str(path)


def test_restore_missing_local_queue_available_state(window,tmp_path,qtbot):
    row=library_row(tmp_path/'missing.mp3'); window._add_search_track_to_queue(row); window._save_queue_state()
    raw=window._settings.value('queue_state'); window._playlist.clear(); window._settings.setValue('queue_state',raw); window._restore_queue_state()
    qtbot.waitUntil(lambda:row['track_id'] in window._queue_model.unavailable_keys)
    assert 'недоступен' in window._queue_model.data(window._queue_model.index(0))
    with patch.object(window._streamer,'resolve') as resolve:
        window._play_queue_item(window._playlist.get_current())
        qtbot.waitUntil(lambda: not window._pending_playback)
        resolve.assert_not_called()
    assert not window._pending_playback


def test_local_favorites_and_stats(window,tmp_path):
    row=library_row(tmp_path/'A.mp3'); metadata=window._metadata_from_data(row)
    window._toggle_favorite_from_queue(metadata); assert window._db.is_favorite(row['track_id'])
    window._play_stats.record_play(row)
    with connection(window._db.db_path,transaction=False) as conn:
        assert conn.execute('SELECT video_id FROM play_stats').fetchone()[0]==row['track_id']


def test_local_lyrics_path_handoff(window,tmp_path):
    row=library_row(tmp_path/'A.mp3'); window._add_search_track_to_queue(row)
    with patch.object(window._lyrics_manager,'fetch_lyrics') as fetch:
        window._fetch_lyrics_for_current_track()
        assert fetch.call_args.kwargs['file_path']==tmp_path/'A.mp3'
        assert fetch.call_args.kwargs['track_id']==row['track_id']


def test_local_pages_reuse_existing_album_artist(window,tmp_path):
    row=library_row(tmp_path/'A.mp3'); row.update(album_artist='Artist',track_no=1,disc_no=1)
    window._library_page.set_snapshot({'tracks':[row],'folders':[]})
    window._open_local_album(('Artist','Album')); assert window._album_view._album_info.tracks[0]['track_id']==row['track_id']
    window._open_local_artist('Artist'); assert window._artist_view._top_tracks[0]['track_id']==row['track_id']
    with patch.object(window,'_open_local_album') as album:
        window._artist_view._on_album_clicked(window._artist_view._albums[0])
        album.assert_called_once_with(('Artist','Album'))


def test_remove_folder_does_not_stop_source(window,tmp_path):
    folder=tmp_path/'music'; folder.mkdir(); path=folder/'A.mp3'; path.write_bytes(b'audio'); window._library_store.add_folder(folder)
    window._add_search_track_to_queue(library_row(path))
    with patch.object(window._engine,'clear_source') as stop, patch.object(window._engine,'stop') as stop2:
        window._library_store.remove_folder(folder); stop.assert_not_called(); stop2.assert_not_called()
    assert window._playlist.items[0].stream_url==str(path) and path.exists()


def test_art_callback_after_model_deleted(qapp):
    model=LibraryTrackModel(); row=library_row(Path('/tmp/test.mp3')); row['cover_url']='file:///tmp/cover.png'; model.set_rows([row]); callbacks=[]
    with patch.object(CoverLoader,'load_cover',side_effect=lambda url,cb:callbacks.append(cb)):
        model.data(model.index(0,0),Qt.ItemDataRole.DecorationRole)
    delete(model); callbacks[0](QPixmap(2,2))


def test_configuration_coalescing_preserves_all_commands(library,qtbot,tmp_path):
    store,original,_,_=library; service=LibraryService(store)
    b=tmp_path/'B'; c=tmp_path/'C'; b.mkdir(); c.mkdir()
    service.configure('add',b); service.configure('add',c); service.configure('remove',original)
    qtbot.waitUntil(lambda: not service._active and not service._pending,timeout=5000)
    assert {row['path'] for row in store.folders()}=={normalize_path(b),normalize_path(c)}
    service.shutdown()


def test_configuration_sqlite_work_does_not_block_gui(library,qtbot,tmp_path):
    service=LibraryService(library[0]); entered=threading.Event(); release=threading.Event(); threads=[]
    def add(_path):
        entered.set(); threads.append(threading.get_ident()); release.wait(2)
    with patch.object(service.store,'add_folder',side_effect=add):
        service.configure('add',tmp_path)
        qtbot.waitUntil(entered.is_set)
        assert threads[0]!=threading.get_ident()
        service.shutdown(); release.set(); service._query_pool.waitForDone(2000)
    drain()


def test_shutdown_with_active_fetch_ignores_finished_publication(library,qtbot):
    store,folder,_,_=library; files(folder,'A.mp3'); service=LibraryService(store)
    entered=threading.Event(); release=threading.Event(); published=[]
    service.updated.connect(published.append)
    def reader(*_):
        entered.set(); release.wait(2); return dict(title='A',artist='A',album='A')
    service.scanner=LibraryScanner(store,reader=reader)
    service.rescan(); qtbot.waitUntil(entered.is_set); service.shutdown(); release.set()
    service._scan_pool.waitForDone(2000); drain()
    assert published==[] and store.tracks()==[]


def test_stale_progress_does_not_replace_current_status(library,qapp):
    service=LibraryService(library[0]); status=[]; service.scan_state.connect(status.append)
    service._generations['scan']=2
    service._progress(1,1000); assert status==[]
    service._progress(2,100); assert '100' in status[-1]
    service.shutdown()


def test_snapshot_does_not_clear_scan_or_error_status(library,qapp):
    service=LibraryService(library[0]); view=LibraryView(service)
    service.scan_state.emit('Сканирование…'); view.set_snapshot({'tracks':[],'folders':[]})
    assert view.status.text()=='Сканирование…'
    service.scan_state.emit('Не удалось обновить библиотеку'); view.set_snapshot({'tracks':[],'folders':[]})
    assert 'Не удалось' in view.status.text()
    service.shutdown(); view.deleteLater(); drain()


def test_local_confirmed_play_recorded_once(window,tmp_path):
    row=library_row(tmp_path/'A.mp3'); window._add_search_track_to_queue(row)
    window._playing_queue_key=row['track_id']
    with patch.object(window._engine,'source_generation',return_value=99):
        window._record_started_track(99); window._record_started_track(99)
    with connection(window._db.db_path,transaction=False) as conn:
        stats=conn.execute('SELECT video_id,play_count FROM play_stats').fetchone()
    assert stats['video_id']==row['track_id'] and stats['play_count']==1


def test_metadata_refresh_does_not_restart_current(window,tmp_path):
    path=tmp_path/'A.mp3'; path.write_bytes(b'audio'); row=library_row(path)
    window._add_search_track_to_queue(row); accepted=window._playlist.get_current()
    fresh=dict(row,title='Changed tags')
    with patch.object(window._engine,'play_stream') as play, patch.object(window._engine,'clear_source') as stop:
        window._library_page.set_snapshot({'tracks':[fresh],'folders':[]})
        window._on_library_updated({'tracks':[fresh],'folders':[]})
        play.assert_not_called(); stop.assert_not_called()
    assert window._playlist.get_current() is accepted and accepted.title=='Local Song'


def test_remote_completion_keeps_local_section(window,tmp_path):
    from core.cache import YTMusicTrack
    row=library_row(tmp_path/'A.mp3'); window._local_search_results=[row]
    remote=YTMusicTrack(video_id='remote',title='Local Song',artists=['Artist'],duration='2:03',thumbnail='')
    window._on_search_completed_with_categorization([remote])
    assert 'Local' in window._spotify_search._search_results
    assert 'Songs' in window._spotify_search._search_results
    window._on_search_completed_with_categorization([])
    assert 'Local' in window._spotify_search._search_results
    assert 'Ничего не найдено.'!=window._spotify_search._search_status.text()


def test_mtime_only_change_is_refreshed(library):
    store,folder,reader,_=library; files(folder,'A.mp3'); scan(library); reader.reset_mock()
    path=folder/'A.mp3'; stat=path.stat(); os.utime(path,ns=(stat.st_atime_ns,stat.st_mtime_ns+1_000_000))
    assert scan(library)['changed']==1 and reader.call_count==1


def test_declared_backend_formats_gate_scan(library):
    store,folder,reader,scanner=library; files(folder,'A.mp3','B.wav'); scanner.extensions=frozenset({'.wav'})
    scan(library); assert len(store.tracks())==1 and store.tracks()[0]['title']=='B'
    assert reader.call_count==1


def test_backend_change_does_not_label_present_file_missing(library):
    store,folder,_,scanner=library; files(folder,'A.mp3'); scan(library)
    scanner.extensions=frozenset({'.wav'}); scan(library)
    assert store.tracks()[0]['availability']=='UNSUPPORTED' and (folder/'A.mp3').exists()


def test_qt_capability_filter(qapp):
    from services.library_service import backend_extensions
    from PyQt6.QtMultimedia import QMediaFormat
    with patch.object(QMediaFormat,'supportedFileFormats',return_value=[QMediaFormat.FileFormat.Wave]), patch.object(QMediaFormat,'supportedAudioCodecs',return_value=[QMediaFormat.AudioCodec.Wave]):
        assert backend_extensions('qt')==frozenset({'.wav'})
    assert '.mp3' in backend_extensions('vlc')


def test_invalid_encoded_art_is_not_published(tmp_path):
    cache=ArtworkFiles(tmp_path)
    assert cache.save(b'not image')=='' and list(tmp_path.iterdir())==[]


def test_library_filter_empty_state(library,qapp):
    service=LibraryService(library[0]); view=LibraryView(service)
    view.filter.setText('нет такого трека')
    assert 'Ничего не найдено' in view.filter_status.text()
    view.deleteLater(); service.shutdown(); drain()


def test_local_artwork_uses_shared_loader_file_reply(tmp_path,qtbot):
    cache=ArtworkFiles(tmp_path/'art'); uri=cache.save(png_bytes()); received=[]
    loader=CoverLoader(); loader.load_cover(uri,received.append)
    qtbot.waitUntil(lambda:bool(received),timeout=3000)
    assert not received[0].isNull() and received[0].width()==2
    loader.cancel_pending(); loader.deleteLater(); drain()


def test_artwork_is_scaled_before_shared_pixmap_cache(tmp_path):
    from PyQt6.QtCore import QBuffer,QIODevice,QUrl
    from PyQt6.QtGui import QImage
    image=QImage(1024,800,QImage.Format.Format_RGB32); image.fill(0xff334455)
    out=QBuffer(); out.open(QIODevice.OpenModeFlag.WriteOnly); image.save(out,'PNG')
    uri=ArtworkFiles(tmp_path).save(bytes(out.data()))
    result=QImage(QUrl(uri).toLocalFile())
    assert result.width()==512 and result.height()==400


def test_local_search_error_is_distinct_and_retry_works(library,qtbot):
    store,folder,_,_=library; files(folder,'A.mp3'); scan(library)
    service=LibraryService(store); errors=[]; results=[]
    service.search_failed.connect(lambda *args:errors.append(args)); service.search_ready.connect(lambda *args:results.append(args))
    with patch.object(store,'tracks',side_effect=OSError('unavailable')):
        service.search('A'); qtbot.waitUntil(lambda:bool(errors)); assert results==[]
    service.search('A'); qtbot.waitUntil(lambda:bool(results)); assert results[0][1][0]['title']=='A'
    service.shutdown(); service._query_pool.waitForDone(1000)


def test_invalid_tag_unicode_does_not_break_batch(library):
    store,folder,reader,_=library; files(folder,'A.mp3','B.mp3')
    reader.side_effect=lambda *_:dict(title='bad\udcfftag',artist='Artist',album='Album')
    scan(library); assert len(store.tracks())==2
    assert all('?' in row['title'] for row in store.tracks())


def test_disabled_index_errors_do_not_break_service(qtbot):
    service=LibraryService(None); updates=[]; errors=[]; states=[]
    service.updated.connect(updates.append); service.search_failed.connect(lambda *a:errors.append(a)); service.scan_state.connect(states.append)
    service.refresh(); service.search('song'); service.rescan(); service.configure('add','/tmp')
    qtbot.waitUntil(lambda:bool(updates) and bool(errors))
    assert 'error' in updates[0] and all('Не удалось' in text for text in states)
    service.shutdown(); service._query_pool.waitForDone(1000)


def test_future_library_schema_keeps_main_window_usable(window,qtbot):
    import ui.main_window as main
    from test_release_scenarios import SilentEngine
    from PyQt6.QtCore import QTimer
    with patch.object(main,'LibraryStore',side_effect=ValueError('new schema')), patch.object(main,'DatabaseManager',return_value=window._db), patch.object(main,'QSettings',return_value=window._settings), patch.object(main,'AudioEngine',SilentEngine), patch.object(main,'GlobalHotkeys',return_value=None):
        other=main.MainWindow(); other._tick.stop()
        qtbot.waitUntil(lambda:'Не удалось' in other._library_page.status.text())
        assert other._library_store is None and other._playlist.items==[]
        other._library_service.shutdown(); other._lyrics_manager.clear(); other._streamer.shutdown(0); other._recommendations.shutdown(0); other._discord_rpc.cleanup()
        for timer in other.findChildren(QTimer): timer.stop()
        other.deleteLater(); drain()


def test_symlink_loop_does_not_break_other_files(library):
    store,folder,_,_=library; files(folder,'C.mp3')
    (folder/'A.mp3').symlink_to(folder/'B.mp3'); (folder/'B.mp3').symlink_to(folder/'A.mp3')
    scan(library); assert len(store.tracks())==1 and store.tracks()[0]['title']=='C'


def test_asf_tag_names_supported(tmp_path):
    from mutagen.asf import ASFTags
    tags=ASFTags(); tags.update({'Title':['Song'],'Author':['Artist'],'WM/AlbumTitle':['Album'],
           'WM/AlbumArtist':['Band'],'WM/TrackNumber':['3'],'WM/PartOfSet':['2'],'WM/Year':['2020'],'WM/Genre':['Rock']})
    media=SimpleNamespace(tags=tags,info=SimpleNamespace(length=10))
    with patch('mutagen.File',return_value=media): result=read_metadata(tmp_path/'A.wma',tmp_path/'art')
    assert result['title']=='Song' and result['album_artist']=='Band'
    assert result['track_no']==3 and result['disc_no']==2 and result['genre']=='Rock'


def test_retained_missing_title_library_queue_search_and_details(window,tmp_path,qtbot):
    import shutil
    from test_library_metadata import RETAINED
    folder=tmp_path/'missing-title'; folder.mkdir()
    shutil.copyfile(RETAINED,folder/'missing-tags.flac')
    store=window._library_store; store.add_folder(folder)
    counts=LibraryScanner(store,artwork_dir=tmp_path/'covers').scan(store.begin_scan())
    assert counts['errors']==0
    row=store.tracks('missing-tags')[0]
    window._library_page.set_snapshot(store.snapshot())
    window._library_page.filter.setText('missing-tags')
    model=window._library_page.model
    assert model.rowCount()==1
    assert model.data(model.index(0,0),Qt.ItemDataRole.DisplayRole)=='missing-tags'
    assert 'missing-tags' in model.data(model.index(0,0),Qt.ItemDataRole.ToolTipRole)
    window._add_search_track_to_queue(row)
    assert window._playlist.items[0].title=='missing-tags'
    assert 'missing-tags' in window._queue_model.data(window._queue_model.index(0))
    window._local_search_query='missing-tags'
    window._on_local_search_ready('missing-tags',[row])
    assert window._spotify_search._search_raw_results['Local'][0]['title']=='missing-tags'
    window._open_local_album((row['album_artist'],row['album']))
    assert window._album_view._album_info.tracks[0]['title']=='missing-tags'
    window._open_local_artist(row['artist'])
    assert window._artist_view._top_tracks[0]['title']=='missing-tags'
    assert not window._library_page.grab().isNull()
    drain()
