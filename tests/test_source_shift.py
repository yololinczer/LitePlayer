"""Source Shift safety gates. No URL, matcher score or display text authorizes a shift."""
from dataclasses import replace
from types import SimpleNamespace as NS
from uuid import uuid4
import pytest

from audio.prepared_playback import HandoffSelection
from audio.source_shift import SourceShiftController, SourceShiftState
from core.canonical_store import CanonicalTrackStore
from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.playback_orchestration import PreparedPlayback, PreparationCode
from core.playback_source_resolver import CandidateEvaluation, PlaybackEligibility, PlaybackSelection
from core.recording_variants import RecordingVariantEvidence
from core.source_shift import (CandidateState, ExactTimelineAuthority, SameRecordingAuthority,
                               SourceShiftAlignment, SourceShiftCandidateService, SourceShiftError)
from services.playback_source_refresh import LogicalPlaybackSource, RefreshedPlaybackSource


def snap(selection, epoch=1, rev=1, state='Empty', source_id=None, plan_id=None):
    active=NS(**dict(zip(('canonical_id','queue_entry_id','selected_source','representation'),selection.native_identity)),generation=4,media_epoch=epoch,source_revision=rev)
    return NS(generation=4,state='Playing',position_ns=0,preparation=NS(active=active,state=state,source_id=source_id,plan_id=plan_id,commit_requested=False,failure=None))


class Receipt:
    def __init__(self,snapshot,error=None):self.value=NS(snapshot=snapshot,error_code=error)
    def poll(self):return self.value


class Player:
    def __init__(self,snapshot):self.snapshot=snapshot;self.calls=[];self.sid=0;self.req=None
    def try_bind_handoff_identity(self,*args):self.calls.append('bind');return Receipt(self.snapshot)
    def try_prepare_local(self,path,req):
        self.calls.append('prepare');self.req=req;self.sid+=1
        self.snapshot=replace_snap(self.snapshot,state='Inspecting',source_id=self.sid,plan_id=None)
        return Receipt(self.snapshot)
    def try_prepare_remote(self,url,req,headers,ca_pem=None):return self.try_prepare_local('',req)
    def try_arm_handoff(self,sid,frame):
        self.calls.append('arm');assert sid==self.sid
        self.snapshot=replace_snap(self.snapshot,state='Armed',plan_id=self.sid*2)
        return Receipt(self.snapshot)
    def try_commit_handoff(self,pid):
        self.calls.append('commit');assert pid==self.sid*2
        a=self.req[0]; active=NS(generation=a[0].generation,media_epoch=a[0].media_epoch+1,source_revision=a[0].source_revision+1,
            canonical_id=a[1],queue_entry_id=a[2],selected_source=a[3],representation=a[4])
        self.snapshot=replace_snap(self.snapshot,state='Committed',active=active,commit_requested=True)
        return Receipt(self.snapshot)
    def try_cancel_prepared(self,sid):
        self.calls.append('cancel');self.snapshot=replace_snap(self.snapshot,state='Cancelled');return Receipt(self.snapshot)


def replace_snap(s,**prep):return NS(**(vars(s)|{'preparation':NS(**(vars(s.preparation)|prep))}))


