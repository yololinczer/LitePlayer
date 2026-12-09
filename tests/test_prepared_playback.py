"""AE3 internal preparation authority uses STAB2 mappings, never creates them."""
from dataclasses import replace
from types import SimpleNamespace as NS
from uuid import uuid4
import pytest

from audio.prepared_playback import HandoffSelection, PreparedPlaybackController, PreparedPlaybackError
from core.canonical_store import CanonicalTrackStore
from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.playback_orchestration import PreparedPlayback, PreparationCode
from core.playback_source_resolver import CandidateEvaluation, PlaybackEligibility, PlaybackSelection
from services.playback_source_refresh import LogicalPlaybackSource, RefreshedPlaybackSource


def context(store, provider=Provider.LOCAL):
    identity = ProviderIdentity(provider, f'/owned/{uuid4()}.m4a' if provider == Provider.LOCAL else str(uuid4()))
    track = CanonicalTrack(str(uuid4()), 'Owned', provider_identities=(identity,))
    store.create(track)
    candidate = CandidateEvaluation(identity, PlaybackEligibility.ELIGIBLE, 0, ())
    selection = PlaybackSelection(candidate, (candidate,))
    playback = PreparedPlayback(track, selection, PreparationCode.CANONICAL)
    return HandoffSelection(playback, str(uuid4()), LogicalPlaybackSource(identity, 'aac-owned'), b'x'*32)


def snapshot(item, *, source_id=4, plan_id=8, state='Ready'):
    a = NS(**dict(zip(('canonical_id', 'queue_entry_id', 'selected_source', 'representation'), item.native_identity)))
    return NS(generation=1, preparation=NS(active=a, source_id=source_id, plan_id=plan_id, state=state))


class Receipt:
    def __init__(self, snapshot, error=None):
        self.value = NS(snapshot=snapshot, error_code=error)
    def poll(self):
        return self.value


class Player:
    def __init__(self):
        self.calls = []
        self.result = None
    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return self.result
        return call


@pytest.fixture
def setup(tmp_path):
    store = CanonicalTrackStore(tmp_path/'owned.sqlite')
    active = context(store)
    player = Player()
    membership = {active.queue_entry_id: active.playback.track.canonical_id}
    controller = PreparedPlaybackController(player, store, lambda q, c: membership.get(q) == c,
        native=NS(PreparationRequest=lambda *a, **k: (a, k)), clock=lambda: 100)
    controller.bind_active(snapshot(active), active)
    return store, active, player, membership, controller


def prepare(setup, target=None, transport=None):
    store, active, player, membership, controller = setup
    target = active if target is None else target
    membership[target.queue_entry_id] = target.playback.track.canonical_id
    player.result = Receipt(snapshot(active))
    receipt = controller.prepare(snapshot(active), target,
        mode='continuation' if target == active else 'successor', target_frame=96000 if target == active else 0,
        transport=transport)
    assert controller.acknowledge_preparation(receipt)
    return receipt


def test_explicit_commit_and_successor_observation(setup):
    store, active, player, membership, controller = setup
    target = context(store)
    prepare(setup, target)
    assert not any(name == 'try_commit_handoff' for name, *_ in player.calls)
    controller.commit(snapshot(active))
    assert player.calls[-1][0] == 'try_commit_handoff'
    assert controller.observe_committed(snapshot(target, state='Committed'))
    assert not controller.observe_committed(snapshot(target, state='Committed'))


@pytest.mark.parametrize('mutation', ['metadata', 'detach', 'queue', 'queue_reinsert'])
def test_stab2_authority_invalidates_prepared_commit(setup, mutation):
    store, active, player, membership, controller = setup
    prepare(setup)
    if mutation == 'metadata':
        store.update_metadata(active.playback.track.canonical_id, title='Corrected')
    elif mutation == 'detach':
        # A stale prepared snapshot must also fail after external storage repair.
        import sqlite3
        with sqlite3.connect(store.db_path) as connection:
            connection.execute('DELETE FROM provider_identities WHERE canonical_id=?',
                               (active.playback.track.canonical_id,))
    else:
        membership.pop(active.queue_entry_id)
        if mutation == 'queue_reinsert':
            membership[str(uuid4())] = active.playback.track.canonical_id
    with pytest.raises(PreparedPlaybackError):
        controller.commit(snapshot(active))
    assert player.calls[-1][0] == 'try_cancel_prepared'
    assert not any(name == 'try_commit_handoff' for name, *_ in player.calls)


@pytest.mark.parametrize('changed', ['canonical', 'queue', 'representation'])
def test_continuation_never_guesses_exact_identity(setup, changed):
    store, active, player, membership, controller = setup
    candidate = context(store) if changed == 'canonical' else replace(active,
        **({'queue_entry_id': str(uuid4())} if changed == 'queue' else {'exact_representation': b'z'*32}))
    membership[candidate.queue_entry_id] = candidate.playback.track.canonical_id
    with pytest.raises(PreparedPlaybackError, match='ContinuationAuthorityMismatch'):
        controller.prepare(snapshot(active), candidate, mode='continuation', target_frame=96000)


def test_old_receipt_cannot_authorize_superseding_prepare(setup):
    store, active, player, membership, controller = setup
    old = prepare(setup)
    player.result = Receipt(snapshot(active, source_id=5))
    new = controller.prepare(snapshot(active), active, mode='continuation', target_frame=96000)
    with pytest.raises(PreparedPlaybackError, match='StalePreparationReceipt'):
        controller.acknowledge_preparation(old)
    assert controller.acknowledge_preparation(new)
    with pytest.raises(PreparedPlaybackError, match='NoPendingHandoff'):
        controller.commit(snapshot(active, source_id=4))


def test_rejected_submission_does_not_bless_preexisting_plan(setup):
    _, active, player, _, controller = setup
    player.result = Receipt(snapshot(active), 'PreparedInvalidSource')
    receipt = controller.prepare(snapshot(active), active, mode='continuation', target_frame=96000)
    with pytest.raises(PreparedPlaybackError, match='PreparedInvalidSource'):
        controller.acknowledge_preparation(receipt)
    with pytest.raises(PreparedPlaybackError, match='NoPendingHandoff'):
        controller.commit(snapshot(active))


def test_remote_expiry_cannot_commit_and_transport_is_not_persisted(setup):
    store, active, player, membership, controller = setup
    candidate = context(store, Provider.YTMUSIC)
    transport = RefreshedPlaybackSource(candidate.source, 'https://owned.invalid/a?secret=x', expires_at=101)
    prepare(setup, candidate, transport)
    assert 'secret' not in repr(transport)
    controller._clock = lambda: 102
    with pytest.raises(PreparedPlaybackError, match='PreparedUrlExpired'):
        controller.commit(snapshot(active))
    assert [name for name, *_ in player.calls][-2:] == ['try_expire_prepared', 'try_cancel_prepared']
    assert 'secret' not in repr(store.get(candidate.playback.track.canonical_id))


def test_unknown_mapping_is_not_created_by_foundation(setup):
    store, active, _, _, _ = setup
    selected = replace(active.source, identity=ProviderIdentity(Provider.YTMUSIC, 'unmapped'))
    with pytest.raises(PreparedPlaybackError, match='SelectedMappingMismatch'):
        replace(active, source=selected)
    assert store.get_by_provider_identity(selected.identity) is None
