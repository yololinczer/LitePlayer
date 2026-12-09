"""Deterministic queue/control ordering; audio continuity is outside this phase."""
from copy import deepcopy
from types import SimpleNamespace as NS
from uuid import UUID
from unittest.mock import patch
import random

import pytest

from audio.gapless import GaplessController, GaplessState, PendingQueueMutation
from audio.prepared_playback import PreparedPlaybackError
from core.gapless import GaplessAuthorityError, TransitionOwner
from core.canonical_store import CanonicalTrackStore
from ui.main_window import PlaylistManager, TrackMetadata, REPEAT_ALL, REPEAT_ONE
from test_prepared_playback import context


class Receipt:
    def __init__(self, snapshot=None, error=None):
        self.result = None if snapshot is None and error is None else NS(
            snapshot=deepcopy(snapshot), error_code=error)

    def poll(self):
        return self.result


def identity(selection, generation=1):
    return NS(**dict(zip(('canonical_id', 'queue_entry_id', 'selected_source', 'representation'),
                         selection.native_identity)), generation=generation, media_epoch=generation,
              source_revision=1)


class ScheduledNative:
    """Test-only control scheduler. Revoke request and effective ack are distinct."""
    def __init__(self, active):
        self.s = NS(generation=1, state='Playing', execution='Running',
            preparation=NS(active=identity(active), source_id=None, plan_id=None,
                           state='Empty', successor=None, media_actors=1, inspectors=0,
                           commit_requested=False, committed=0))
        self.calls = []
        self.request = None
        self.next_id = 0
        self.hold_revoke = False
        self.revoke_receipt = None
        self.preparation_error = None
        self.high_watermark = 0

    def try_bind_handoff_identity(self, *args):
        self.calls.append('bind')
        return Receipt(self.s)

    def try_prepare_local(self, path, request):
        self.calls.append('prepare')
        if self.preparation_error:
            return Receipt(error=self.preparation_error)
        assert request.authority_id > self.high_watermark
        self.high_watermark = request.authority_id
        self.request = request
        self.next_id += 1
        p = self.s.preparation
        p.state, p.source_id, p.plan_id = 'Preparing', self.next_id, None
        p.media_actors, p.commit_requested = 2, False
        p.successor = NS(authority_id=request.authority_id, state='Granted',
            prepared_source_id=p.source_id, handoff_plan_id=None,
            from_queue_entry_id=request.expected.queue_entry_id,
            to_queue_entry_id=request.ids[1], old_generation=self.s.generation,
            old_media_epoch=p.active.media_epoch, old_source_revision=1, new_generation=None)
        return Receipt(self.s)

    def ready(self):
        self.s.preparation.state = 'Ready'

    def try_arm_handoff(self, source_id):
        self.calls.append('arm')
        p = self.s.preparation
        assert p.successor.state == 'Granted' and p.source_id == source_id
        p.state, p.plan_id = 'Armed', self.next_id * 2
        p.successor.handoff_plan_id = p.plan_id
        return Receipt(self.s)

    def try_commit_handoff(self, plan_id):
        self.calls.append('commit_request')
        p = self.s.preparation
        if p.successor.state != 'Granted' or plan_id != p.plan_id:
            return Receipt(error='StaleHandoffPlan')
        p.commit_requested = True
        return Receipt(self.s)

    def accept_terminal(self):
        p = self.s.preparation
        if not p.commit_requested or p.successor.state != 'Granted':
            return False
        self.calls.append('native_terminal_acceptance')
        self.s.generation += 1
        p.active = NS(**dict(zip(('canonical_id', 'queue_entry_id', 'selected_source', 'representation'),
                                self.request.ids)), generation=self.s.generation,
                      media_epoch=self.s.generation, source_revision=1)
        p.state = p.successor.state = 'Committed'
        p.successor.new_generation = self.s.generation
        p.committed += 1
        return True

    def try_revoke_successor(self, authority_id):
        self.calls.append('revoke_request')
        if self.s.preparation.successor.authority_id != authority_id:
            return Receipt(error='StalePreparedSource')
        self.revoke_receipt = Receipt()
        if not self.hold_revoke:
            self.ack_revoke()
        return self.revoke_receipt

    def ack_revoke(self):
        p = self.s.preparation
        if p.successor.state != 'Committed':
            p.successor.state, p.state, p.media_actors = 'Revoked', 'Cancelled', 1
            p.commit_requested = False
        self.calls.append('revoke_ack')
        self.revoke_receipt.result = NS(snapshot=deepcopy(self.s), error_code=None)

    def try_stop(self):
        self.calls.append('stop')
        return Receipt(self.s)

    def try_cancel_prepared(self, source_id):
        self.calls.append('cancel')
        return Receipt(self.s)