@pytest.fixture
def setup(tmp_path):
    ids=tuple(ProviderIdentity(Provider.LOCAL,str(tmp_path/f'{i}.m4a')) for i in range(4))+(ProviderIdentity(Provider.YOUTUBE,'owned'),ProviderIdentity(Provider.SPOTIFY,'metadata'))
    [__import__('pathlib').Path(i.provider_id).write_bytes(b'owned') for i in ids[:4]]
    store=CanonicalTrackStore(tmp_path/'canonical.sqlite');track=CanonicalTrack(str(uuid4()),'logical',provider_identities=ids);store.create(track)
    sources=tuple(LogicalPlaybackSource(i,'140' if i.provider!=Provider.LOCAL else 'aac') for i in ids)
    selected=CandidateEvaluation(ids[0],PlaybackEligibility.ELIGIBLE,0,())
    playback=PreparedPlayback(track,PlaybackSelection(selected,(selected,)),PreparationCode.CANONICAL)
    active=HandoffSelection(playback,str(uuid4()),sources[0],b'x'*32)
    snapshot=snap(active);player=Player(snapshot);members={active.queue_entry_id:track.canonical_id};commits=[]
    controller=SourceShiftController(player,store,lambda q,c:members.get(q)==c,native=NS(PreparationRequest=lambda *a,**kw:(a,kw)),clock=lambda:10,committed=lambda *args:commits.append(args))
    controller.bind(snapshot,active,original_requested_source=ids[0]);controller.observe(snapshot)
    proofs=tuple(ExactTimelineAuthority(sources[0],s,b'x'*32,'owned-exact-entity-v1') for s in sources[1:])
    candidates=SourceShiftCandidateService().discover(track,sources[0],sources=sources,exact=proofs)
    candidates=tuple(next(c for c in candidates if c.source==source) for source in sources)
    return NS(store=store,track=track,sources=sources,active=active,player=player,controller=controller,members=members,commits=commits,candidates=candidates)


def drive_ready(s):
    s.controller.observe(s.player.snapshot)
    s.player.snapshot=replace_snap(s.player.snapshot,state='Ready')
    for _ in range(4):s.controller.observe(s.player.snapshot)


def test_commit_changes_only_source_once(setup):
    s=setup;c=s.controller;c.request(s.player.snapshot,s.candidates[1]);assert c.active==s.active
    drive_ready(s)
    assert c.state==SourceShiftState.COMPLETED and len(s.commits)==1
    assert c.active.playback.track==s.active.playback.track
    assert c.active.queue_entry_id==s.active.queue_entry_id
    assert c.original_requested_source==s.sources[0].identity
    assert c.active.source==s.sources[1]
    c.observe(s.player.snapshot);assert len(s.commits)==1
    assert not any(x=='open' for x in s.player.calls)


def test_current_source_no_preparation_and_cancels_target(setup):
    s=setup;c=s.controller
    assert c.request(s.player.snapshot,s.candidates[0]) is None
    assert s.player.calls==['bind']
    c.request(s.player.snapshot,s.candidates[1]);c.request(s.player.snapshot,s.candidates[0]);c.observe(s.player.snapshot);c.observe(s.player.snapshot)
    assert 'commit' not in s.player.calls and c.active==s.active


@pytest.mark.parametrize('change',['queue','mapping','generation','epoch','revision','source','failed','provider'])
def test_authority_invalidated_before_arm(setup,change):
    s=setup;c=s.controller;c.request(s.player.snapshot,s.candidates[1]);c.observe(s.player.snapshot)
    if change=='queue':s.members.clear()
    elif change=='mapping':s.store.update_metadata(s.track.canonical_id,title='corrected')
    elif change=='provider':c._enabled=lambda _:False
    elif change=='failed':s.player.snapshot.state='Failed'
    elif change=='source':s.player.snapshot.preparation.active.selected_source=b'z'*32
    else:setattr(s.player.snapshot.preparation.active,{'epoch':'media_epoch','revision':'source_revision'}.get(change,change),99)
    s.player.snapshot=replace_snap(s.player.snapshot,state='Ready')
    c.observe(s.player.snapshot);c.observe(s.player.snapshot)
    assert 'commit' not in s.player.calls and c.active==s.active
    assert c.error_code


def test_rejected_receipt_with_no_snapshot_keeps_current(setup):
    s=setup;c=s.controller
    s.player.try_prepare_local=lambda *a:Receipt(None,'PreparedResourceBudgetExceeded')
    c.request(s.player.snapshot,s.candidates[1]);c.observe(s.player.snapshot)
    assert c.error_code=='PreparedResourceBudgetExceeded' and c.active==s.active


def test_late_resolver_and_wrong_source_cannot_apply(setup):
    s=setup;c=s.controller
    rid=c.request(s.player.snapshot,s.candidates[4]);assert c.state==SourceShiftState.RESOLVING
    c.cancel();assert not c.resolved(rid,RefreshedPlaybackSource(s.sources[4],'https://owned.invalid/a?token=secret'))
    c.observe(s.player.snapshot)
    rid=c.request(s.player.snapshot,s.candidates[4])
    assert not c.resolved(rid,RefreshedPlaybackSource(s.sources[1],'https://owned.invalid/a'))
    assert c.error_code=='SourceShiftResolvedSourceMismatch'


