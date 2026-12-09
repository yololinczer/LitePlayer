"""GUI-owned sequential orchestration; context reads use an isolated bounded pool."""

from dataclasses import fields, is_dataclass
import hashlib
from pathlib import Path
from urllib.parse import urlsplit

from PyQt6 import sip
from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, pyqtSignal
from core.cache import StreamInfo
from core.canonical_tracks import Provider
from core.playback_orchestration import (
    PlaybackSourceContext,
    PreparedPlayback,
    PreparationCode,
    prepare_request,
    transport_query,
)
from core.playback_source_resolver import PlaybackEligibility
from core.playback_trace import event


class _Signals(QObject):
    result = pyqtSignal(int, object)


class _ContextJob(QRunnable):
    def __init__(self, generation, operation, signals):
        super().__init__()
        self.setAutoDelete(False)
        self.generation, self.operation, self.signals = generation, operation, signals

    def run(self):
        try:
            plan = self.operation()
        except Exception:
            plan = PreparedPlayback(None, None, PreparationCode.LOOKUP_FAILED)
        try:
            self.signals.result.emit(self.generation, plan)
        except (RuntimeError, ReferenceError):
            return  # Owner may have been explicitly destroyed after cancellation.


def _payload(metadata):
    if isinstance(metadata, dict):
        return dict(metadata)
    if is_dataclass(metadata):
        return {field.name: getattr(metadata, field.name) for field in fields(metadata)}
    return {}


