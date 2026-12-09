"""Real product widgets/queue/session with deterministic native command facts."""
from dataclasses import replace
from types import SimpleNamespace as NS
from uuid import uuid4
from unittest.mock import patch
import json
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy
from core.cache import StreamInfo
from core.canonical_store import CanonicalTrackStore
from core.canonical_tracks import CanonicalTrack,Provider,ProviderIdentity
from core.playback_orchestration import PreparedPlayback,PreparationCode
from core.playback_source_resolver import CandidateEvaluation,PlaybackEligibility,PlaybackSelection
from audio.prepared_playback import HandoffSelection
from audio.source_shift import SourceShiftController
from services.playback_source_refresh import LogicalPlaybackSource
from ui.main_window import TrackMetadata
from test_appearance_foundation import production_window
from test_source_shift import Player,snap,replace_snap


@pytest.fixture
def shift_ui(production_window,tmp_path,monkeypatch):
    w,_,_=production_window
    ids=tuple(ProviderIdentity(Provider.LOCAL,str(tmp_path/f'{i}.m4a')) for i in range(2))+(ProviderIdentity(Provider.YOUTUBE,'ownedVideo'),ProviderIdentity(Provider.SPOTIFY,'metadata'))
    for i in ids[:2]:__import__('pathlib').Path(i.provider_id).write_bytes(b'owned')
    track=CanonicalTrack(str(uuid4()),'Canonical title',provider_identities=ids)
    store=CanonicalTrackStore(w._db.db_path);store.create(track)
    e=CandidateEvaluation(ids[0],PlaybackEligibility.ELIGIBLE,0,())
    plan=PreparedPlayback(track,PlaybackSelection(e,(e,)),PreparationCode.CANONICAL)
    entry=TrackMetadata('Original title','Original artist','',ids[0].provider_id,'',album='Original album',
        canonical_id=track.canonical_id,original_source_identity=ids[0],selected_source_identity=ids[0])
    w._playlist.set_tracks([entry]);w._playlist.play_at_index(0);entry=w._playlist.get_current()
    w._playing_queue_entry=entry;w._playing_queue_key=w._playlist._track_key(entry)
    w._orchestration.plan=plan;w._orchestration.current_identity=ids[0]
    source=LogicalPlaybackSource(ids[0],'native-aac-v1')
    active=HandoffSelection(plan,entry.queue_entry_id,source,source.key);s=snap(active)
    player=Player(s)
    backend=NS(snapshot=s,_shared={'player':player},register_source_shift=lambda *a:None)
    engine=w._engine;engine._native=backend;engine._native_active=True;engine._source_generation=4
    monkeypatch.setattr(type(engine),"backend",property(lambda owner:"native" if owner is engine else "qt"))
    info=StreamInfo(url=ids[0].provider_id,query=ids[0].provider_id,title=entry.title,extractor=entry.artist)
    engine._current_info=info;w._current_track_info=info
    import ui.source_shift as module
    monkeypatch.setattr(module,'SourceShiftController',lambda *a,**k:SourceShiftController(*a,native=NS(PreparationRequest=lambda *x,**kw:(x,kw)),**k))
    yield NS(w=w,entry=entry,ids=ids,player=player,backend=backend,service=w._source_shift)
    w._source_shift.reset();engine._native=None;engine._native_active=False


def test_menu_current_unavailable_and_keyboard(shift_ui):
    s=shift_ui;s.service.populate();actions=s.service.menu.actions()
    assert actions[0].isChecked() and actions[1].isEnabled()
    assert not actions[2].isEnabled()
    assert s.w._player_bar.source_selector.focusPolicy()==Qt.FocusPolicy.StrongFocus
    assert s.w._player_bar.source_selector.accessibleName()=='Изменить источник текущей записи'
    assert 'owned' not in ' '.join(a.text() for a in actions)


@pytest.mark.parametrize('repeat,shuffle',[(0,False),(1,False),(2,True)])
def test_commit_preserves_logical_product_and_session(shift_ui,repeat,shuffle):
    s=shift_ui;w=s.w;svc=s.service
    w._repeat_mode=repeat;w._shuffle=shuffle
    before=(s.entry.title,s.entry.artist,s.entry.album,s.entry.queue_entry_id,s.entry.original_source_identity,w._engine.source_generation())
    started=QSignalSpy(w._engine.source_started);changed=QSignalSpy(w._engine.playback_source_changed)
    svc.populate()
    with patch.object(w._lyrics_manager,'clear') as clear,patch.object(w,'_record_started_track') as stats:
        svc.menu.actions()[1].trigger()
        s.player.snapshot=replace_snap(s.player.snapshot,state='Ready')
        for _ in range(5):s.backend.snapshot=s.player.snapshot;svc.observe(s.player.snapshot)
        clear.assert_not_called();stats.assert_not_called()
    assert len(started)==0 and len(changed)==1
    assert (s.entry.title,s.entry.artist,s.entry.album,s.entry.queue_entry_id,s.entry.original_source_identity,w._engine.source_generation())==before
    assert s.entry.selected_source_identity==s.ids[1]
    assert w._playlist.current_index==0 and len(w._playlist.items)==1
    assert w._repeat_mode==repeat and w._shuffle==shuffle
    raw=w._settings.value('queue_state');assert s.ids[1].provider_id in raw
    assert 'signal_alignment' not in raw and 'headers' not in raw
    with patch.object(w._engine,'play_stream') as play:w._restore_queue_state();play.assert_not_called()
    assert w._playlist.items[0].selected_source_identity==s.ids[1]


