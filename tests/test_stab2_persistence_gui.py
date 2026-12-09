"""Durable authority, conservative migration and bounded GUI work contracts."""
from dataclasses import replace
from uuid import uuid4
from unittest.mock import patch
import json
import sqlite3
from pathlib import Path

import pytest
from PyQt6.QtCore import QTimer
from core.canonical_tracks import Provider, ProviderIdentity, CanonicalTrack
from core.canonical_store import CanonicalTrackStore
from core.database import DatabaseManager
from core.durable_sources import StablePersistentSource, durable_track_data, safe_recovery_snapshot
from ui.main_window import TrackMetadata
from ui.album_view import AlbumViewWidget, AlbumInfo
from test_appearance_foundation import production_window


def test_play_stats_redacts_new_and_old_transport_without_title_fallback(tmp_path):
    from core.recommendations import PlayStatsStore, Recommendation
    path=tmp_path/'stats.db'
    store=PlayStatsStore(path)
    url='https://owned.invalid/OWNED_SECRET/audio?signature=OWNED_SECRET'
    store.record_play(dict(stream_url=url,title='Logical',artist='Original'))
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO play_stats(video_id,title,artist,play_count) VALUES(?,?,?,?)",
                     ('url:'+url+'old','Old logical','Original',3))
    store=PlayStatsStore(path)
    stats=store.all_stats()
    assert len(stats)==2 and sum(x.play_count for x in stats)==4
    for row in stats:
        assert row.video_id.startswith('unresolved:') and 'OWNED_SECRET' not in row.video_id
        payload=Recommendation(row.video_id,row.title,row.artist).to_dict()
        assert payload['query']==payload['stream_url']=='' and payload['requires_resolution']
    with sqlite3.connect(path) as conn:
        assert 'OWNED_SECRET' not in str(conn.execute('SELECT * FROM play_stats').fetchall())
        assert conn.execute("SELECT value FROM recommendation_meta WHERE key='source_identity_schema'").fetchone()[0]=='2'


def track(key, **extra):
    return TrackMetadata('Logical '+key, 'Original artist', '',
        'https://www.youtube.com/watch?v='+key, key, **extra)


@pytest.mark.parametrize('url', ['https://www.youtube.com/watch?v=owned', 'https://youtu.be/owned'])
def test_original_watch_url_identity_survives_missing_video_field(url):
    metadata=TrackMetadata('Logical','Artist','',url,'')
    assert metadata.original_source_identity==ProviderIdentity(Provider.YOUTUBE,'owned')
    assert durable_track_data(vars(metadata))['track_id']=='youtube:owned'


def test_row_uuid_and_canonical_association_survive_reorder_restore(production_window):
    w,_,_=production_window
    cid=str(uuid4());original=ProviderIdentity(Provider.YTMUSIC,'ownedA')
    selected=ProviderIdentity(Provider.LOCAL,'/owned/mapped.m4a')
    a=track('ownedA',canonical_id=cid,original_source_identity=original,
            selected_source_identity=selected,metadata_authority='original_selection')
    b=track('ownedB');w._playlist.set_tracks([a,b]);w._playlist.move(0,1)
    assert w._playlist.items[1].queue_entry_id==a.queue_entry_id
    w._save_queue_state();raw=w._settings.value('queue_state');w._playlist.clear()
    w._settings.setValue('queue_state',raw)
    with patch.object(w._engine,'play_stream')as play:w._restore_queue_state();play.assert_not_called()
    restored=w._playlist.items[1]
    assert restored.canonical_id==cid and restored.queue_entry_id==a.queue_entry_id
    assert restored.original_source_identity==original and restored.selected_source_identity==selected
    assert restored.title==a.title and restored.stream_url==a.stream_url
    assert w._stream_query(restored)==a.stream_url  # selected source is descriptive, never restore authority.