def test_rapid_selection_only_latest_submits_after_cancellation(setup):
    s=setup;c=s.controller
    c.request(s.player.snapshot,s.candidates[1]);c.request(s.player.snapshot,s.candidates[2]);c.request(s.player.snapshot,s.candidates[3])
    for _ in range(4):c.observe(s.player.snapshot)
    assert s.player.calls==['bind','prepare','cancel','prepare']
    drive_ready(s)
    assert c.active.source==s.sources[3] and len(s.commits)==1


def test_signal_confidence_enum_cannot_bypass_native_proof(setup):
    s=setup
    with pytest.raises(SourceShiftError,match='NativeAlignmentCertificateRequired'):
        replace(s.candidates[1],alignment=SourceShiftAlignment.SIGNAL_CERTIFIED,exact=None)
    candidates=SourceShiftCandidateService().discover(s.track,s.sources[0],sources=s.sources)
    s.controller.request(s.player.snapshot,candidates[1])
    assert s.player.req[1]['alignment']=='high'
    assert s.player.req[0][4]!=s.active.exact_representation


def test_capability_variant_backend_and_mapping_are_separate(setup):
    s=setup;svc=SourceShiftCandidateService()
    assert s.candidates[-1].state==CandidateState.UNAVAILABLE
    candidates=svc.discover(s.track,s.sources[0],sources=s.sources,backend='vlc')
    assert candidates[1].state==CandidateState.BACKEND_UNSUPPORTED
    facts=((s.sources[0].identity,RecordingVariantEvidence.from_provider(True,'local','a')),
           (s.sources[1].identity,RecordingVariantEvidence.from_provider(False,'local','b')))
    candidates=svc.discover(s.track,s.sources[0],sources=s.sources,variants=facts)
    assert candidates[1].alignment==SourceShiftAlignment.UNSAFE
    assert candidates[2].state==CandidateState.AVAILABLE # UNKNOWN is missing evidence.
    with pytest.raises(SourceShiftError):SameRecordingAuthority(s.track,s.sources[0].identity,ProviderIdentity(Provider.YOUTUBE,'unmapped'))


def test_stale_request_and_supersession_stress(setup):
    s=setup;c=s.controller
    stale=[]
    for i in range(3000):
        stale.append(c.request(s.player.snapshot,s.candidates[4]))
        c.cancel();c.observe(s.player.snapshot)
    transport=RefreshedPlaybackSource(s.sources[4],'https://owned.invalid/a?secret=never-logged')
    for i in range(10000):assert not c.resolved(stale[i%len(stale)],transport)
    assert len(c.facts)<=64 and s.player.calls==['bind'] and c.active==s.active
    assert 'secret' not in repr(c.facts) and 'owned.invalid' not in repr(c.facts)


def test_local_target_replacement_and_disappearance_cancel_before_commit(setup):
    from pathlib import Path
    s=setup;c=s.controller;c.request(s.player.snapshot,s.candidates[1]);c.observe(s.player.snapshot)
    Path(s.sources[1].identity.provider_id).unlink()
    s.player.snapshot=replace_snap(s.player.snapshot,state='Ready');c.observe(s.player.snapshot)
    assert c.error_code=='SourceShiftLocalUnavailable' and 'commit' not in s.player.calls


def test_ytmusic_is_exact_video_protocol_alias_not_spotify_guess(setup):
    s=setup
    music=ProviderIdentity(Provider.YTMUSIC,'exactVideo')
    video=ProviderIdentity(Provider.YOUTUBE,'exactVideo')
    t=replace(s.track,provider_identities=(s.sources[0].identity,music))
    candidates=SourceShiftCandidateService().discover(t,s.sources[0])
    assert any(c.source.identity==video for c in candidates)
    assert not any(c.source.identity.provider==Provider.SPOTIFY for c in candidates)
    SameRecordingAuthority(t,s.sources[0].identity,video)
    with pytest.raises(SourceShiftError):SameRecordingAuthority(t,s.sources[0].identity,ProviderIdentity(Provider.YOUTUBE,'differentVideo'))


