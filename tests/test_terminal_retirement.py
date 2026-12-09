"""Joined Native retirement resolves terminal lifecycle without invented handoff facts."""
from test_gapless_authority import authority, prepare, armed, Receipt
from core.gapless import TransitionOwner
from audio.gapless import GaplessState
from types import SimpleNamespace as NS
import pytest

@pytest.mark.parametrize('stage', ['none','preparing','ready','armed','commit_pending'])
@pytest.mark.parametrize('command', ['close','stop','next'])
def test_terminal_missing_observation(authority, stage, command):
    a=authority
    if stage!='none': prepare(a)
    if stage=='ready': a.p.ready()
    if stage in ('armed','commit_pending'): armed(a)
    a.p.hold_revoke=True
    current=a.q.get_current().queue_entry_id
    ran=[]
    pending=a.c.mutate(lambda: ran.append(command), terminal=command!='next')
    a.c.retire(a.p, None)
    assert not a.c.holds_authority
    assert a.c.pending_mutations==0
    if stage!='none':
        assert pending.done
        assert (pending.error is None)==(command!='next')
        assert ran==([command] if command!='next' else [])
    assert a.q.get_current().queue_entry_id==current
    assert a.c.adoptions==0
    a.c.retire(a.p,None)
    a.c.observe(a.p.s)
    assert a.q.get_current().queue_entry_id==current


def test_commit_before_retirement_adopted_once(authority):
    a=authority;prepare(a);armed(a)
    assert a.p.accept_terminal()
    a.c.retire(a.p,a.p.s)
    assert a.c.adoptions==1
    assert a.q.get_current().queue_entry_id==a.entries[1].queue_entry_id
    a.c.retire(a.p,a.p.s);a.c.observe(a.p.s)
    assert a.c.adoptions==1


def test_wrong_host_cannot_release_gate(authority):
    a=authority;prepare(a);armed(a)
    assert not a.c.retire(object(),None)
    assert a.c.holds_authority


def test_unknown_late_commit_cannot_change_queue(authority):
    a=authority;prepare(a);armed(a)
    a.c.retire(a.p,None)
    assert a.p.accept_terminal()
    a.c.observe(a.p.s)
    assert a.c.adoptions==0
    assert a.q.get_current().queue_entry_id==a.entries[0].queue_entry_id
    result=a.c.mutate(lambda:a.q.next_track())
    assert result.done and result.error is not None

from test_gapless_ui import product, arm, production_window
from unittest.mock import patch

@pytest.mark.parametrize('when', ['before','after'])
def test_full_product_close_terminal_delivery(product, when):
    a=product;arm(a);a.p.hold_revoke=True
    a.w._engine.native_retired.emit(object(),None)
    assert a.c.holds_authority
    if when=='before':
        pending=a.w._cleanup_and_quit()
        assert not pending.done
        assert not a.w._shutdown_started
    # Signal is independent of media observation; no c.observe invocation.
    a.b._shared.pop('player',None)
    a.b._retired=True
    a.b.snapshot=None
    a.w._engine.native_retired.emit(a.p,None)
    if when=='after': a.w._cleanup_and_quit()
    assert a.w._shutdown_started
    assert not a.c.holds_authority
    assert a.c.adoptions==0
    assert a.w._playlist.get_current() is a.entries[0]
    a.w._cleanup_and_quit()
    a.w._engine.native_retired.emit(a.p,None)
    assert a.c.adoptions==0


def test_full_product_stop_and_next_unknown(product):
    a=product;arm(a);a.p.hold_revoke=True
    a.b._shared.pop('player',None);a.b._retired=True;a.b.snapshot=None
    a.w._engine.native_retired.emit(a.p,None)
    current=a.w._playlist.get_current().queue_entry_id
    result=a.w.play_next_track()
    assert result.done and result.error is not None
    assert a.w._playlist.get_current().queue_entry_id==current
    a.w._command_stop()
    assert a.c.pending_mutations==0
    assert a.c.adoptions==0

def test_existing_product_close_after_host_retirement(product):
    a=product;arm(a);a.p.hold_revoke=True
    # Fixture injects a backend; reproduce AudioEngine's production wiring.
    a.w._engine._native_legacy_pending=None
    a.b.retired.connect(a.w._engine._on_native_retired)
    delivery=getattr(a.b,'terminal_retirement',None)
    if delivery is not None:
        delivery.connect(a.w._engine.native_retired.emit)
    pending=a.w._cleanup_and_quit()
    assert not pending.done
    a.b._shared.pop('player',None)
    a.b._opened(a.b._token,dict(kind='retired',player=a.p,snapshot=None,terminal_failure='PipeWireServerLost'))
    assert a.b._retired
    assert a.w._shutdown_started, 'joined Native host left product Close gated'
    assert pending.done and pending.error is None

@pytest.mark.parametrize('field', ['old_generation','old_media_epoch','old_source_revision','prepared_source_id','handoff_plan_id','from_queue_entry_id','to_queue_entry_id'])
def test_retired_commit_identity_mismatch_is_unknown(authority, field):
    a=authority;prepare(a);armed(a);assert a.p.accept_terminal()
    fact=a.p.s.preparation.successor
    original=getattr(fact,field)
    setattr(fact,field,bytes(16) if isinstance(original,bytes) else original+100)
    closed=[];a.p.hold_revoke=True
    pending=a.c.mutate(lambda:closed.append(True),terminal=True)
    a.c.retire(a.p,a.p.s)
    assert closed==[True] and pending.done
    assert a.c.adoptions==0
    assert a.c.terminal_outcome=='Unknown'
    assert a.c.terminal_reconciliation_error=='SuccessorCommitFactMismatch'
    assert a.q.get_current().queue_entry_id==a.entries[0].queue_entry_id