def _recoverable(query, payload):
    if isinstance(payload.get("source_context"), PlaybackSourceContext):
        return True
    if payload.get("video_id") or str(payload.get("track_id", "")).startswith(
        ("local:", "youtube:")
    ):
        return True
    parsed = urlsplit(query)
    return (
        Path(query).is_absolute()
        or parsed.scheme == "file"
        or (
            not parsed.scheme
            and Path(query).suffix.lower()
            in {".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".opus", ".wma"}
        )
        or (parsed.hostname or "").lower()
        in {"youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com", "youtu.be"}
    )


class PlaybackOrchestrator(QObject):
    transport_requested = pyqtSignal(int, str, object, bool)
    failed = pyqtSignal(int, str)
    failover_pending = pyqtSignal(int)

    def __init__(self, streamer, db_path, parent=None, *, preparer=prepare_request):
        super().__init__(parent if parent is not None else streamer)
        # Context reads must not queue behind search/network workers. Two slots
        # let the latest foreground request pass one cancelled slow local probe.
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        streamer.orchestration = self
        self.db_path, self.preparer = db_path, preparer
        self.generation = None
        self.plan = None
        self.payload = {}
        self.original_query = ""
        self.current_query = ""
        self.current_identity = None
        self.attempted = set()
        self.failed_identities = set()
        self._order = ()
        self._accepted_engine_generation = None
        self._progress_engine_generation = None
        self._started = False
        self.has_accepted = False
        self._failing = False
        self._terminal = False
        self._force = False
        self.closed = False
        self._active = {}
        self._pending = None
        self._retired = []
        self._signals = _Signals(self)
        self._signals.result.connect(self._prepared, Qt.ConnectionType.QueuedConnection)
        self._drain = QTimer(self)
        self._drain.setInterval(20)
        self._drain.timeout.connect(self._release)

    def _event(self, name, identity=None, **values):
        source = (
            ""
            if identity is None
            else hashlib.sha256(
                (identity.provider.value + "\0" + identity.provider_id).encode()
            ).hexdigest()
        )
        event(name, self.generation or 0, source, **values)

    def request(self, generation, query, metadata=None, *, force=False, retry=False):
        if self.closed:
            return False
        if retry and self.is_canonical(generation=None) and query == self.current_query:
            self.generation = generation
            self._force = force
            self._accepted_engine_generation = None
            self._progress_engine_generation = None
            self._emit_transport(self.current_identity)
            return True
        if retry:
            return False  # An existing legacy retry must not create a new source-selection session.
        self.cancel()
        payload = _payload(metadata)
        try:
            recoverable = _recoverable(query, payload)
        except (ValueError, TypeError):
            recoverable = False
        if not recoverable:
            return False
        self.generation, self.original_query, self.payload, self._force = (
            generation,
            query,
            payload,
            force,
        )
        self._event("ORCHESTRATION_START")
        self._pending = (generation, query, payload)
        self._pump()
        return True

    def _pump(self):
        if self.closed or len(self._active) >= 2 or self._pending is None:
            return
        generation, query, payload = self._pending
        self._pending = None
        job = _ContextJob(
            generation, lambda: self.preparer(self.db_path, query, payload), self._signals
        )
        self._active[generation] = job
        try:
            self.pool.start(job)
        except RuntimeError:
            self._active.pop(generation, None)
            self._retired.append(job)
            self._legacy(generation)

    def _prepared(self, generation, plan):
        if sip.isdeleted(self):
            return
        job = self._active.pop(generation, None)
        if job is not None:
            self._retired.append(job)
        self._drain.start()
        if self.closed or generation != self.generation:
            self._event("ORCHESTRATION_ABORT_STALE")
        else:
            self.plan = plan
            if plan.track is None:
                self._legacy(generation)
            elif plan.selection is None:
                self._terminal = True
                self.failed.emit(
                    generation, "Не удалось подготовить источники трека. Повторите попытку."
                )
            else:
                self._event("CANONICAL_CONTEXT_FOUND")
                self._event(
                    "SOURCE_CANDIDATES_BUILT",
                    count=len(plan.selection.ranked),
                    build_us=plan.build_us,
                    resolver_us=plan.resolver_us,
                )
                self._order = tuple(
                    e.identity
                    for e in plan.selection.ranked
                    if e.eligibility != PlaybackEligibility.INELIGIBLE
                )
                self._attempt_next()
        self._pump()
        self._release()

    def _legacy(self, generation):
        if generation != self.generation or self.closed:
            return
        self.plan = None
        self._event("LEGACY_PLAYBACK_FALLBACK")
        self.transport_requested.emit(generation, self.original_query, None, self._force)

    def is_canonical(self, generation=None):
        return (
            not self.closed
            and self.plan is not None
            and self.plan.track is not None
            and (generation is None or generation == self.generation)
        )

    def _attempt_next(self):
        if not self.is_canonical() or self.generation is None:
            return
        identity = next((value for value in self._order if value not in self.attempted), None)
        if identity is None:
            self._terminal = True
            self._failing = False
            self.failed.emit(self.generation, "Нет доступного источника для этого трека.")
            return
        if self.attempted:
            self._force = False
        self.attempted.add(identity)
        self.current_identity = identity
        self._failing = False
        self._terminal = False
        self._started = False
        self._accepted_engine_generation = None
        self._progress_engine_generation = None
        self._event("SOURCE_SELECTED", identity, attempt_count=len(self.attempted))
        self._emit_transport(identity)

    def _emit_transport(self, identity):
        try:
            query = transport_query(identity)
        except ValueError:
            self.current_query = ""
            self.terminal_failure(self.generation, "", None)
            return
        self.current_query = query
        local_info = None
        if identity.provider == Provider.LOCAL:
            track = self.plan.track
            local_info = StreamInfo(
                query=query,
                url=query,
                title=track.title,
                extractor=", ".join(track.artists),
                duration_s=(track.duration_ms or 0) / 1000,
                track_id="local:" + identity.provider_id,
            )
        self._event("SOURCE_RESOLVE_START", identity, attempt_count=len(self.attempted))
        self.transport_requested.emit(self.generation, query, local_info, self._force)

    def terminal_failure(self, generation, query, engine_generation=None):
        if (
            not self.is_canonical(generation)
            or query != self.current_query
            or self._started
            or (
                engine_generation is not None
                and self._accepted_engine_generation is not None
                and engine_generation != self._accepted_engine_generation
            )
        ):
            return False
        if self._terminal:
            return True  # Exhausted request publishes its error once.
        if self._failing:
            return True  # Coalesce duplicate error/source_failed events.
        self._failing = True
        self.failed_identities.add(self.current_identity)
        self._event("SOURCE_RESOLVE_FAIL", self.current_identity)
        self._event("SOURCE_FAILOVER", self.current_identity)
        self.failover_pending.emit(generation)
        # A decoder can still be unwinding its error handler. Never start the
        # new source reentrantly inside that old handler.
        QTimer.singleShot(0, lambda: self._continue(generation))
        return True

    def active_failure(self, generation, query, engine_generation):
        """Allow the existing next-source path after one accepted source dies.

        Startup failure and active playback remain separate: only the caller
        that has exhausted same-source recovery may reopen this window.
        """
        if (not self.is_canonical(generation) or query != self.current_query
                or engine_generation != self._accepted_engine_generation
                or self._failing or self._terminal):
            return False
        self._started = False
        return self.terminal_failure(generation, query, engine_generation)

    def _continue(self, generation):
        if not sip.isdeleted(self) and generation == self.generation and not self.closed:
            self._attempt_next()
        else:
            self._event("ORCHESTRATION_ABORT_STALE")

    def accepted(self, generation, engine_generation):
        if self.is_canonical(generation) and not self._failing:
            self.has_accepted = True
            self._accepted_engine_generation = engine_generation
            self._started = self._started or self._progress_engine_generation == engine_generation
            self._event("SOURCE_RESOLVE_SUCCESS", self.current_identity)

    def progress(self, engine_generation, position):
        if self.is_canonical() and not self._failing and position > 0:
            self._progress_engine_generation = engine_generation
            if self._accepted_engine_generation == engine_generation:
                self._started = True

    def block_failover(self):
        """An accepted user-paused source keeps its snapshot, but cannot auto-switch.

        Resume and transport fresh retry preserve this closed startup window.
        A new explicit playback request resets it through cancel().
        """
        self._started = True

    def adopt_successor(self, generation, plan, identity, engine_generation):
        """A native commit is a new logical play, never a resolver completion."""
        self.cancel()
        self.generation, self.plan = generation, plan
        self.current_identity = identity
        self.current_query = self.original_query = transport_query(identity)
        self._accepted_engine_generation = engine_generation
        self.has_accepted = self._started = True
        self._order = (identity,)

    def cancel(self):
        self.generation = None
        self.plan = None
        self._pending = None
        self.current_query = ""
        self.current_identity = None
        self._order = ()
        self.attempted = set()
        self.failed_identities = set()
        self._accepted_engine_generation = None
        self._progress_engine_generation = None
        self._started = False
        self.has_accepted = False
        self._failing = False
        self._terminal = False

    def _release(self):
        if self.pool.waitForDone(0):
            if self.closed:
                self._retired.extend(self._active.values())
                self._active.clear()
            for job in self._retired:
                if not sip.isdeleted(job):
                    sip.delete(job)
            self._retired.clear()
            self._drain.stop()

    def is_idle(self):
        idle = self.pool.waitForDone(0)
        if idle and (self._retired or (self.closed and self._active)):
            self._release()
        return idle

    def shutdown(self):
        self.closed = True
        self.cancel()
        self._release()
        return self.is_idle()