def request(expected, *ids, successor_authority_id=None, **kwargs):
    return NS(expected=expected, ids=ids, authority_id=successor_authority_id)


@pytest.fixture
def authority(qapp, tmp_path):
    store = CanonicalTrackStore(tmp_path / 'store.sqlite')
    sources = tuple(context(store) for _ in range(4))
    entries = [TrackMetadata(chr(65+i), 'Owned', '', s.source.identity.provider_id, '',
        canonical_id=s.playback.track.canonical_id, queue_entry_id=s.queue_entry_id)
        for i, s in enumerate(sources)]
    queue = PlaylistManager()
    queue.set_tracks(entries)
    player = ScheduledNative(sources[0])
    adopted = []
    controller = GaplessController(player, store, queue,
        native=NS(PreparationRequest=request), adopted=lambda *args: adopted.append(args))
    controller.bind(player.s, sources[0])
    controller.observe(player.s)
    return NS(store=store, sources=sources, entries=entries, q=queue, p=player,
              c=controller, adopted=adopted)


def prepare(a, target=1):
    result = a.c.prepare(a.p.s, a.sources[target])
    a.c.observe(a.p.s)
    return result


def armed(a):
    a.p.ready()
    for _ in range(4):
        a.c.observe(a.p.s)
    assert a.p.s.preparation.commit_requested


@pytest.mark.parametrize('stage', ['preparing', 'ready', 'armed', 'commit_request'])
@pytest.mark.parametrize('edit', ['play_next', 'reorder', 'remove', 'batch', 'clear', 'remove_current'])
def test_revoke_before_publish_at_every_stage(authority, stage, edit):
    a = authority
    grant = prepare(a)
    if stage == 'ready':
        a.p.ready()
    elif stage in ('armed', 'commit_request'):
        a.p.ready(); a.c.observe(a.p.s)
        if stage == 'commit_request':
            for _ in range(4): a.c.observe(a.p.s)
    a.p.hold_revoke = True
    before = a.q.snapshot_factual_successor()
    operation = {'play_next': lambda: a.q.insert_next(a.entries[2]),
                 'reorder': lambda: a.q.move(1, 2),
                 'remove': lambda: a.q.remove_at(1),
                 'batch': lambda: a.q.insert_next_batch([a.entries[2], a.entries[3]]),
                 'clear': lambda: a.q.clear_upcoming(shuffle=False),
                 'remove_current': lambda: a.q.remove_at(0)}[edit]
    pending = operation()
    assert isinstance(pending, PendingQueueMutation) and not pending.done
    assert a.q.snapshot_factual_successor() == before
    for _ in range(4): a.c.observe(a.p.s)
    assert a.q.snapshot_factual_successor() == before
    a.p.ack_revoke()
    a.c.observe(a.p.s)
    assert pending.done and pending.error is None
    assert a.p.s.preparation.successor.state == 'Revoked'
    assert not a.p.accept_terminal()
    assert a.p.s.preparation.committed == 0
    assert a.c.adoptions == 0
    assert a.q.snapshot_factual_successor() != before
    if edit in ('play_next', 'reorder', 'batch'):
        assert any(row.queue_entry_id == grant.queue.to_queue_entry_id for row in a.q.items)
        assert a.q.snapshot_factual_successor().to_queue_entry_id == a.entries[2].queue_entry_id