def test_missing_commit_receipt_resolves_terminal_command(authority):
    a=authority;prepare(a)
    native_commit=a.p.try_commit_handoff
    def missing_receipt(plan):
        native_commit(plan)
        return Receipt()
    a.p.try_commit_handoff=missing_receipt
    armed(a)
    assert a.c._receipt is not None
    closed=[]
    pending=a.c.mutate(lambda:closed.append(True),terminal=True)
    a.c.retire(a.p,None)
    assert closed==[True] and pending.done
    assert a.c.terminal_command_outcome['outcome']=='UnresolvedRequiresReconciliation'
    assert a.c.adoptions==0


def test_pending_next_is_resolved_unknown_while_close_executes(authority):
    a=authority;prepare(a);armed(a);a.p.hold_revoke=True
    advanced=[];closed=[]
    next_op=a.c.transition(1,TransitionOwner.NEXT,lambda:advanced.append(True))
    close_op=a.c.mutate(lambda:closed.append(True),terminal=True)
    a.c.retire(a.p,None)
    assert next_op.done and next_op.error is not None
    assert close_op.done and close_op.error is None
    assert not advanced and closed==[True]
    assert a.c.adoptions==0


def test_no_rearm_after_retirement(authority):
    from core.gapless import GaplessAuthorityError
    a=authority;prepare(a);armed(a);a.c.retire(a.p,None)
    with pytest.raises(GaplessAuthorityError): a.c.bind(a.p.s,a.sources[0])
    with pytest.raises(GaplessAuthorityError): a.c.prepare(a.p.s,a.sources[1])
    assert a.c.state==GaplessState.RETIRED_UNKNOWN


def test_revoke_wins_before_retirement_is_preserved(authority):
    a=authority;prepare(a);armed(a)
    pending=a.c.mutate(lambda:True)
    for _ in range(4):a.c.observe(a.p.s)
    assert pending.done and a.c.state==GaplessState.REVOKED
    a.c.retire(a.p,None)
    assert a.c.adoptions==0 and a.c.terminal_outcome=='NoSuccessor'


def test_commit_receipt_before_observation_is_preserved(authority):
    from test_gapless_authority import Receipt
    a=authority;prepare(a);armed(a);assert a.p.accept_terminal()
    a.c._receipt=('commit',Receipt(a.p.s))
    a.c.retire(a.p,None)
    assert a.c.terminal_outcome=='ConfirmedCommit'
    assert a.c.adoptions==1
    assert a.q.get_current().queue_entry_id==a.entries[1].queue_entry_id


def test_full_product_commit_at_retirement_preserves_terminal_backend(product):
    from audio.engine import PlaybackState
    a=product;arm(a);assert a.p.accept_terminal()
    a.w._engine._state=PlaybackState.STOPPED
    a.w._engine._source_error_reported=True
    a.w._engine._active_failure_reported=True
    a.w._set_terminal_playback_error('PipeWireServerLost',backend=True)
    failure=a.w._terminal_playback_error
    a.b.terminal_retirement.connect(a.w._engine.native_retired.emit)
    a.b._shared.pop('player',None)
    a.b._opened(a.b._token,dict(kind='retired',player=a.p,snapshot=a.p.s,terminal_failure='PipeWireServerLost'))
    assert a.c.adoptions==1
    assert a.w._playlist.get_current() is a.entries[1]
    assert a.w._playing_queue_entry is a.entries[1]
    assert a.b.snapshot is None and a.b._retired
    assert not a.b.has_runtime
    assert a.w._engine._transport_stopped
    assert a.w._engine._source_error_reported
    assert a.w._terminal_playback_error['message']==failure['message']
    assert a.w._terminal_playback_error['request_id']==a.w._play_request_id
    a.w._gapless.observe(a.p.s)
    assert a.c.adoptions==1 and a.b.snapshot is None


def test_ready_replacement_then_close_revokes_old_authority(authority):
    a=authority;prepare(a);a.p.ready();a.c.observe(a.p.s)
    assert a.c.state==GaplessState.READY
    a.p.hold_revoke=True
    opened=[];closed=[]
    replacement=a.c.mutate(lambda:opened.append('replacement'))
    closing=a.c.mutate(lambda:closed.append(True),terminal=True)
    a.c.observe(a.p.s)
    a.p.ack_revoke();a.c.observe(a.p.s)
    assert replacement.done and closing.done
    assert opened==['replacement'] and closed==[True]
    assert not a.c.holds_authority and a.c.authority is None
    assert a.c.adoptions==0 and not a.p.accept_terminal()


def test_reorder_after_commit_then_close_retains_accepted_occurrence(authority):
    a=authority;prepare(a);armed(a);assert a.p.accept_terminal()
    a.p.hold_revoke=True
    moved=a.q.move(1,2)
    closed=[];closing=a.c.mutate(lambda:closed.append(True),terminal=True)
    a.c.retire(a.p,a.p.s)
    assert moved.done and closing.done and closed==[True]
    assert a.q.get_current().queue_entry_id==a.entries[1].queue_entry_id
    assert a.c.adoptions==1