def test_duplicate_rows_distinct_and_metadata_replacement_keeps_row_identity(production_window):
    w,_,_=production_window;a=track('A');w._playlist.set_tracks([a,a])
    assert len({x.queue_entry_id for x in w._playlist.items})==2
    before=w._playlist.items[0].queue_entry_id
    w._playlist.play_at_index(0);w._playlist.replace_current(track('A'))
    assert w._playlist.items[0].queue_entry_id==before


def test_transport_candidate_cannot_overwrite_logical_metadata(production_window):
    w,_,_=production_window;cid=str(uuid4())
    a=track('A',canonical_id=cid,album='Original album')
    w._playlist.set_tracks([a]);w._playlist.play_at_index(0)
    candidate=TrackMetadata('Different transport label','Transport artist','',
        '/owned/mapped.m4a','',canonical_id=str(uuid4()),
        selected_source_identity=ProviderIdentity(Provider.LOCAL,'/owned/mapped.m4a'))
    w._playlist.replace_current(candidate)
    accepted=w._playlist.get_current()
    assert (accepted.title,accepted.artist,accepted.album)==(a.title,a.artist,a.album)
    assert accepted.canonical_id==cid and accepted.queue_entry_id==a.queue_entry_id
    assert accepted.original_source_identity==a.original_source_identity
    assert accepted.selected_source_identity==candidate.selected_source_identity
    assert w._stream_query(accepted)==a.stream_url


def test_schema1_migration_assigns_rows_without_fuzzy_merge(production_window):
    w,_,_=production_window
    rows=[dict(title='Same',artist='Same',cover_url='',stream_url='',video_id=k)for k in('A','B')]
    w._settings.setValue('queue_state',json.dumps(dict(version=1,index=0,items=rows)))
    w._restore_queue_state()
    assert len(w._playlist.items)==2 and all(x.canonical_id is None for x in w._playlist.items)
    assert len({x.queue_entry_id for x in w._playlist.items})==2
    saved=json.loads(w._settings.value('queue_state'));assert saved['version']==2
    assert [r['video_id']for r in saved['items']]==['A','B']


@pytest.mark.parametrize('query', ['?token=OWNED_SECRET','?signature=OWNED_SECRET','?expires=123&auth=OWNED_SECRET',''])
def test_unasserted_generic_transport_never_enters_queue_or_collections(production_window,tmp_path,query):
    w,_,_=production_window;url='https://owned.invalid/cdn/OWNED_SECRET.m4a'+query
    a=TrackMetadata('Logical','Artist','',url,'');w._playlist.set_tracks([a]);w._save_queue_state()
    raw=w._settings.value('queue_state');assert 'OWNED_SECRET'not in raw
    saved=json.loads(raw)['items'][0];assert saved['requires_resolution']and saved['stream_url']==''
    db=DatabaseManager(tmp_path/'collections.db');data=dict(title='Logical',artist='Artist',url=url)
    db.add_to_history(data);db.toggle_favorite(data);pid=db.create_playlist('Owned');db.add_track_to_playlist(pid,data)
    for rows in (db.get_history(),db.get_favorites(),db.get_playlist_tracks(pid)):
        assert 'OWNED_SECRET'not in json.dumps(rows)
        assert rows[0]['requires_resolution']and rows[0]['stream_url']==''
    w._restore_queue_state();assert not w._stream_query(w._playlist.get_current())
    assert 'OWNED_SECRET'not in safe_recovery_snapshot('bad '+url)


def test_explicit_stable_direct_policy_survives_session_and_collection(production_window,tmp_path):
    w,_,_=production_window;url='https://owned.invalid/stable-track.m4a'
    authority=StablePersistentSource.stable_direct(url)
    assert durable_track_data(dict(url=url))['requires_resolution']
    a=TrackMetadata('Stable','Artist','',url,'',persistent_source=authority)
    w._playlist.set_tracks([a]);w._save_queue_state();w._restore_queue_state()
    assert w._playlist.get_current().persistent_source==authority
    assert w._stream_query(w._playlist.get_current())==url
    with pytest.raises(ValueError):StablePersistentSource.stable_direct(url+'?token=secret')
    with pytest.raises(ValueError):StablePersistentSource.stable_direct('https://user:secret@owned.invalid/track')
    db=DatabaseManager(tmp_path/'stable.db');db.toggle_favorite(dict(url=url,persistent_source=authority))
    assert db.get_favorites()[0]['persistent_source']==dict(kind='stable_direct',value=url)