def test_failed_alignment_keeps_source_label_and_logical_play(shift_ui):
    s=shift_ui;svc=s.service;svc.populate();label=s.w._player_bar.source_selector.text()
    svc.menu.actions()[1].trigger();svc.observe(s.player.snapshot)
    for attempt in range(3):
        s.player.snapshot=replace_snap(s.player.snapshot,state='Failed',failure='PreparedAlignmentNotCertified')
        for _ in range(4):svc.observe(s.player.snapshot)
    assert s.entry.selected_source_identity==s.ids[0]
    assert s.w._player_bar.source_selector.text()==label
    assert 'commit' not in s.player.calls


def test_removed_current_and_replacement_cancel_pending(shift_ui):
    s=shift_ui;svc=s.service;svc.populate();svc.menu.actions()[1].trigger()
    s.w._playlist.remove_at(0);svc.observe(s.player.snapshot);svc.observe(s.player.snapshot)
    assert 'commit' not in s.player.calls
    svc.reset();assert svc.controller is None


@pytest.mark.parametrize('invalid',[None,'wrong-video','closed-lease','wrong-path'])
def test_active_completed_provider_cache_requires_exact_retained_lease(shift_ui,invalid):
    from utils.audio_cache import Lease
    from core.source_shift import SourceShiftError
    s=shift_ui;w=s.w;identity=s.ids[2]
    e=CandidateEvaluation(identity,PlaybackEligibility.ELIGIBLE,0,())
    w._orchestration.plan=replace(w._orchestration.plan,selection=PlaybackSelection(e,(e,)))
    s.entry.selected_source_identity=identity
    path=s.ids[0].provider_id
    lease=Lease(s.ids[1].provider_id if invalid=='wrong-path' else path)
    w._engine._audio_cache_lease=lease
    w._engine._current_info=StreamInfo(query='https://www.youtube.com/watch?v='+identity.provider_id,
        url=path,video_id='other' if invalid=='wrong-video' else identity.provider_id)
    if invalid=='closed-lease':lease.close()
    try:
        if invalid is not None:
            with pytest.raises(SourceShiftError,match='ActiveBindingRequired'):s.service._context()
        else:
            active=s.service._context()[2]
            assert active.source.identity==identity
            assert active.source.representation=='native-cache-aac-v1'
            s.service.populate()
            assert any(a.isChecked() and 'YouTube' in a.text() for a in s.service.menu.actions())
            assert not s.player.calls  # Binding discovery alone submits no preparation.
            w._engine.accept_source_shift(LogicalPlaybackSource(s.ids[1],'native-aac-v1'))
            assert lease.closed and w._engine._audio_cache_lease is None
            assert w._engine._current_info.cache_lease is None
    finally:
        lease.close();w._engine._audio_cache_lease=None


def test_local_to_youtube_persists_stable_selected_only(shift_ui,monkeypatch,qtbot):
    from services.playback_source_refresh import RefreshedPlaybackSource
    from ui.source_shift import _Resolve
    s=shift_ui;w=s.w;svc=s.service
    target=LogicalPlaybackSource(s.ids[2],'140',(('acodec','mp4a.40.2'),))
    transport=RefreshedPlaybackSource(target,'https://owned.invalid/audio?signature=SECRET',(('X-Owned','SECRET'),))
    monkeypatch.setattr(_Resolve,'run',lambda job:job.signals.done.emit(job,transport))
    svc.populate();svc.menu.actions()[3].trigger()
    qtbot.waitUntil(lambda:svc.job is None)
    for _ in range(3):svc.observe(s.player.snapshot)
    s.player.snapshot=replace_snap(s.player.snapshot,state='Ready')
    for _ in range(5):svc.observe(s.player.snapshot)
    assert s.entry.selected_source_identity==s.ids[2]
    assert s.entry.original_source_identity==s.ids[0]
    raw=w._settings.value('queue_state')
    assert 'SECRET' not in raw and 'owned.invalid' not in raw
    assert 'ownedVideo' in raw
    assert w._engine._current_info.url==transport.url # credentials remain volatile.
    assert w._current_track_info.title==s.entry.title


def test_source_row_fits_existing_player_height(shift_ui,qapp):
    from PyQt6.QtCore import QPoint
    from pathlib import Path
    s=shift_ui;bar=s.w._player_bar
    bar.set_current_navigation(True,artist=True,album=True,source='Local · Native · AAC')
    bar.resize(1100,92);bar.show();qapp.processEvents()
    button=bar.source_selector;top=button.mapTo(bar,QPoint(0,0)).y()
    assert top>=0 and top+button.height()<=bar.height()
    assert button.height()>=16
    bar.grab().save(str(Path(__file__).resolve().parent/'artifacts/audio_engine_v3/ae3.1/ui-source-selector.png'))
