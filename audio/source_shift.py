"""Single product owner of explicit exact-timeline continuation requests.

The caller supplies Native snapshots through the existing observation channel.
This owner neither opens playback nor emits track/play/lyrics/queue events. One
command receipt, one current request and one latest replacement are retained.
"""
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from itertools import count
import time
from pathlib import Path
from uuid import UUID

from audio.prepared_playback import HandoffSelection
from core.canonical_tracks import Provider
from core.source_shift import (CandidateState, SourceShiftAlignment, SourceShiftAuthority,
                               SourceShiftError, SourceShiftRequestId)
from services.playback_source_refresh import RefreshedPlaybackSource

# Process-local monotonic ids survive product-controller replacement. A late
# resolver completion cannot collide with request 1 of a newly created owner.
_REQUEST_IDS = count(1)


class SourceShiftState(str, Enum):
    IDLE = 'Idle'
    SELECTED = 'CandidateSelected'
    RESOLVING = 'Resolving'
    INSPECTING = 'Inspecting'
    PREPARING = 'Preparing'
    ALIGNING = 'Aligning'
    READY = 'Ready'
    ARMED = 'Armed'
    COMMITTED = 'Committed'
    COMPLETED = 'Completed'
    UNAVAILABLE = 'Unavailable'
    REJECTED = 'Rejected'
    UNCERTAIN = 'AlignmentUncertain'
    CANCELLED = 'Cancelled'
    FAILED = 'FailedBeforeCommit'


@dataclass(frozen=True, slots=True)
class SourceShiftBinding:
    """Execution identity only. It deliberately contains no alignment proof."""
    playback: object = field(repr=False)
    queue_entry_id: str
    source: object = field(repr=False)
    representation_identity: bytes = field(repr=False)

    def __post_init__(self):
        from core.canonical_tracks import has_playback_association
        from core.playback_orchestration import PreparedPlayback
        from services.playback_source_refresh import LogicalPlaybackSource
        if (not isinstance(self.playback, PreparedPlayback) or self.playback.track is None
                or self.playback.selection is None or self.playback.selection.selected is None
                or not isinstance(self.source, LogicalPlaybackSource)
                or self.playback.selection.selected.identity != self.source.identity
                or not has_playback_association(self.playback.track, self.source.identity)
                or type(self.representation_identity) is not bytes
                or len(self.representation_identity) != 32 or not any(self.representation_identity)):
            raise SourceShiftError('SourceShiftActiveBindingRequired')
        object.__setattr__(self, 'queue_entry_id', str(UUID(self.queue_entry_id)))

    @property
    def native_identity(self):
        return (UUID(self.playback.track.canonical_id).bytes, UUID(self.queue_entry_id).bytes,
                self.source.key, self.representation_identity)


@dataclass(slots=True)
class _Pending:
    authority: SourceShiftAuthority
    candidate: object = field(repr=False)
    transport: RefreshedPlaybackSource | None = field(default=None, repr=False)
    source_id: int | None = None
    plan_id: int | None = None
    target_frame: int = 0
    attempts: int = 0
    began: float = 0
    stages: dict = field(default_factory=dict)
    cancelling: bool = False
    retry_kind: str | None = None
    anchor_attempts: int = 0
    refresh_attempts: int = 0
    resolve_serial: int = 0
    local_stamp: tuple | None = None

    @property
    def representation(self):
        return (self.candidate.exact.representation if self.candidate.exact is not None
                else self.candidate.source.key)


def _native_identity(authority):
    return tuple(bytes(getattr(authority, k)) for k in
                 ('canonical_id', 'queue_entry_id', 'selected_source', 'representation'))