@pytest.mark.parametrize('youtube_active',[False,True])
def test_music_alias_retains_known_variant_facts_for_current_and_target(setup,youtube_active):
    s=setup;local=s.sources[0].identity
    music=ProviderIdentity(Provider.YTMUSIC,'variant-video')
    video=ProviderIdentity(Provider.YOUTUBE,'variant-video')
    track=replace(s.track,provider_identities=(local,music))
    active=LogicalPlaybackSource(video,'140') if youtube_active else s.sources[0]
    variants=((local,RecordingVariantEvidence.from_provider(False,'local',local.provider_id)),
              (music,RecordingVariantEvidence.from_provider(True,'ytmusic',music.provider_id)))
    choices=SourceShiftCandidateService().discover(track,active,variants=variants)
    target=next(c for c in choices if c.source.identity==(local if youtube_active else video))
    assert target.state==CandidateState.UNALIGNED and target.alignment==SourceShiftAlignment.UNSAFE


@pytest.mark.parametrize('reverse',[False,True])
def test_conflicting_alias_variant_facts_are_unsafe_in_both_orders(setup,reverse):
    s=setup;local=s.sources[0].identity
    music=ProviderIdentity(Provider.YTMUSIC,'variant-video')
    video=ProviderIdentity(Provider.YOUTUBE,'variant-video')
    track=replace(s.track,provider_identities=(local,music,video))
    variants=[(music,RecordingVariantEvidence.from_provider(True,'ytmusic',music.provider_id)),
              (video,RecordingVariantEvidence.from_provider(False,'youtube',video.provider_id))]
    if reverse:variants.reverse()
    variants.append((video,RecordingVariantEvidence()))  # Missing facts cannot erase known ones.
    choices=SourceShiftCandidateService().discover(track,s.sources[0],variants=variants)
    target=next(c for c in choices if c.source.identity==video)
    assert target.state==CandidateState.UNALIGNED and target.alignment==SourceShiftAlignment.UNSAFE


def test_expired_resolution_retries_are_finite_and_old_attempts_stale(setup):
    s=setup;c=s.controller
    c.request(s.player.snapshot,s.candidates[4])
    first=c.resolution_token
    expired=RefreshedPlaybackSource(s.sources[4],'https://owned.invalid/a',expires_at=9)
    for i in range(3):
        token=c.resolution_token
        assert not c.resolved(token,expired)
        c.observe(s.player.snapshot);c.observe(s.player.snapshot)
    assert c.error_code=='PreparedUrlExpired'
    assert not c.resolved(first,RefreshedPlaybackSource(s.sources[4],'https://owned.invalid/a',expires_at=50))
    assert 'prepare' not in s.player.calls


@pytest.mark.parametrize('eligibility',list(PlaybackEligibility))
def test_restored_preference_reorders_valid_selection_for_only_that_row(setup,monkeypatch,eligibility):
    import core.playback_orchestration as module
    s=setup
    a=CandidateEvaluation(s.sources[0].identity,PlaybackEligibility.ELIGIBLE,0,())
    b=CandidateEvaluation(s.sources[1].identity,eligibility,1,())
    monkeypatch.setattr(module,'resolve_playback_source',lambda _:PlaybackSelection(a,(a,b)))
    payload=dict(selected_source_identity=b.identity,queue_entry_id=s.active.queue_entry_id)
    plan=module.prepare_request('/unused',s.sources[0].identity.provider_id,payload,lookup=lambda *a:s.track)
    expected=a if eligibility==PlaybackEligibility.INELIGIBLE else b
    assert plan.code==PreparationCode.CANONICAL and plan.selection.selected.identity==expected.identity
    assert [c.position for c in plan.selection.ranked]==[0,1]
    plan=module.prepare_request('/unused',s.sources[0].identity.provider_id,{},lookup=lambda *a:s.track)
    assert plan.selection.selected.identity==a.identity # no global preference cache.