def test_known_collection_canonical_id_is_additive_and_old_rows_stay_unassociated(tmp_path):
    path=tmp_path/'collections.db';db=DatabaseManager(path)
    cid=str(uuid4());db.add_to_history(dict(video_id='before',title='Same',artist='Same'))
    store=CanonicalTrackStore(path);store.create(CanonicalTrack(cid,'Same',('Same',),
        provider_identities=(ProviderIdentity(Provider.YTMUSIC,'after'),)))
    db.toggle_favorite(dict(video_id='after',title='Same',artist='Same'))
    assert db.get_favorites()[0]['canonical_id']==cid
    assert db.get_history()[0]['canonical_id']is None
    pid,_=db.create_playlist_with_tracks('Canonical',[dict(video_id='after',canonical_id=cid)])
    assert db.get_playlist_tracks(pid)[0]['canonical_id']==cid


def test_schema1_collection_transport_migration_and_safe_backup(tmp_path):
    path=tmp_path/'old.db';db=DatabaseManager(path)
    with sqlite3.connect(path)as conn:
        conn.execute('PRAGMA user_version=1')
        conn.execute("INSERT INTO history(query,video_id,track_id,stream_url) VALUES (?,?,?,?)",
            ('https://owned.invalid/a?token=OWNED_SECRET','','url:https://owned.invalid/a?token=OWNED_SECRET','https://owned.invalid/a?token=OWNED_SECRET'))
    migrated=DatabaseManager(path)
    assert 'OWNED_SECRET'not in json.dumps(migrated.get_history())
    with sqlite3.connect(migrated.last_backup)as conn:
        assert 'OWNED_SECRET'not in str(conn.execute('SELECT query,track_id,stream_url FROM history').fetchall())


def test_album_has_one_bounded_cancellable_batch_owner(qtbot):
    view=AlbumViewWidget();qtbot.addWidget(view)
    rows=[dict(title=str(i),artist='Artist',video_id=str(i))for i in range(500)]
    view.set_album(AlbumInfo('Owned','Artist','','2026',500,rows))
    assert len(view._track_items)<=4 and not view.render_complete
    assert len(view.findChildren(QTimer))==1
    # Replacing the album cancels unfinished old work, no stale row publication.
    view.set_album(AlbumInfo('Latest','Artist','','2026',3,rows[:3]))
    qtbot.waitUntil(lambda:view.render_complete,timeout=5000)
    assert [r._track_data['title']for r in view._track_items]==['0','1','2']
    view.clear();assert not view._row_timer.isActive()


def test_queue_burst_coalesces_save_but_core_order_and_shutdown_flush_are_immediate(production_window,qtbot):
    w,_,_=production_window;w._playlist.set_tracks([track(str(i))for i in range(100)])
    w._flush_queue_side_effects()
    with patch.object(w,'_save_queue_state',wraps=w._save_queue_state)as save:
        initial=w._playlist.mutation_revision
        for _ in range(30):w._playlist.remove_at(len(w._playlist.items)-1)
        assert len(w._playlist.items)==70 and w._playlist.mutation_revision==initial+30
        assert save.call_count==0
        qtbot.waitUntil(lambda:save.call_count==1)
        assert [r['video_id']for r in json.loads(w._settings.value('queue_state'))['items']]==[str(i)for i in range(70)]
        w._playlist.remove_at(69)
        w._cleanup_and_quit()  # no event-loop turn before final durable flush.
        assert len(json.loads(w._settings.value('queue_state'))['items'])==69
        assert not w._queue_side_effect_timer.isActive()