class SourceShiftController:
    """Exact authority wraps PreparedSource; it never substitutes native states.

    Source changes publish only from a matching native Committed fact. Calls
    must be serialized on the GUI owner. Resolver delivery is request-id bound;
    external provider work is cancelled by its existing bounded scheduler.
    """
    def __init__(self, player, store, queue_contains, *, native=None, clock=time.monotonic,
                 provider_enabled=lambda _: True, committed=lambda *_: None, ca_pem=None):
        if native is None:
            import liteplayer_native as native
        self._player, self._store, self._queue_contains = player, store, queue_contains
        self._native, self._clock, self._enabled = native, clock, provider_enabled
        self._committed = committed
        self._ca_pem = ca_pem
        self.active = None
        self.original_requested_source = None
        self.state = SourceShiftState.IDLE
        self.error_code = None
        self.facts = deque(maxlen=64)
        self._pending = None
        self._wanted = None
        self._receipt = None
        self._operation = None
        self._closed = False
        self.last_latency = None
        self._last_snapshot = None

    @property
    def request_id(self):
        return self._pending.authority.request_id if self._pending else None

    @property
    def resolution_token(self):
        return (self.request_id, self._pending.resolve_serial) if self._pending else None

    def _matches_resolution(self, token):
        return (token == self.resolution_token or
                (self._pending is not None and self._pending.resolve_serial == 0
                 and token == self.request_id))

    def _event(self, name, **values):
        self.facts.append(dict(event=name, request_id=self.request_id.value if self.request_id else None,
                               at=self._clock(), **values))

    def bind(self, snapshot, active, *, original_requested_source):
        if self._closed or self._pending or self._receipt:
            raise SourceShiftError('SourceShiftBusy')
        if not isinstance(active, (HandoffSelection, SourceShiftBinding)):
            raise SourceShiftError('SourceShiftActiveBindingRequired')
        self._validate_context(active)
        if snapshot.preparation.active is not None:
            if _native_identity(snapshot.preparation.active) != active.native_identity:
                # A refreshed native binding cannot be overwritten by stale product state.
                raise SourceShiftError('SourceShiftStaleActiveSource')
        self.active = active
        self.original_requested_source = original_requested_source
        self._submit('bind', self._player.try_bind_handoff_identity(snapshot.generation, *active.native_identity))

    def _validate_context(self, context):
        if self._store.get(context.playback.track.canonical_id) != context.playback.track:
            raise SourceShiftError('SourceShiftStaleMapping')
        if not self._queue_contains(context.queue_entry_id, context.playback.track.canonical_id):
            raise SourceShiftError('SourceShiftStaleQueueEntry')

    def _submit(self, operation, receipt):
        if self._receipt is not None:
            raise SourceShiftError('SourceShiftCommandAlreadyPending')
        self._operation, self._receipt = operation, receipt

    def request(self, snapshot, candidate):
        if self._closed or self.active is None:
            raise SourceShiftError('SourceShiftActiveBindingRequired')
        if candidate.source == self.active.source:
            # Same-current click is a no-op, including while another B resolves.
            self.cancel()
            return None
        candidate.recording.validate(self._store)
        if (candidate.recording.track != self.active.playback.track
                or candidate.recording.current != self.active.source.identity):
            raise SourceShiftError('SourceShiftWrongCandidate')
        if candidate.state != CandidateState.AVAILABLE:
            self.error_code = candidate.state.value
            self.state = (SourceShiftState.UNCERTAIN if candidate.state == CandidateState.UNALIGNED
                          else SourceShiftState.UNAVAILABLE)
            return None
        if candidate.alignment == SourceShiftAlignment.UNSAFE:
            raise SourceShiftError('SourceShiftAlignmentNotCertified')
        if (candidate.alignment == SourceShiftAlignment.EXACT_TIMELINE and
                (candidate.exact is None or candidate.exact.current != self.active.source
                 or candidate.exact.representation != self.active.representation_identity)):
            raise SourceShiftError('SourceShiftAlignmentNotCertified')
        active = snapshot.preparation.active
        if active is None or _native_identity(active) != self.active.native_identity:
            raise SourceShiftError('SourceShiftStaleActiveSource')
        rid = SourceShiftRequestId(next(_REQUEST_IDS))
        authority = SourceShiftAuthority(rid, self.active.playback.track.canonical_id,
            self.active.queue_entry_id, self.active.source, candidate.source, active.generation,
            active.media_epoch, active.source_revision, candidate.recording.revision)
        pending = _Pending(authority, candidate, began=self._clock())
        # Supersession does not drop an outstanding native receipt. Cancel/retire
        # must be acknowledged before the replacement can submit a preparation.
        self._wanted = pending
        if self._pending:
            self._pending.cancelling = True
        self.error_code = None
        self._event('SOURCE_SHIFT_REQUESTED', next_request_id=rid.value)
        self.observe(snapshot)
        return rid

    def resolved(self, request_id, transport):
        p = self._pending
        if (p is None or not self._matches_resolution(request_id) or p.cancelling
                or self.state != SourceShiftState.RESOLVING):
            return False
        if (not isinstance(transport, RefreshedPlaybackSource)
                or transport.source.identity != p.candidate.source.identity
                or (transport.source.representation != p.candidate.source.representation
                    and p.candidate.source.representation != 'pending-native-aac-v1')
                or (p.candidate.source.characteristics
                    and transport.source != p.candidate.source)
                or (p.candidate.exact is not None and transport.source != p.candidate.source)):
            self._reject('SourceShiftResolvedSourceMismatch')
            return False
        if transport.source != p.candidate.source:
            from dataclasses import replace
            p.candidate = replace(p.candidate, source=transport.source)
            p.authority = replace(p.authority, target=transport.source)
        if transport.expires_at is not None and transport.expires_at <= self._clock():
            self._retry('resolve', 'PreparedUrlExpired')
            return False
        p.transport = transport
        p.stages['resolved'] = self._clock() - p.began
        self.state = SourceShiftState.SELECTED
        self._event('SOURCE_SHIFT_RESOLVED')
        return True

    def resolution_failed(self, request_id):
        if not self._matches_resolution(request_id) or self._pending is None or self._pending.cancelling:
            return False
        self._reject('ProviderUnavailable')
        return True

    def _retry(self, kind, code):
        p = self._pending
        attr, limit = ('refresh_attempts', 2) if kind == 'resolve' else ('anchor_attempts', 2)
        if getattr(p, attr) >= limit:
            self._reject(code)
            return
        setattr(p, attr, getattr(p, attr) + 1)
        p.retry_kind = kind
        p.cancelling = True
        self._event('SOURCE_SHIFT_RETRY', kind=kind, attempt=getattr(p, attr))

    def _after_cancel(self):
        p = self._pending
        if p is not None and p.retry_kind is not None and self._wanted is None and not self._closed:
            if p.retry_kind == 'resolve':
                p.transport = None
                p.resolve_serial += 1
            p.source_id = p.plan_id = None
            p.retry_kind = None
            p.cancelling = False
            self.state = SourceShiftState.SELECTED
        else:
            self._pending = None

    def cancel(self):
        if self._pending is not None or self._wanted is not None:
            self._event('SOURCE_SHIFT_CANCELLED')
        self._wanted = None
        if self._pending:
            self._pending.retry_kind = None
            self._pending.cancelling = True
        self.state = SourceShiftState.CANCELLED

    def close(self):
        self.cancel()
        self._closed = True
        if self._last_snapshot is not None:
            self.observe(self._last_snapshot)

    def _reject(self, code):
        self.error_code = code
        self.state = (SourceShiftState.UNCERTAIN if code == 'PreparedAlignmentNotCertified' else
                      SourceShiftState.UNAVAILABLE if code in ('ProviderUnavailable', 'SourceShiftLocalUnavailable') else
                      SourceShiftState.REJECTED if code in ('PreparedResourceBudgetExceeded', 'PreparedLayoutUnsupported',
                                                          'PreparedRuntimeProfileUncertified') else SourceShiftState.FAILED)
        self._event('SOURCE_SHIFT_REJECTED', code=code)
        if self._pending:
            self._pending.retry_kind = None
            self._pending.cancelling = True

    def _validate_pending(self, snapshot, *, committed=False):
        p = self._pending
        self._validate_context(self.active)
        p.candidate.recording.validate(self._store)
        if not self._enabled(p.candidate.source.identity.provider):
            raise SourceShiftError('ProviderUnavailable')
        if p.candidate.source.identity.provider == Provider.LOCAL:
            try:
                stamp = self._local_stamp(p.candidate.source.identity.provider_id)
            except OSError:
                raise SourceShiftError('SourceShiftLocalUnavailable') from None
            if p.local_stamp is not None and stamp != p.local_stamp:
                raise SourceShiftError('SourceShiftLocalChanged')
        actual = snapshot.preparation.active
        a = p.authority
        if actual is None or (actual.generation, actual.media_epoch, actual.source_revision) != (
                a.generation, a.media_epoch + int(committed), a.source_revision + int(committed)):
            raise SourceShiftError('SourceShiftStaleActiveAuthority')
        identity = (UUID(a.canonical_id).bytes, UUID(a.queue_entry_id).bytes,
                    p.candidate.source.key if committed else self.active.source.key,
                    p.representation if committed else self.active.representation_identity)
        if _native_identity(actual) != identity:
            raise SourceShiftError('SourceShiftStaleActiveSource')
        if snapshot.state in ('Failed', 'Ended', 'Closed'):
            raise SourceShiftError('SourceShiftActiveSourceFailed')

    @staticmethod
    def _local_stamp(path):
        import stat
        try:
            value = Path(path).stat()
        except OSError:
            raise SourceShiftError('SourceShiftLocalUnavailable') from None
        if not stat.S_ISREG(value.st_mode):
            raise SourceShiftError('SourceShiftLocalUnavailable')
        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)

    def _publish(self, snapshot):
        p = self._pending
        if (p is None or p.source_id is None or snapshot.preparation.state != 'Committed'
                or snapshot.preparation.source_id != p.source_id):
            return False
        # A native commitment is irreversible. Publish its source even if a GUI
        # cancellation arrived after the actual boundary, before observation.
        # Identity/epoch checks remain mandatory; queue removal cancels pending
        # work but must not mislabel audio that has already committed.
        actual = snapshot.preparation.active
        a = p.authority
        expected = (UUID(a.canonical_id).bytes, UUID(a.queue_entry_id).bytes,
                    p.candidate.source.key, p.representation)
        if (actual is None or _native_identity(actual) != expected
                or (actual.generation, actual.media_epoch, actual.source_revision) !=
                   (a.generation, a.media_epoch + 1, a.source_revision + 1)):
            self._reject('SourceShiftStaleCommittedAuthority')
            return False
        from dataclasses import replace
        from core.playback_source_resolver import CandidateEvaluation, PlaybackEligibility, PlaybackSelection
        selected = CandidateEvaluation(p.candidate.source.identity, PlaybackEligibility.ELIGIBLE, 0, ())
        playback = replace(self.active.playback, selection=PlaybackSelection(selected, (selected,)))
        self.active = SourceShiftBinding(playback, a.queue_entry_id, p.candidate.source,
                                         p.representation)
        self.state = SourceShiftState.COMMITTED
        self._event('SOURCE_SHIFT_COMMITTED')
        self.last_latency = dict(request_to_commit=self._clock() - p.began, **p.stages)
        self._pending = None
        self.state = SourceShiftState.COMPLETED
        self._committed(a, self.active, snapshot, p.transport)
        return True

    def observe(self, snapshot):
        """Nonblocking. At most one native command submission per observation."""
        self._last_snapshot = snapshot
        self._publish(snapshot)
        if self._receipt is not None:
            result = self._receipt.poll()
            if result is None:
                return
            operation = self._operation
            self._receipt = self._operation = None
            if result.snapshot is not None:
                snapshot = result.snapshot
                self._publish(snapshot)
            if result.error_code:
                if (operation != 'cancel' and self._pending is not None
                        and self._pending.cancelling):
                    # An obsolete command failure cannot overwrite the latest
                    # user selection or an explicit cancellation with an error.
                    if operation == 'prepare':
                        self._after_cancel()
                    return
                if result.error_code == 'QueueFull':
                    # Retry from the same owner state on the next observation.
                    if operation == 'bind':
                        self.active = None
                        self._reject('QueueFull')
                    return
                if operation != 'cancel':
                    if operation == 'bind':
                        self.active = None
                    self._reject(result.error_code)
                elif self._pending:
                    self._pending = None
                return
            if operation == 'prepare' and self._pending:
                self._pending.source_id = snapshot.preparation.source_id
                if self._pending.source_id is None:
                    self._reject('SourceShiftMissingPreparedAuthority')
                    return
            if operation == 'cancel':
                self._after_cancel()
        p = self._pending
        if p is not None:
            if not p.cancelling:
                try:
                    self._validate_pending(snapshot)
                except SourceShiftError as exc:
                    self._reject(str(exc))
            if p.cancelling:
                if p.source_id is not None:
                    self._submit('cancel', self._player.try_cancel_prepared(p.source_id))
                else:
                    self._after_cancel()
                return
        if self._closed:
            return
        if self._pending is None and self._wanted:
            self._pending, self._wanted = self._wanted, None
            p = self._pending
            # Replacements bound to an authority that committed meanwhile must
            # be selected afresh; never silently rebase their pair certificate.
            try:
                self._validate_pending(snapshot)
            except SourceShiftError as exc:
                self._reject(str(exc))
                return
            self.state = SourceShiftState.SELECTED
        p = self._pending
        if p is None:
            return
        if p.source_id is None:
            if p.candidate.source.identity.provider != Provider.LOCAL and p.transport is None:
                self.state = SourceShiftState.RESOLVING
                return
            if p.transport is not None and p.transport.expires_at is not None and p.transport.expires_at <= self._clock():
                self._retry('resolve', 'PreparedUrlExpired')
                return
            # 44.1/48k common lattice, future boundary; paused source cannot move.
            frame = (snapshot.position_ns * 48000 + 999_999_999) // 1_000_000_000
            signal = p.candidate.alignment != SourceShiftAlignment.EXACT_TIMELINE
            if signal and snapshot.state == 'Paused':
                # No active PCM is fabricated. Resume supplies the requested
                # future window; no candidate decoder is opened while waiting.
                self.state = SourceShiftState.SELECTED
                return
            lead = 192000 if signal else 96000
            p.target_frame = frame if snapshot.state == 'Paused' else ((frame + lead + 479) // 480) * 480
            req = self._native.PreparationRequest(snapshot.preparation.active,
                UUID(p.authority.canonical_id).bytes, UUID(p.authority.queue_entry_id).bytes,
                p.candidate.source.key, p.representation, 'continuation',
                target_frame=p.target_frame, alignment='high' if signal else 'exact', prefill_frames=2048)
            if p.transport is None:
                p.local_stamp = self._local_stamp(p.candidate.source.identity.provider_id)
                receipt = self._player.try_prepare_local(p.candidate.source.identity.provider_id, req)
            else:
                receipt = self._player.try_prepare_remote(p.transport.url, req,
                    headers=list(p.transport.headers), ca_pem=self._ca_pem)
            self._submit('prepare', receipt)
            self.state = SourceShiftState.INSPECTING
            self._event('SOURCE_SHIFT_CANDIDATE')
            return
        prep = snapshot.preparation
        if prep.source_id != p.source_id:
            self._reject('SourceShiftStalePreparedAuthority')
            return
        if prep.state in ('Rejected', 'Failed', 'Cancelled'):
            if prep.failure == 'PreparedAlignmentNotCertified' and p.candidate.exact is None:
                self._retry('anchor', prep.failure)
                return
            if prep.failure == 'PreparedRefreshRequired' and p.transport is not None:
                self._retry('resolve', prep.failure)
                return
            self._reject(prep.failure or 'SourceShiftPreparationFailed')
            return
        if prep.state in ('Inspecting', 'Admitted', 'Preparing'):
            next_state = (SourceShiftState.INSPECTING if prep.state != 'Preparing' else
                          SourceShiftState.ALIGNING if p.candidate.exact is None else SourceShiftState.PREPARING)
            if next_state != self.state and next_state == SourceShiftState.ALIGNING:
                self._event('SOURCE_SHIFT_ALIGNMENT', method='signal', revision=1)
            self.state = next_state
            return
        if p.transport is not None and p.transport.expires_at is not None and p.transport.expires_at <= self._clock():
            self._retry('resolve', 'PreparedUrlExpired')
            return
        if prep.state == 'Ready':
            if snapshot.position_ns * 48000 > p.target_frame * 1_000_000_000:
                self._reject('SourceShiftAnchorExpired')
                return
            self.state = SourceShiftState.READY
            p.stages.setdefault('request_to_ready', self._clock() - p.began)
            self._event('SOURCE_SHIFT_READY')
            self._submit('arm', self._player.try_arm_handoff(p.source_id, p.target_frame))
        elif prep.state == 'Armed' and not prep.commit_requested:
            self.state = SourceShiftState.ARMED
            p.plan_id = prep.plan_id
            self._submit('commit', self._player.try_commit_handoff(p.plan_id))