def test_close_queues_cancel_before_future_arm_can_commit(setup):
    s=setup;c=s.controller;c.request(s.player.snapshot,s.candidates[1]);c.observe(s.player.snapshot)
    s.player.snapshot=replace_snap(s.player.snapshot,state='Ready');c.observe(s.player.snapshot)
    assert s.player.calls[-1]=='arm'
    c.close();assert s.player.calls[-1]=='cancel'
    c.observe(s.player.snapshot)
    assert c.active==s.active and 'commit' not in s.player.calls


def test_old_owner_request_id_cannot_authorize_new_owner_resolution(setup):
    s=setup;first=s.controller.request(s.player.snapshot,s.candidates[4]);s.controller.close()
    second=SourceShiftController(s.player,s.store,lambda q,c:True,native=NS(PreparationRequest=lambda *a,**kw:(a,kw)))
    second.bind(s.player.snapshot,s.active,original_requested_source=s.sources[0].identity);second.observe(s.player.snapshot)
    current=second.request(s.player.snapshot,s.candidates[4]);assert first!=current
    transport=RefreshedPlaybackSource(s.sources[4],'https://owned.invalid/a')
    for _ in range(10000):assert not second.resolved(first,transport)
    assert second.resolved(current,transport)


def test_gui_readonly_store_closes_every_connection_without_gc(setup,monkeypatch):
    import gc,sqlite3
    from pathlib import Path
    from ui.source_shift import _ReadStore
    s=setup;counts={'opened':0,'closed':0};connect=sqlite3.connect
    class Tracked(sqlite3.Connection):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs);counts['opened']+=1;self._test_closed=False
        def close(self):
            if not self._test_closed:counts['closed']+=1;self._test_closed=True
            return super().close()
    monkeypatch.setattr(sqlite3,'connect',lambda *a,**kw:connect(*a,factory=Tracked,**kw))
    reader=_ReadStore(s.store.db_path);baseline=len(list(Path('/proc/self/fd').iterdir()))
    enabled=gc.isenabled();gc.disable()
    try:
        for _ in range(1000):
            assert reader.get(s.track.canonical_id)==s.track
            assert reader.unsafe_sources(s.track)==frozenset()
        assert counts=={'opened':2000,'closed':2000}
        assert len(list(Path('/proc/self/fd').iterdir()))<=baseline+1
    finally:
        if enabled:gc.enable()


def test_obsolete_failed_submission_does_not_overwrite_latest_selection(setup):
    s=setup;c=s.controller;normal=s.player.try_prepare_local;calls=0
    def submit(*args):
        nonlocal calls
        calls+=1
        return Receipt(None,'PreparedResourceBudgetExceeded') if calls==1 else normal(*args)
    s.player.try_prepare_local=submit
    c.request(s.player.snapshot,s.candidates[1]);c.request(s.player.snapshot,s.candidates[2])
    for _ in range(3):c.observe(s.player.snapshot)
    drive_ready(s)
    assert c.active.source==s.sources[2] and c.error_code is None


def test_fresh_source_resolution_preserves_format_policy_and_skips_disk_cache(monkeypatch):
    import services.streamer as module
    import yt_dlp
    captured=[]
    class Owned:
        def __init__(self,opts):captured.append(opts)
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def extract_info(self,*args,**kwargs):
            return dict(id='owned',url='https://owned.invalid/a',extractor='youtube',format_id='140',ext='m4a',acodec='mp4a.40.2',asr=48000,audio_channels=2)
    monkeypatch.setattr(yt_dlp,'YoutubeDL',Owned)
    monkeypatch.setattr(module,'_get_cached_audio_path',lambda _:pytest.fail('Source Shift must resolve a fresh remote transport'))
    info=module.resolve_playable_stream('https://www.youtube.com/watch?v=owned',fresh=True)
    assert info.remote_source.identity==ProviderIdentity(Provider.YOUTUBE,'owned')
    assert captured[0]['format']=='bestaudio[ext=m4a]/140/bestaudio'