def test_commit_before_observation_wins_and_edit_reevaluates_against_b(authority):
    a = authority; prepare(a); armed(a)
    assert a.p.accept_terminal()
    # UI still sees A and requests Play Next(C). Native commit precedes revoke.
    assert a.q.get_current() is a.entries[0]
    pending = a.q.insert_next(a.entries[2])
    assert not pending.done and a.q.get_current() is a.entries[0]
    for _ in range(5): a.c.observe(a.p.s)
    assert pending.done
    assert a.q.get_current() is a.entries[1]
    assert a.q.snapshot_factual_successor().to_queue_entry_id == a.entries[2].queue_entry_id
    assert a.c.adoptions == len(a.adopted) == 1


def test_terminal_during_pending_revoke_commit_wins_or_revoke_wins(authority):
    a = authority; prepare(a); armed(a)
    a.p.hold_revoke = True
    pending = a.q.move(1, 2)
    assert not pending.done
    assert a.p.accept_terminal() # Native had not made revocation effective yet.
    a.p.ack_revoke()
    for _ in range(3): a.c.observe(a.p.s)
    assert a.q.get_current() is a.entries[1]
    assert a.c.adoptions == 1 and pending.done


@pytest.mark.parametrize('winner', ['native', 'next', 'ordinary', 'play'])
def test_logical_exit_has_one_owner(authority, winner):
    a = authority; prepare(a); armed(a)
    ordinary = []
    if winner == 'native':
        a.p.accept_terminal()
    owner = {'native': TransitionOwner.NEXT, 'next': TransitionOwner.NEXT,
             'ordinary': TransitionOwner.COMPLETION, 'play': TransitionOwner.PLAY}[winner]
    a.c.transition(1, owner, lambda: ordinary.append('ordinary'))
    for _ in range(5): a.c.observe(a.p.s)
    assert a.c.adoptions + len(ordinary) == 1
    assert a.c.exits.transitions == 1
    a.c.transition(1, TransitionOwner.COMPLETION, lambda: ordinary.append('duplicate'))
    assert 'duplicate' not in ordinary


def test_ten_thousand_duplicate_reordered_events_and_stale_facts(authority):
    a = authority; prepare(a); armed(a)
    stale = deepcopy(a.p.s)
    a.p.accept_terminal(); committed = deepcopy(a.p.s)
    ordinary = []
    # Historical Ended delivered first must wait for native arbitration.
    a.c.transition(1, TransitionOwner.COMPLETION, lambda: ordinary.append(1))
    for _ in range(3): a.c.observe(committed)
    for i in range(10000):
        for event in (committed, stale) if i % 2 else (stale, committed):
            a.c.observe(event)
        a.c.transition(1, TransitionOwner.COMPLETION, lambda: ordinary.append(1))
    assert a.c.adoptions == len(a.adopted) == 1
    assert a.q.get_current() is a.entries[1] and not ordinary


def test_stale_commit_fact_cannot_move_a_new_queue_occurrence(authority):
    a = authority; prepare(a); armed(a)
    a.p.accept_terminal(); fact = deepcopy(a.p.s)
    a.c.observe(fact)
    a.q.set_tracks([a.entries[3]])
    for _ in range(10000): a.c.observe(fact)
    assert a.q.get_current() is a.entries[3]
    assert a.c.adoptions == 1


def test_three_thousand_prepare_mutate_revoke_cycles(authority):
    a = authority
    ids = set()
    for i in range(3000):
        target = 1 if i % 2 == 0 else 2
        factual = a.q.snapshot_factual_successor()
        assert factual.to_queue_entry_id == a.entries[target].queue_entry_id
        grant = prepare(a, target)
        ids.add(grant.authority_id)
        pending = a.q.insert_next(a.entries[2 if target == 1 else 1])
        for _ in range(3): a.c.observe(a.p.s)
        assert pending.done and a.c.state == GaplessState.REVOKED
        assert not a.p.accept_terminal()
    assert len(ids) == 3000 and a.p.s.preparation.committed == 0


def test_conservative_irrelevant_edit_revokes_without_wrong_commit(authority):
    a = authority; prepare(a); armed(a)
    pending = a.q.remove_at(3)
    for _ in range(3): a.c.observe(a.p.s)
    assert pending.done and not a.p.accept_terminal()
    assert a.q.snapshot_factual_successor().to_queue_entry_id == a.entries[1].queue_entry_id


