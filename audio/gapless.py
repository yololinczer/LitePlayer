"""Queue/native successor authority owner. No resolver, audio clock or PCM code."""
from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
import time
from uuid import UUID

from audio.prepared_playback import PreparedPlaybackController, PreparedPlaybackError
from audio.gapless_policy import (GaplessEligible, GaplessIneligibility, preparation_reason,
                                  committed_successor_terminal)
from core.gapless import (GaplessAuthorityError, GaplessSuccessorAuthority,
                          LogicalTrackTransitionOwner, TransitionOwner)


class GaplessState(str, Enum):
    IDLE = 'Idle'
    SNAPSHOT = 'SuccessorSnapshot'
    PREPARING = 'Preparing'
    READY = 'Ready'
    ARMED = 'Armed'
    COMMITTED = 'Committed'
    ADOPTED = 'Adopted'
    REVOKING = 'Revoking'
    REVOKED = 'Revoked'
    CANCELLED = 'Cancelled'
    MISSED = 'Missed'
    FAILED = 'ConsistencyError'
    RETIRED_UNKNOWN = 'RetiredUnknownOutcome'


@dataclass(slots=True)
class PendingQueueMutation:
    """Not published until done. Result is delivered on the serialized owner."""
    done: bool = False
    result: object = None
    error: Exception | None = None
    terminal: bool = False

    def __bool__(self):
        return self.done and self.error is None and bool(self.result)


def _identity(active):
    return tuple(bytes(getattr(active, k)) for k in
                 ('canonical_id', 'queue_entry_id', 'selected_source', 'representation'))


