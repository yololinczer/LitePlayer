"""Automatic bounded preparation, composed with AE3.2-A authority ownership."""
from collections import deque
from dataclasses import replace
import threading
import time

from PyQt6.QtCore import QObject, QRunnable, Qt, pyqtSignal

from audio.prepared_playback import PreparedPlaybackError
from audio.gapless import GaplessController
from audio.gapless_policy import (GaplessIneligibility, GaplessPreparationDeadline,
                                  GaplessTriggerPolicy)
from core.cache import StreamInfo
from core.gapless import GaplessAuthorityError, TransitionOwner
from core.playback_orchestration import transport_query


class _Signals(QObject):
    resolved = pyqtSignal(object, object, object)


class _SuccessorJob(QRunnable):
    """One optional job on the existing preparation pool; no provider fallback."""
    def __init__(self, key, entry, db_path, signals, deadline):
        super().__init__()
        self.key, self.entry, self.db_path = key, entry, db_path
        self.signals, self.deadline = signals, deadline
        self.cancelled = threading.Event()
        self.started = time.monotonic()
        self.resolve_seconds = 0.0

    def run(self):
        result, reason = None, GaplessIneligibility.SOURCE_UNAVAILABLE
        try:
            from pathlib import Path
            from audio.backend_policy import native_candidate
            from audio.prepared_playback import HandoffSelection
            from core.canonical_tracks import Provider, native_playback_identity
            from core.playback_orchestration import prepare_request
            from services.playback_source_refresh import LogicalPlaybackSource, RefreshedPlaybackSource
            entry = self.entry
            query = entry.stream_url or entry.track_id
            plan = prepare_request(self.db_path, query, vars(entry))
            if self.cancelled.is_set():
                return
            if plan.track is None or plan.selection is None or plan.selection.selected is None:
                reason = GaplessIneligibility.BACKEND_UNSUPPORTED
            else:
                identity = native_playback_identity(plan.selection.selected.identity)
                # The selected recording association is retained; no second ranking.
                selected = replace(plan.selection.selected, identity=identity, position=0)
                plan = replace(plan, selection=replace(plan.selection, selected=selected,
                    ranked=(selected,)))
                transport = None
                if identity.provider == Provider.LOCAL:
                    if not native_candidate(identity.provider_id):
                        reason = GaplessIneligibility.BACKEND_UNSUPPORTED
                        raise ValueError('LegacySuccessor')
                    if not Path(identity.provider_id).is_file():
                        raise ValueError('MissingSuccessor')
                    source = LogicalPlaybackSource(identity, 'native-aac-v1')
                elif identity.provider in (Provider.YOUTUBE, Provider.YTMUSIC):
                    from services.streamer import resolve_playable_stream
                    info = resolve_playable_stream(transport_query(identity), fresh=True,
                        cancelled=self.cancelled, deadline=self.deadline)
                    source = info.remote_source
                    if source is None or source.identity != identity:
                        raise ValueError('SelectedSourceUnavailable')
                    import re
                    expiry = re.search(r'(?:[?&](?:expire|expires)=|/expire/)(\d+)', info.url, re.I)
                    expires_at = time.monotonic() + float(expiry[1]) - time.time() if expiry else None
                    transport = RefreshedPlaybackSource(source, info.url, tuple(info.http_headers.items()), expires_at)
                else:
                    reason = GaplessIneligibility.BACKEND_UNSUPPORTED
                    raise ValueError('LegacySuccessor')
                result = (HandoffSelection(plan, entry.queue_entry_id, source, source.key), transport)
                reason = None
        except Exception:
            pass  # Provider exception text can contain transport credentials.
        finally:
            self.resolve_seconds = time.monotonic() - self.started
            try:
                self.signals.resolved.emit(self, result, reason)
            except (RuntimeError, ReferenceError):
                pass