def test_multiple_pending_keyword_row_edits_bind_occurrences_not_old_indices(authority):
    a = authority; prepare(a); armed(a); a.p.hold_revoke = True
    first = a.q.insert_next(a.entries[2])
    second = a.q.remove_at(index=1) # B in the still-published A B C D view.
    a.p.ack_revoke()
    for _ in range(3): a.c.observe(a.p.s)
    assert first.done and second.done
    assert [item.title for item in a.q.items] == ['A', 'C', 'D']
    assert a.q.snapshot_factual_successor().to_queue_entry_id == a.entries[2].queue_entry_id


def test_shuffle_abstains_and_uses_only_materialized_order(authority):
    a = authority
    a.q.set_traversal_policy(shuffle=True, repeat=REPEAT_ALL)
    with patch('ui.main_window.random.shuffle') as rng:
        assert a.q.snapshot_factual_successor() is None
        rng.assert_not_called()
    with patch('ui.main_window.random.shuffle', random.Random(7).shuffle):
        a.q.traversal(shuffle=True)
    before = a.q.session_snapshot()
    with patch('ui.main_window.random.shuffle') as rng:
        snapshot = a.q.snapshot_factual_successor()
        assert snapshot is not None
        rng.assert_not_called()
    assert a.q.session_snapshot() == before
    a.q.insert_next(a.entries[2])
    assert a.q.snapshot_factual_successor().to_queue_entry_id == a.entries[2].queue_entry_id


def test_repeat_one_abstains_and_repeat_all_wraps_occurrence(authority):
    a = authority
    a.q.set_traversal_policy(shuffle=False, repeat=REPEAT_ONE)
    assert a.q.snapshot_factual_successor() is None
    a.q.set_traversal_policy(shuffle=False, repeat=REPEAT_ALL)
    a.q.play_at_index(3)
    snapshot = a.q.snapshot_factual_successor()
    assert snapshot.from_queue_entry_id == a.entries[3].queue_entry_id
    assert snapshot.to_queue_entry_id == a.entries[0].queue_entry_id


def test_ready_or_armed_never_adopts_and_bad_fact_is_fatal(authority):
    a = authority; prepare(a); armed(a)
    assert a.c.adoptions == 0 and a.q.get_current() is a.entries[0]
    with pytest.raises(GaplessAuthorityError, match='NativeSuccessorCommitRequired'):
        a.q.adopt_successor(a.c.authority)
    a.p.accept_terminal()
    a.p.s.preparation.successor.to_queue_entry_id = UUID(a.entries[2].queue_entry_id).bytes
    with pytest.raises(GaplessAuthorityError, match='SuccessorCommitFactMismatch'):
        a.c.observe(a.p.s)
    assert a.c.state == GaplessState.FAILED and 'stop' in a.p.calls
    assert a.q.get_current() is a.entries[0]


def test_preparation_rejection_is_not_active_playback_failure(authority):
    a = authority
    a.p.preparation_error = 'PreparedResourceBudgetExceeded'
    a.c.prepare(a.p.s, a.sources[1])
    a.c.observe(a.p.s)
    assert a.c.state == GaplessState.MISSED
    assert 'stop' not in a.p.calls and a.q.get_current() is a.entries[0]


def test_expired_transport_or_mapping_before_commit_only_revokes_b(authority):
    a = authority; prepare(a)
    a.p.ready(); a.c.observe(a.p.s)
    with patch.object(a.c.adapter, 'commit', side_effect=PreparedPlaybackError('PreparedUrlExpired')):
        a.c.observe(a.p.s)
    for _ in range(3): a.c.observe(a.p.s)
    assert a.c.state == GaplessState.REVOKED
    assert 'stop' not in a.p.calls and a.q.get_current() is a.entries[0]


def test_native_recovery_rejecting_arm_does_not_fail_a(authority):
    a = authority; prepare(a); a.p.ready()
    with patch.object(a.p, 'try_arm_handoff', return_value=Receipt(error='StalePreparedSource')):
        a.c.observe(a.p.s)
        a.c.observe(a.p.s)
    for _ in range(3): a.c.observe(a.p.s)
    assert a.c.state == GaplessState.REVOKED and 'stop' not in a.p.calls
