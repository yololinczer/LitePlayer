"""Internal explicit handoff adapter; no UI, resolver, queue mutation or polling.

Call on the preparation owner with an already selected/mapped source. The
certificate is supplied by an exact representation/timeline authority, never
inferred from titles, durations, similarity scores, URLs or provider ranking.
An asynchronous receipt is returned to the caller; READY never implies commit.
"""
from dataclasses import dataclass, field
import time
from uuid import UUID

from core.playback_orchestration import PreparedPlayback
from services.playback_source_refresh import LogicalPlaybackSource, RefreshedPlaybackSource


class PreparedPlaybackError(ValueError):
    """Safe typed code, without transport credentials or provider exception text."""


@dataclass(frozen=True, slots=True)
class HandoffSelection:
    playback: PreparedPlayback
    queue_entry_id: str
    source: LogicalPlaybackSource = field(repr=False)
    exact_representation: bytes = field(repr=False)

    def __post_init__(self):
        track = self.playback.track if isinstance(self.playback, PreparedPlayback) else None
        selected = self.playback.selection.selected if track and self.playback.selection else None
        if selected is None or not isinstance(self.source, LogicalPlaybackSource):
            raise PreparedPlaybackError('NoSelectedPlaybackSource')
        from core.canonical_tracks import has_playback_association
        if selected.identity != self.source.identity or not has_playback_association(track, selected.identity):
            raise PreparedPlaybackError('SelectedMappingMismatch')
        object.__setattr__(self, 'queue_entry_id', str(UUID(self.queue_entry_id)))
        if type(self.exact_representation) is not bytes or len(self.exact_representation) != 32 or not any(self.exact_representation):
            raise PreparedPlaybackError('ExactRepresentationCertificateRequired')

    @property
    def representation_identity(self):
        return self.exact_representation

    @property
    def native_identity(self):
        return (UUID(self.playback.track.canonical_id).bytes, UUID(self.queue_entry_id).bytes,
                self.source.key, self.exact_representation)