class GaplessViewModel(QObject):
    logical_completed = pyqtSignal(object)
    adopted = pyqtSignal(object)
    consistency_failed = pyqtSignal(str)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.controller = None
        self.last_error = None
        self.enabled = window._settings.value('gapless_enabled', True, type=bool)
        self.closed = False
        self.policy = GaplessTriggerPolicy()
        self.job = None
        self._attempt = None
        self._resolved_target = None
        self.history = deque(maxlen=512)
        self._signals = _Signals(self)
        self._signals.resolved.connect(self._resolved, Qt.ConnectionType.QueuedConnection)
        window._engine.native_observed.connect(self.observe)
        # Observation-only adapters (including disabled-gapless hosts) need
        # not implement Native lifecycle delivery. AudioEngine always does.
        retirement = getattr(window._engine, 'native_retired', None)
        if retirement is not None:
            retirement.connect(self.retire)
        window._engine._successor_transaction = self.transaction

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.window._settings.setValue('gapless_enabled', self.enabled)
        if not self.enabled:
            self.cancel()

    def cancel(self):
        if self.job is not None:
            self.job.cancelled.set()
        self._resolved_target = None
        if self.controller is not None:
            self.controller.revoke()

    def close(self):
        self.closed = True
        self.cancel()

    def _key(self, snapshot):
        w = self.window
        if (w._playlist._successor_shuffle, w._playlist._successor_repeat) != (w._shuffle, w._repeat_mode):
            w._playlist.set_traversal_policy(shuffle=w._shuffle, repeat=w._repeat_mode)
        factual = w._playlist.snapshot_factual_successor()
        return (snapshot.generation, snapshot.media_epoch, snapshot.source_revision, factual) if factual else None

    def _resolved(self, job, result, reason):
        if job is not self.job:
            return
        self.job = None
        if self.closed or not self.enabled or job.cancelled.is_set():
            return
        snapshot = getattr(self.window._engine._native, 'snapshot', None)
        if snapshot is None or self._key(snapshot) != job.key:
            self.history.append(dict(event='GaplessMiss', reason='AuthorityChanged'))
            return
        if result is None:
            self.history.append(dict(event='GaplessMiss', reason=reason.value,
                                     resolve_seconds=job.resolve_seconds))
            return
        self.history.append(dict(event='Resolved', resolve_seconds=job.resolve_seconds))
        self._resolved_target = (job.key, result)

    def _automatic(self, snapshot):
        w = self.window
        if self.closed or not self.enabled or getattr(w, '_shutdown_started', False):
            return
        if w._engine.backend != 'native' or snapshot.state not in ('Playing', 'Paused'):
            self.cancel()
            return
        shift = w._source_shift
        if (shift.job or shift._wanted or shift._retiring or
                (shift.controller and (shift.controller._pending or shift.controller._receipt))):
            self.cancel()
            return
        c = self.controller
        if c and (c.holds_authority or c._receipt or c.pending_mutations):
            return
        if snapshot.duration_ns is None or snapshot.position_ns is None:
            return  # No UI/metadata duration can certify a terminal timeline.
        key = self._key(snapshot)
        if key is None:
            return
        if self.job is not None:
            if self.job.key != key:
                self.job.cancelled.set()
            return  # An uninterruptible cancelled resolver still occupies its slot.
        if self._resolved_target is not None:
            resolved_key, (target, transport) = self._resolved_target
            if key != resolved_key:
                self._resolved_target = None
                self.history.append(dict(event='GaplessMiss', reason='AuthorityChanged'))
                return
            deadline = GaplessPreparationDeadline(int(snapshot.duration_ns), self.policy.reserve_ns)
            if not deadline.allows(snapshot):
                self._resolved_target = None
                self.history.append(dict(event='GaplessMiss', reason='LatePreparation'))
                return
            if snapshot.preparation.media_actors > 1 or snapshot.preparation.inspectors:
                return
            if (c is None or c.adapter._active is None or snapshot.preparation.active is None
                    or c.adapter._active.queue_entry_id != key[3].from_queue_entry_id):
                self.bind()
                return
            self._resolved_target = None
            c.prepare(snapshot, target, transport=transport, deadline=deadline)
            self.history.append(dict(event='Preparing', authority_id=c.authority.authority_id))
            return
        if key == self._attempt or not self.policy.due(snapshot):
            return
        entry = next((e for e in w._playlist.items if e.queue_entry_id == key[3].to_queue_entry_id), None)
        if entry is None:
            return
        self._attempt = key
        # Snapshot the occurrence and selected identity before entering the worker.
        self.job = _SuccessorJob(key, replace(entry), w._db.db_path, self._signals,
            time.monotonic() + max(0, self.policy.remaining(snapshot) - self.policy.reserve_ns) / 1e9)
        self.history.append(dict(event='ResolveStarted', remaining_ns=self.policy.remaining(snapshot)))
        shift.preparation.pool.start(self.job, -1)

    def retire(self, player, snapshot):
        c = self.controller
        if c is None or c.player is not player:
            return
        if self.job is not None:
            self.job.cancelled.set()
        self._resolved_target = None
        try:
            c.retire(player, snapshot)
        except (GaplessAuthorityError, PreparedPlaybackError) as error:
            self._failed(str(error))

    def transaction(self, operation, owner=None, *, terminal=False):
        c = self.controller
        if c is None:
            return operation()
        if c.in_transaction:
            return operation()
        def apply():
            result = operation()
            w = self.window
            if (w._playlist._successor_shuffle, w._playlist._successor_repeat) != (w._shuffle, w._repeat_mode):
                w._playlist.set_traversal_policy(shuffle=w._shuffle, repeat=w._repeat_mode)
            return result
        if owner is not None:
            snap = getattr(self.window._engine._native, 'snapshot', None)
            generation = snap.generation if snap is not None else -1
            if owner == TransitionOwner.COMPLETION:
                generation = getattr(self.window._engine, '_last_completed_native_generation', generation)
            return c.transition(generation, owner, apply)
        return c.mutate(apply, terminal=terminal)

    def bind(self):
        w = self.window
        shift = w._source_shift
        if (shift.job is not None or shift._wanted is not None or shift._retiring is not None
                or (shift.controller and (shift.controller._pending or shift.controller._receipt))):
            raise GaplessAuthorityError('ExplicitSourceShiftHasPriority')
        backend, snapshot, active = shift._context()
        if self.controller is None or self.controller.player is not backend._shared['player']:
            self.controller = GaplessController(backend._shared['player'], shift.store, w._playlist,
                adopted=self._adopted, authorized=backend.register_successor,
                consistency_error=self._failed)
        self.controller.bind(snapshot, active)
        return self.controller

    def prepare_successor(self, target, *, transport=None):
        c = self.controller
        if c is None:
            raise GaplessAuthorityError('SuccessorBindingRequired')
        shift = self.window._source_shift
        if (shift.job is not None or shift._wanted is not None or shift._retiring is not None
                or (shift.controller and (shift.controller._pending or shift.controller._receipt))):
            raise GaplessAuthorityError('ExplicitSourceShiftHasPriority')
        self.window._playlist.set_traversal_policy(shuffle=self.window._shuffle,
                                                  repeat=self.window._repeat_mode)
        return c.prepare(self.window._engine._native.snapshot, target, transport=transport)

    def observe(self, snapshot):
        c = self.controller
        if c is not None and c.retired:
            return
        try:
            if c is not None:
                c.observe(snapshot)
            self._automatic(snapshot)
        except Exception:
            # Qt signal handlers must not throw across the event dispatcher.
            # Controller has stopped Native and latched a fatal consistency error.
            if c is not None and c.error:
                self._failed(c.error)
            else:
                # Optional eligibility/preparation must never turn an intact A
                # into a playback failure. Ordinary Ended remains connected.
                self._resolved_target = None
                self.history.append(dict(event='GaplessMiss', reason='PreparationRejected'))

    def _failed(self, error):
        if self.last_error == error:
            return
        self.last_error = error
        self.consistency_failed.emit(error)
        self.window._engine._on_native_failure(self.window._engine.source_generation(),
                                               'SuccessorConsistencyError')

    def _adopted(self, authority, entry, target, transport, snapshot):
        w = self.window
        self.history.append(dict(event='Adopted', authority_id=authority.authority_id))
        from core.playback_trace import request_id
        remote = transport is not None
        query = transport_query(target.source.identity)
        w._play_request_id = request_id()
        info = StreamInfo(url=transport.url if remote else target.source.identity.provider_id,
            query=query, title=entry.title, extractor=entry.artist, thumbnail=entry.cover_url,
            duration_s=entry.duration_s, video_id=entry.video_id,
            webpage_url=query if remote else '', remote_source=target.source if remote else None,
            transient_url=remote, http_headers=dict(transport.headers) if remote else {},
            play_request_id=w._play_request_id)
        w._source_shift.reset()
        w._current_track_info = info
        w._playing_queue_entry = entry
        entry.selected_source_identity = target.source.identity
        w._playing_queue_key = w._playlist._track_key(entry)
        w._detached_playing_key = None
        w._pending_playback = False
        w._pending_queue_key = None
        w._playback_ended = False
        if not getattr(w._engine._native, '_retired', False):
            w._terminal_playback_error = None
        elif w._terminal_playback_error is not None:
            # A known commit updates accepted identity, while the joined host
            # remains failed. Keep its error attached to the accepted request.
            w._terminal_playback_error = dict(w._terminal_playback_error,
                request_id=w._play_request_id, query=query, queue_entry=entry)
        w._orchestration.adopt_successor(w._play_request_id, target.playback, target.source.identity,
                                         w._engine.source_generation() + 1)
        self.logical_completed.emit(authority)
        # Metadata and lyrics publish once, after the queue CAS and actual commit.
        w._lyrics_manager.clear()
        w._current_lyrics_data = {}
        w._on_show_track_title_from_metadata(entry)
        w._fetch_lyrics_for_current_track()
        w._engine.accept_successor(authority, info, snapshot)
        w._render_playback_presentation()
        w._update_fav_button()
        self.adopted.emit(authority)