class GaplessController:
    """One grant, one native receipt, a bounded queue of unpublished mutations.

    Native output/control owns the revoke/commit race. A pending mutation cannot
    change model authority. A returned revoke snapshot is the acknowledgement;
    merely sending cancellation, observing Cancelled, or a timer is insufficient.
    """
    def __init__(self, player, store, queue, *, native=None, clock=time.monotonic,
                 adopted=lambda *_: None, authorized=lambda *_: None,
                 consistency_error=lambda *_: None):
        self.player, self.queue, self.clock = player, queue, clock
        self.adapter = PreparedPlaybackController(player, store, self._contains, native=native, clock=clock)
        self.state = GaplessState.IDLE
        self.authority = None
        self.target = self.transport = None
        self._receipt = None
        self._revoke_requested = False
        self._mutations = deque()
        self.in_transaction = False
        self._adopted, self._authorized, self._consistency_error = adopted, authorized, consistency_error
        self._last_adopted_id = 0
        self._revocation_started = None
        self.revocation_latency = deque(maxlen=4096)
        self.events = deque(maxlen=128)
        self.exits = LogicalTrackTransitionOwner()
        self.adoptions = 0
        self.error = None
        self.retired = False
        self.terminal_outcome = None
        self.terminal_command_outcome = None
        self.terminal_reconciliation_error = None
        self.deadline = None
        self.eligible = None
        self.miss_reason = None
        queue._successor_gate = self

    @property
    def holds_authority(self):
        return not self.retired and self.authority is not None and self.state not in (
            GaplessState.ADOPTED, GaplessState.REVOKED, GaplessState.CANCELLED)

    @property
    def pending_mutations(self):
        return len(self._mutations)

    def _contains(self, qid, cid):
        return any(item.queue_entry_id == qid and item.canonical_id == cid for item in self.queue.items)

    def _submit(self, kind, receipt):
        if self._receipt is not None:
            raise GaplessAuthorityError('SuccessorCommandPending')
        self._receipt = kind, receipt

    def bind(self, snapshot, active):
        if self.retired or self.holds_authority or self._receipt:
            raise GaplessAuthorityError('SuccessorBusy')
        self._submit('bind', self.adapter.bind_active(snapshot, active))

    def prepare(self, snapshot, target, *, transport=None, deadline=None):
        if self.retired or self.holds_authority or self._receipt or self.in_transaction:
            raise GaplessAuthorityError('SuccessorBusy')
        q = self.queue.snapshot_factual_successor()
        active = snapshot.preparation.active
        if (q is None or active is None or self.adapter._active is None
                or q.from_queue_entry_id != self.adapter._active.queue_entry_id
                or q.to_queue_entry_id != target.queue_entry_id
                or _identity(active) != self.adapter._active.native_identity):
            raise GaplessAuthorityError('FactualSuccessorRequired')
        if (snapshot.preparation.media_actors > 1
                or getattr(snapshot.preparation, 'inspectors', 0) > 0):
            raise GaplessAuthorityError('PreparedSlotBusy')
        self.authority = GaplessSuccessorAuthority.create(q, active)
        self.deadline, self.eligible, self.miss_reason = deadline, None, None
        if deadline is not None and not deadline.allows(snapshot):
            self.authority = None
            self.state = GaplessState.MISSED
            self.miss_reason = GaplessIneligibility.LATE_PREPARATION
            raise GaplessAuthorityError(self.miss_reason.value)
        self.target, self.transport = target, transport
        self._revoke_requested = False
        self.state = GaplessState.SNAPSHOT
        try:
            receipt = self.adapter.prepare(snapshot, target, mode='successor', transport=transport,
                                           successor_authority_id=self.authority.authority_id)
        except Exception:
            self.authority = None
            self.target = self.transport = None
            self.state = GaplessState.MISSED
            raise
        self._submit('prepare', receipt)
        self.state = GaplessState.PREPARING
        self._authorized(self.authority, target, transport)
        self.events.append('prepare')
        return self.authority

    def retire(self, player, snapshot):
        """Consume an exact joined-host receipt on the product owner.

        Retirement proves cessation, never revoke or commit. Keep the grant and
        unknown outcome for reconciliation; musical mutations cannot use it.
        """
        if player is not self.player or self.retired:
            return False
        self.retirement_snapshot = snapshot
        if snapshot is not None:
            self._retirement_commit(snapshot)
        # A completed command receipt can carry a genuine committed fact even
        # when no final shutdown snapshot is available. Applied alone cannot.
        if self._receipt is not None:
            result = self._receipt[1].poll()
            if result is not None and result.error_code is None and result.snapshot is not None:
                self._retirement_commit(result.snapshot)
        self.retired = True
        self.terminal_outcome = ('ConfirmedCommit' if self.state == GaplessState.ADOPTED
                                 else 'Unknown' if self.authority is not None else 'NoSuccessor')
        if self.terminal_outcome == 'Unknown':
            self.state = GaplessState.RETIRED_UNKNOWN
        if self._receipt is not None:
            self.terminal_command_outcome = dict(command=self._receipt[0],
                outcome='ConfirmedCommit' if self.terminal_outcome == 'ConfirmedCommit'
                        else 'UnresolvedRequiresReconciliation')
        self._receipt = None
        self.events.append('backend_retired:' + self.terminal_outcome)
        self._drain()
        return True

    def mutate(self, operation, *, terminal=False):
        if self.retired and not terminal:
            return PendingQueueMutation(done=True, error=GaplessAuthorityError(
                'RetiredBackendRequiresReconciliation'))
        if self.state == GaplessState.FAILED and not (self.retired and terminal):
            raise GaplessAuthorityError('SuccessorConsistencyError')
        if self.in_transaction:
            return operation()
        if not self.holds_authority and not self._mutations:
            return self._apply(operation)
        if len(self._mutations) >= 128:
            raise GaplessAuthorityError('QueueMutationBacklog')
        pending = PendingQueueMutation(terminal=terminal)
        self._mutations.append((operation, pending))
        self.revoke()
        return pending

    def transition(self, generation, owner, operation):
        if self.retired:
            return self.mutate(operation)
        if self.in_transaction:
            return operation()
        if not self.holds_authority:
            if owner == TransitionOwner.COMPLETION and generation <= self.exits.generation:
                return False
            return operation()
        def apply():
            # A commit-wins fact already consumed A's logical exit. A queued
            # explicit Next/Play or historical Ended for A must not exit it twice.
            if not self.exits.claim(generation, owner):
                return False
            return operation()
        return self.mutate(apply)

    def _apply(self, operation):
        self.in_transaction = True
        try:
            return operation()
        finally:
            self.in_transaction = False

    def _drain(self):
        if self.holds_authority:
            return
        while self._mutations:
            operation, pending = self._mutations.popleft()
            if self.retired and not pending.terminal:
                pending.error = GaplessAuthorityError('RetiredBackendRequiresReconciliation')
                pending.done = True
                continue
            try:
                pending.result = self._apply(operation)
            except Exception as error:
                pending.error = error
                raise
            finally:
                pending.done = True

    def revoke(self):
        if not self.holds_authority:
            return
        if self._revocation_started is None:
            self._revocation_started = self.clock()
        self._revoke_requested = True
        self.state = GaplessState.REVOKING
        self.events.append('revoke_request')
        if self._receipt is None:
            self._submit('revoke', self.player.try_revoke_successor(self.authority.authority_id))

    def _fact(self, snapshot):
        return getattr(snapshot.preparation, 'successor', None)

    def _commit_matches(self, snapshot):
        a, fact = self.authority, self._fact(snapshot)
        if a is None or fact is None or self.target is None:
            return False
        if fact.authority_id != a.authority_id:
            return False
        return not (fact.old_generation != a.playback_generation
                or fact.old_media_epoch != a.media_timeline_epoch
                or fact.old_source_revision != a.source_revision
                or fact.prepared_source_id != a.prepared_source_id
                or fact.handoff_plan_id != a.handoff_plan_id
                or bytes(fact.from_queue_entry_id) != UUID(a.queue.from_queue_entry_id).bytes
                or bytes(fact.to_queue_entry_id) != UUID(a.queue.to_queue_entry_id).bytes
                or fact.new_generation != a.playback_generation + 1
                or snapshot.generation != fact.new_generation
                or not ((snapshot.preparation.active is not None
                         and _identity(snapshot.preparation.active) == self.target.native_identity)
                        or committed_successor_terminal(snapshot, a, self.target)))

    def _retirement_commit(self, snapshot):
        fact = self._fact(snapshot)
        if fact is None or fact.state != 'Committed' or fact.authority_id <= self._last_adopted_id:
            return
        if self._commit_matches(snapshot):
            self._commit(snapshot)
        else:
            # A joined host proves cessation even when its last musical fact
            # cannot be attributed to this grant. Preserve the mismatch, and
            # quarantine rather than promoting it or blocking terminal Close.
            self.terminal_reconciliation_error = 'SuccessorCommitFactMismatch'
            self.events.append('retirement_commit_identity_rejected')

    def _commit(self, snapshot):
        fact = self._fact(snapshot)
        if fact is None or fact.state != 'Committed' or fact.authority_id <= self._last_adopted_id:
            return False
        a = self.authority
        if a is None or fact.authority_id != a.authority_id:
            return False # Historical fact cannot authorize a different product owner.
        if not self._commit_matches(snapshot):
            raise GaplessAuthorityError('SuccessorCommitFactMismatch')
        if not self.exits.claim(a.playback_generation, TransitionOwner.SUCCESSOR):
            raise GaplessAuthorityError('SuccessorLogicalExitAlreadyOwned')
        self.state = GaplessState.COMMITTED
        self.events.append('commit_fact')
        entry = self._apply(lambda: self.queue.adopt_successor(a, fact))
        self._last_adopted_id = a.authority_id
        self.adapter.observe_committed(snapshot, successor_authority=a)
        # The queue and native identity are already committed. Any failed product
        # publication is fatal consistency, never a silently abandoned adoption.
        self._apply(lambda: self._adopted(a, entry, self.target, self.transport, snapshot))
        self.adoptions += 1
        self.state = GaplessState.ADOPTED
        self.events.append('adopted')
        self._drain()
        return True

    def observe(self, snapshot):
        if self.retired or self.state == GaplessState.FAILED:
            return
        try:
            self._observe(snapshot)
        except PreparedPlaybackError as error:
            # Mapping/transport expiry before commitment invalidates B, never A.
            self.miss_reason = preparation_reason(str(error))
            self.revoke()
        except Exception as error:
            self.error = type(error).__name__ + ':' + str(error)
            self.state = GaplessState.FAILED
            self.player.try_stop()
            self._consistency_error(self.error)
            raise

    def _observe(self, snapshot):
        self._commit(snapshot)
        if self._receipt:
            kind, receipt = self._receipt
            result = receipt.poll()
            if result is None:
                return
            self._receipt = None
            if result.error_code:
                self.miss_reason = preparation_reason(result.error_code)
                if kind in ('prepare', 'bind'):
                    # Failed atomic PrepareSuccessor did not publish this grant.
                    if kind == 'prepare':
                        try:
                            self.adapter.acknowledge_preparation(receipt)
                        except ValueError:
                            pass
                    self.state = GaplessState.MISSED
                    self.authority = None
                    self.target = self.transport = None
                    self._drain()
                    return
                if kind in ('arm', 'commit'):
                    # A recovery/seek can supersede an enqueued command. Revoke
                    # its scoped successor and keep ordinary A playback alive.
                    self.revoke()
                    return
                raise GaplessAuthorityError(result.error_code)
            observed = result.snapshot
            if kind == 'prepare':
                self.adapter.acknowledge_preparation(receipt)
                self.authority = replace(self.authority,
                    prepared_source_id=observed.preparation.source_id)
            elif kind == 'arm':
                self.authority = replace(self.authority,
                    handoff_plan_id=observed.preparation.plan_id, authority_revision=2)
                if not self._revoke_requested:
                    self.state = GaplessState.ARMED
            elif kind == 'revoke':
                fact = self._fact(observed)
                if fact is None or fact.authority_id != self.authority.authority_id:
                    raise GaplessAuthorityError('SuccessorRevocationFactMismatch')
                self._commit(observed)
                if fact.state == 'Revoked':
                    self.state = GaplessState.REVOKED
                    self.adapter._pending = None
                    self.adapter._prepared_id = None
                    self.adapter._receipt = None
                    self.authority = None
                    self.target = self.transport = None
                elif fact.state != 'Committed':
                    raise GaplessAuthorityError('SuccessorRevocationNotEffective')
                if self._revocation_started is not None:
                    self.revocation_latency.append(self.clock() - self._revocation_started)
                self._revocation_started = None
                self.events.append('revoke_ack')
                self._drain()
                return
            self._commit(observed)
        if self._receipt:
            return
        if self._revoke_requested and self.holds_authority:
            self.revoke()
            return
        if not self.holds_authority:
            self._drain()
            return
        a = self.authority
        active = snapshot.preparation.active
        if (active is None or (active.generation, active.media_epoch, active.source_revision) !=
                (a.playback_generation, a.media_timeline_epoch, a.source_revision)):
            self.revoke()
            return
        if self.queue.snapshot_factual_successor() != a.queue:
            raise GaplessAuthorityError('QueueMutationPublishedBeforeRevocation')
        prep = snapshot.preparation
        if snapshot.state in ('Ended', 'Closed', 'Failed'):
            self.revoke()
            return
        if prep.source_id != a.prepared_source_id:
            return # An older observation cannot advance the new preparation.
        if prep.state in ('Failed', 'Rejected', 'Cancelled'):
            self.miss_reason = preparation_reason(getattr(prep, 'failure', None))
            self.revoke()
        elif prep.state == 'Ready' and self.state == GaplessState.PREPARING:
            if self.deadline is not None and not self.deadline.allows(snapshot):
                self.miss_reason = GaplessIneligibility.LATE_PREPARATION
                self.events.append('deadline_miss')
                self.revoke()
                return
            self.eligible = GaplessEligible(a.authority_id, a.prepared_source_id,
                getattr(prep, 'predicted_cre', 0), getattr(prep, 'preparation_budget', 0))
            self.state = GaplessState.READY
            self.events.append('ready')
            self._submit('arm', self.player.try_arm_handoff(a.prepared_source_id))
        elif prep.state == 'Armed' and self.state == GaplessState.ARMED and not prep.commit_requested:
            self._submit('commit', self.adapter.commit(snapshot))
            self.events.append('commit_request')