class PreparedPlaybackController:
    """One pending selection and one active binding, explicitly owned by caller.

    ``queue_contains(entry_uuid, canonical_uuid)`` must reflect current queue
    membership; indices and display metadata cannot authorize a transition.
    Revalidation occurs before submission. Native authority independently checks
    generation/epoch/revision and opaque ids at the actual commitment boundary.
    This foundation is deliberately not instantiated by MainWindow in AE3.0.
    """
    def __init__(self, player, store, queue_contains, *, native=None, clock=time.monotonic):
        if native is None:
            import liteplayer_native as native
        self._native = native
        self._player = player
        self._store = store
        self._queue_contains = queue_contains
        self._clock = clock
        self._active = None
        self._pending = None
        self._expires_at = None
        self._receipt = None
        self._prepared_id = None

    def _validate(self, context):
        track = context.playback.track
        current = self._store.get(track.canonical_id)
        from core.canonical_tracks import has_playback_association
        if current != track or not has_playback_association(current, context.source.identity):
            raise PreparedPlaybackError('StaleCanonicalMapping')
        if not self._queue_contains(context.queue_entry_id, track.canonical_id):
            raise PreparedPlaybackError('StaleQueueEntry')

    def bind_active(self, snapshot, context):
        self._validate(context)
        receipt = self._player.try_bind_handoff_identity(snapshot.generation, *context.native_identity)
        self._active = context
        self._pending = None
        self._expires_at = None
        self._receipt = None
        self._prepared_id = None
        return receipt

    def prepare(self, snapshot, context, *, mode, target_frame=0, transport=None, prefill_frames=2048,
                successor_authority_id=None):
        if self._active is None or snapshot.preparation.active is None:
            raise PreparedPlaybackError('NoBoundActiveSource')
        self._validate(self._active)
        self._validate(context)
        if tuple(bytes(x) for x in (snapshot.preparation.active.canonical_id,
                snapshot.preparation.active.queue_entry_id, snapshot.preparation.active.selected_source,
                snapshot.preparation.active.representation)) != self._active.native_identity:
            raise PreparedPlaybackError('StaleActiveBinding')
        if mode == 'continuation':
            a, b = self._active.native_identity, context.native_identity
            if (a[0], a[1], a[3]) != (b[0], b[1], b[3]):
                raise PreparedPlaybackError('ContinuationAuthorityMismatch')
        authority = ({} if successor_authority_id is None else
                     {'successor_authority_id': successor_authority_id})
        request = self._native.PreparationRequest(snapshot.preparation.active,
            *context.native_identity, mode, target_frame=target_frame,
            alignment='exact', prefill_frames=prefill_frames, **authority)
        expiry = None
        if transport is None:
            from core.canonical_tracks import Provider
            if context.source.identity.provider != Provider.LOCAL:
                raise PreparedPlaybackError('SelectedTransportRequired')
            receipt = self._player.try_prepare_local(context.source.identity.provider_id, request)
        else:
            if not isinstance(transport, RefreshedPlaybackSource) or transport.source != context.source:
                raise PreparedPlaybackError('SelectedTransportMismatch')
            expiry = transport.expires_at
            if expiry is not None and self._clock() >= expiry:
                raise PreparedPlaybackError('PreparedUrlExpired')
            receipt = self._player.try_prepare_remote(transport.url, request, headers=list(transport.headers))
        self._pending = context
        self._expires_at = expiry
        self._receipt = receipt
        self._prepared_id = None
        return receipt

    def acknowledge_preparation(self, receipt):
        """Nonblocking acceptance check; an earlier receipt cannot bless a new B."""
        if receipt is not self._receipt or self._pending is None:
            raise PreparedPlaybackError('StalePreparationReceipt')
        result = receipt.poll()
        if result is None:
            return False
        if result.error_code is not None:
            self._pending = None
            self._receipt = None
            self._prepared_id = None
            raise PreparedPlaybackError(result.error_code)
        self._prepared_id = result.snapshot.preparation.source_id
        if self._prepared_id is None:
            raise PreparedPlaybackError('MissingPreparationAuthority')
        return True

    def commit(self, snapshot):
        if (self._active is None or self._pending is None or self._prepared_id is None
                or snapshot.preparation.source_id != self._prepared_id
                or snapshot.preparation.plan_id is None):
            raise PreparedPlaybackError('NoPendingHandoff')
        try:
            self._validate(self._active)
            self._validate(self._pending)
            if self._expires_at is not None and self._clock() >= self._expires_at:
                self._player.try_expire_prepared(snapshot.preparation.source_id)
                raise PreparedPlaybackError('PreparedUrlExpired')
        except PreparedPlaybackError:
            if snapshot.preparation.source_id is not None:
                self._player.try_cancel_prepared(snapshot.preparation.source_id)
            self._pending = None
            self._expires_at = None
            self._prepared_id = None
            self._receipt = None
            raise
        return self._player.try_commit_handoff(snapshot.preparation.plan_id)

    def observe_committed(self, snapshot, *, successor_authority=None):
        if (self._pending is None or snapshot.preparation.state != 'Committed'
                or snapshot.preparation.source_id != self._prepared_id):
            return False
        actual = snapshot.preparation.active
        from audio.gapless_policy import committed_successor_terminal
        terminal = (actual is None and successor_authority is not None
                    and committed_successor_terminal(snapshot, successor_authority, self._pending))
        if not terminal and (actual is None or tuple(bytes(x) for x in
                (actual.canonical_id, actual.queue_entry_id, actual.selected_source,
                 actual.representation)) != self._pending.native_identity):
            raise PreparedPlaybackError('StaleCommittedSelection')
        self._active = self._pending
        self._pending = None
        self._expires_at = None
        self._receipt = None
        self._prepared_id = None
        return True

    def invalidate(self, snapshot):
        """Call for queue edits/replacement/stop/shutdown; never mutate the queue."""
        self._pending = None
        self._expires_at = None
        self._receipt = None
        self._prepared_id = None
        if snapshot.preparation.source_id is not None:
            return self._player.try_cancel_prepared(snapshot.preparation.source_id)
        return None
