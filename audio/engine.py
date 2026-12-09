"""Audio engine: dual backend (libVLC primary, Qt/FFmpeg fallback).

Backends
--------
**VLC** (``python-vlc``) is the primary backend. It decodes on its own
threads inside libVLC and exposes a native 10-band equalizer with preamp,
so the equalizer performs real frequency-response manipulation of the
playing stream.

**Qt** (``PyQt6.QtMultimedia``) is the fallback when libVLC is missing.
Equalizer settings are retained by the controller but no DSP is applied;
a warning is emitted and playback continues.

Threading
---------
Neither backend hands PCM to Python — decoding happens in C. What *was*
running on the GUI thread, and no longer does, is tag and cover-art
extraction: see :class:`MetadataExtractor`, which dispatches
``mutagen`` work to a ``QThreadPool``.

State machine
-------------
Playback state is a :class:`PlaybackState` enum guarded by an explicit
transition table rather than three loose integers. Commands that would
make no sense in the current state (pausing a stopped player, seeking
with no media) are rejected and logged instead of being forwarded to the
backend, where behaviour varies between libVLC versions.

Backend-reported states are always accepted — the backend is the source
of truth for what the audio hardware is doing — but an unexpected
transition is logged, which is how genuine backend bugs become visible.
"""

from __future__ import annotations

import logging
import os
import time
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Optional
from core.gapless import TransitionOwner, engine_transaction

os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")

from PyQt6.QtCore import (
    QObject,
    QRunnable,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

from audio.equalizer import EqualizerController, EqualizerManager

if TYPE_CHECKING:  # avoids a hard import cycle with core.cache
    from core.cache import StreamInfo

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Playback state machine
# ---------------------------------------------------------------------------
class PlaybackState(IntEnum):
    """Playback states.

    Values match the historical ``STATE_*`` integers so existing UI code
    that compares against them keeps working, and they coincide with
    ``QMediaPlayer.PlaybackState`` for the first three members.
    """

    STOPPED = 0
    PLAYING = 1
    PAUSED = 2
    BUFFERING = 3

    def __str__(self) -> str:
        return self.name.lower()


# Legacy module-level constants. Kept because ``core/__init__.py``,
# ``audio/__init__.py`` and the UI all import them by name.
STATE_STOPPED: Final[int] = int(PlaybackState.STOPPED)
STATE_PLAYING: Final[int] = int(PlaybackState.PLAYING)
STATE_PAUSED: Final[int] = int(PlaybackState.PAUSED)
STATE_BUFFERING: Final[int] = int(PlaybackState.BUFFERING)

BACKEND_VLC: Final[str] = "vlc"
BACKEND_QT: Final[str] = "qt"

#: Transitions the engine will initiate itself. Backend-reported states
#: bypass this table (see :meth:`AudioEngine._set_state`).
_LEGAL_TRANSITIONS: Final[dict[PlaybackState, frozenset[PlaybackState]]] = {
    PlaybackState.STOPPED: frozenset({PlaybackState.BUFFERING, PlaybackState.PLAYING, PlaybackState.STOPPED}),
    PlaybackState.BUFFERING: frozenset({PlaybackState.PLAYING, PlaybackState.PAUSED, PlaybackState.STOPPED, PlaybackState.BUFFERING}),
    PlaybackState.PLAYING: frozenset({PlaybackState.PAUSED, PlaybackState.STOPPED, PlaybackState.BUFFERING, PlaybackState.PLAYING}),
    PlaybackState.PAUSED: frozenset({PlaybackState.PLAYING, PlaybackState.STOPPED, PlaybackState.BUFFERING, PlaybackState.PAUSED}),
}

# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------

#: Seek requests inside this window are merged into one backend call, so
#: dragging the progress bar issues a single seek instead of dozens.
SEEK_DEBOUNCE_MS: Final[int] = 60

#: After committing a seek the backend keeps reporting the *old* position
#: for a short while. Position updates are suppressed for this long so the
#: slider does not snap backwards before settling.
SEEK_GUARD_MS: Final[int] = 500

#: A reported position within this distance of the requested one means the
#: backend has caught up, ending the guard early.
SEEK_SETTLE_TOLERANCE_MS: Final[int] = 750

VLC_POLL_INTERVAL_MS: Final[int] = 200
VLC_STARTUP_OBSERVATION_MAX_MS: Final[int] = 1000
VLC_NETWORK_CACHING_MS: Final[int] = 1500


# ---------------------------------------------------------------------------
# libVLC import
# ---------------------------------------------------------------------------
try:  # pragma: no cover - environment dependent
    import vlc as _vlc  # type: ignore

    _VLC_AVAILABLE = True
    _VLC_STATE_MAP: dict[Any, PlaybackState] = {
        _vlc.State.NothingSpecial: PlaybackState.STOPPED,
        _vlc.State.Opening: PlaybackState.BUFFERING,
        _vlc.State.Buffering: PlaybackState.BUFFERING,
        _vlc.State.Playing: PlaybackState.PLAYING,
        _vlc.State.Paused: PlaybackState.PAUSED,
        _vlc.State.Stopped: PlaybackState.STOPPED,
        _vlc.State.Ended: PlaybackState.STOPPED,
    }
except Exception:  # ImportError, or OSError when libvlc.dll is absent
    _vlc = None  # type: ignore
    _VLC_AVAILABLE = False
    _VLC_STATE_MAP = {}


def _enum_value(flag: object) -> int:
    """PyQt6 enums are not ints; sip wrappers expose ``.value``."""
    raw = getattr(flag, "value", flag)
    try:
        return raw if isinstance(raw, int) else int(raw)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# Background metadata extraction
# ---------------------------------------------------------------------------
class _MetadataSignals(QObject):
    """Signal carrier for :class:`_MetadataTask`.

    ``QRunnable`` is not a ``QObject`` and cannot own signals, so the
    signals live here and the runnable holds a reference.
    """

    finished = pyqtSignal(str, dict)
    failed = pyqtSignal(str, str)


class _MetadataTask(QRunnable):
    """Read tags and embedded artwork from a local file, off the GUI thread.

    ``mutagen`` parses the file header synchronously; on a cold cache or a
    network drive that easily costs tens of milliseconds, which is exactly
    the micro-stutter that appeared on every track change when this ran
    inline.
    """

    def __init__(self, path: str, signals: _MetadataSignals, cache_covers: bool = True) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._path = path
        self._signals = signals
        self._cache_covers = cache_covers
        from utils.audio_cache import pin_if_cached
        self._lease = pin_if_cached(path)

    def run(self) -> None:  # pragma: no cover - requires mutagen + a real file
        try:
            try:
                data = self._extract()
            finally:
                if self._lease is not None:
                    self._lease.close()
        except Exception as exc:
            logger.debug("Metadata extraction failed for %s: %s", self._path, exc)
            try:
                self._signals.failed.emit(self._path, str(exc))
            except RuntimeError:
                pass  # receiver already destroyed during shutdown
            return
        try:
            self._signals.finished.emit(self._path, data)
        except RuntimeError:
            pass

    def _extract(self) -> dict[str, Any]:
        from mutagen import File as MutagenFile  # imported lazily: optional dependency

        result: dict[str, Any] = {
            "path": self._path,
            "title": "",
            "artist": "",
            "album": "",
            "duration_ms": 0,
            "cover_key": "",
        }

        audio = MutagenFile(self._path)
        if audio is None:
            return result

        info = getattr(audio, "info", None)
        if info is not None and getattr(info, "length", None):
            result["duration_ms"] = int(float(info.length) * 1000)

        tags = getattr(audio, "tags", None)
        if tags is not None:
            result["title"] = self._first_tag(audio, ("title", "TIT2", "\xa9nam"))
            result["artist"] = self._first_tag(audio, ("artist", "TPE1", "\xa9ART"))
            result["album"] = self._first_tag(audio, ("album", "TALB", "\xa9alb"))

        if self._cache_covers:
            art = self._embedded_art(audio)
            if art:
                from cache_manager import covers_cache

                cache = covers_cache()
                key = f"file://{self._path}"
                if cache.put(key, art) is not None:
                    result["cover_key"] = key

        return result

    @staticmethod
    def _first_tag(audio: Any, keys: tuple[str, ...]) -> str:
        """Return the first present tag value across container-specific keys."""
        for key in keys:
            try:
                value = audio.get(key)
            except Exception:
                continue
            if not value:
                continue
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            text = getattr(value, "text", value)
            if isinstance(text, (list, tuple)):
                text = text[0] if text else ""
            text = str(text).strip()
            if text:
                return text
        return ""

    @staticmethod
    def _embedded_art(audio: Any) -> Optional[bytes]:
        """Pull embedded artwork out of ID3, MP4 or FLAC containers."""
        # ID3 (APIC frames)
        try:
            tags = getattr(audio, "tags", None)
            if tags is not None and hasattr(tags, "getall"):
                frames = tags.getall("APIC")
                if frames:
                    return bytes(frames[0].data)
        except Exception:
            pass
        # MP4 / M4A ("covr" atom) — the format of the cached tracks here
        try:
            covr = audio.get("covr")
            if covr:
                return bytes(covr[0])
        except Exception:
            pass
        # FLAC / OGG picture blocks
        try:
            pictures = getattr(audio, "pictures", None)
            if pictures:
                return bytes(pictures[0].data)
        except Exception:
            pass
        return None


class MetadataExtractor(QObject):
    """Thread-pool front end for :class:`_MetadataTask`.

    Results arrive on the GUI thread via :attr:`metadata_ready`, because
    Qt queues signals across thread boundaries automatically.
    """

    metadata_ready = pyqtSignal(str, dict)
    metadata_failed = pyqtSignal(str, str)

    def __init__(self, parent: Optional[QObject] = None, max_threads: int = 2) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        # Tag reading is I/O bound; a couple of threads is plenty and
        # keeps the global pool free for the rest of the application.
        self._pool.setMaxThreadCount(max(1, max_threads))
        self._signals = _MetadataSignals()
        self._signals.finished.connect(self.metadata_ready)
        self._signals.failed.connect(self.metadata_failed)

    def request(self, path: str | os.PathLike[str]) -> bool:
        """Queue extraction for a local file. Returns False if unreadable."""
        try:
            resolved = Path(path)
            if not resolved.is_file():
                return False
        except OSError:
            return False
        self._pool.start(_MetadataTask(str(resolved), self._signals))
        return True

    def shutdown(self, timeout_ms: int = 2000) -> None:
        """Drop queued work and wait briefly for running tasks to finish."""
        try:
            self._pool.clear()
            self._pool.waitForDone(timeout_ms)
        except Exception as exc:
            logger.debug("Metadata pool shutdown: %s", exc)


# ---------------------------------------------------------------------------
# Audio engine
# ---------------------------------------------------------------------------
class AudioEngine(QObject):
    """Unified playback core. The UI talks to this object through signals only.

    Owns an :class:`EqualizerManager`. Under the VLC backend the engine
    binds it to the live media player so slider changes produce real
    equalization of the playing stream.
    """

    # -- signals (names and payload types preserved for existing callers) --
    position_changed = pyqtSignal(int)
    duration_changed = pyqtSignal(int)
    volume_changed = pyqtSignal(float)
    capabilities_changed = pyqtSignal()
    backend_changed = pyqtSignal(str)
    playback_state_changed = pyqtSignal(int)
    media_status_changed = pyqtSignal(int)
    status_changed = pyqtSignal(int)
    buffering = pyqtSignal(bool)
    stalled = pyqtSignal()
    playback_finished = pyqtSignal()
    error_occurred = pyqtSignal(str)
    source_failed = pyqtSignal(int, str)
    remote_stream_failed = pyqtSignal(int, str)
    log_message = pyqtSignal(str)
    source_changed = pyqtSignal(str)
    #: New: typed state changes, for code that wants the enum rather than an int.
    state_changed = pyqtSignal(PlaybackState)
    _vlc_started = pyqtSignal(int)
    _vlc_error = pyqtSignal(int)
    _vlc_time_ready = pyqtSignal(int)
    source_started = pyqtSignal(int)
    output_route_changed = pyqtSignal(str, object)
    native_retired = pyqtSignal(object, object)
    native_observed = pyqtSignal(object)
    playback_source_changed = pyqtSignal(object)
    #: New: ``(path, metadata_dict)`` from the background extractor.
    metadata_ready = pyqtSignal(str, dict)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def __init__(
        self,
        parent: QObject | None = None,
        equalizer_controller: Optional[EqualizerController] = None,
    ) -> None:
        super().__init__(parent)
        self._vlc_started.connect(self._on_vlc_started, Qt.ConnectionType.QueuedConnection)
        self._vlc_error.connect(self._on_vlc_error, Qt.ConnectionType.QueuedConnection)
        self._vlc_time_ready.connect(self._on_vlc_startup_position, Qt.ConnectionType.QueuedConnection)
        self._vlc_start_manager = None
        self._vlc_start_callback = None
        self._vlc_error_callback = None
        self._vlc_startup_callback = None
        self._vlc_startup_generation = None
        self._vlc_startup_seen_generation = None
        self._vlc_startup_deadline = 0.0
        self._vlc_startup_timer: Optional[QTimer] = None
        self._vlc_pause_requested = False
        self._vlc_levels_pending = False

        self._equalizer: EqualizerManager = (
            equalizer_controller if equalizer_controller is not None else EqualizerManager()
        )

        self._state: PlaybackState = PlaybackState.STOPPED
        self._current_title: str = ""
        self._current_url: str = ""
        self._volume: float = 0.8
        self._target_volume: float = 0.8
        self._muted = False
        self._fade_multiplier = 1.0
        self._fade_generation = 0
        self._source_error_reported = False
        self._eof_emitted = False
        self._current_info = None
        self._switching_source = False
        self._current_worker: Optional[QThread] = None
        self._resolve_token: Optional[int] = None
        self._closed = False

        # User volume/mute stay independent of the temporary fade multiplier.
        # Generations prevent outgoing UI timer callbacks changing a new source.
        self._fade_timer: Optional[QTimer] = None
        self._fading = False

        # -- seek coalescing ------------------------------------------
        self._pending_seek_ms: Optional[int] = None
        self._seek_guard_until: float = 0.0
        self._last_requested_seek_ms: int = 0
        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._seek_timer.setInterval(SEEK_DEBOUNCE_MS)
        self._seek_timer.timeout.connect(self._commit_seek)

        # -- volume enforcement ---------------------------------------
        self._volume_retries = 0
        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.timeout.connect(self._verify_volume)

        # -- background metadata --------------------------------------
        self._metadata = MetadataExtractor(self)
        self._metadata.metadata_ready.connect(self.metadata_ready)

        # -- Qt backend (always constructed, used as fallback) --------
        self._output = QAudioOutput(self)
        self._output.setVolume(self._volume)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._qt_wired = False
        self._connect_qt_player()

        # -- VLC backend ----------------------------------------------
        self._vlc_instance = None
        self._vlc_mp = None
        self._use_vlc = False
        self._vlc_poll_timer: Optional[QTimer] = None
        self._vlc_last_duration = 0
        self._qt_last_observed_position = 0
        self._source_generation = 0
        self._vlc_eof_armed = False
        self._transport_stopped = True
        self._active_failure_pending = False
        self._active_failure_reported = False
        self._confirmed_native_position = (0, 0.0, 0)
        self._vlc_progress_ms = 0
        self._vlc_progress_at = time.monotonic()
        self._vlc_eof_emitted = False

        self._native = None
        self._native_active = False
        self._native_terminal = None
        self._native_started = None
        self._native_last_values = None
        self._native_legacy_pending = None
        self._backend_policy = None
        self._native_unavailable_reason = None
        self._attempt_backend_identity = None
        self._init_vlc_backend()
        self._transport_source_ns = 0
        self._transport_signal = None
        self._transport_failure = {}
        from audio.transport_diagnostics import log_backend_selected
        log_backend_selected(self.backend)

    # ------------------------------------------------------------------
    # Public accessors
    # ------------------------------------------------------------------
    @property
    def equalizer(self) -> EqualizerManager:
        """The equalizer controller owned and wired by this engine."""
        return self._equalizer

    @property
    def backend(self) -> str:
        """Active backend name: ``"vlc"`` or ``"qt"``."""
        if getattr(self, "_native_active", False):
            return "native"
        return BACKEND_VLC if self._use_vlc else BACKEND_QT

    @property
    def player(self) -> QMediaPlayer:
        """The Qt player, exposed for legacy callers. Use with care."""
        return self._player

    @property
    def title(self) -> str:
        return self._current_title

    @property
    def state(self) -> PlaybackState:
        """Current playback state as an enum."""
        return self._state

    @property
    def metadata(self) -> MetadataExtractor:
        """Background metadata extractor, for callers wanting tag data."""
        return self._metadata

    def request_metadata(self, path: str | os.PathLike[str]) -> bool:
        """Queue background tag and cover extraction for a local file."""
        return self._metadata.request(path)

    # ------------------------------------------------------------------
    # State machine
    # ------------------------------------------------------------------
    def _set_state(self, new_state: PlaybackState, *, from_backend: bool = False) -> bool:
        """Transition to ``new_state``, emitting signals when it changes.

        Args:
            new_state: Target state.
            from_backend: True when the backend reported this state. Such
                transitions are always accepted — the backend knows what
                the hardware is doing — but an unexpected one is logged.
                Engine-initiated transitions that violate the table are
                rejected, which is what keeps illegal command sequences
                from reaching libVLC.

        Returns:
            True if the state changed.
        """
        if new_state == self._state:
            return False

        allowed = _LEGAL_TRANSITIONS.get(self._state, frozenset())
        if new_state not in allowed:
            if not from_backend:
                logger.warning(
                    "Rejected illegal state transition %s -> %s", self._state, new_state
                )
                return False
            logger.debug(
                "Backend reported unexpected transition %s -> %s", self._state, new_state
            )

        previous, self._state = self._state, new_state
        logger.debug("Playback state: %s -> %s", previous, new_state)

        if new_state == PlaybackState.PLAYING and from_backend:
            self._trace_playing()
        self.playback_state_changed.emit(int(new_state))
        self.state_changed.emit(new_state)
        self.buffering.emit(new_state == PlaybackState.BUFFERING)
        self.log_message.emit(f"{self.backend.upper()} state: {new_state}")
        return True

    def get_state(self) -> dict[str, Any]:
        """Plain-dict snapshot of playback state, for Discord RPC and others.

        Previously this method always fell into its own error branch,
        because it called ``equalizer.enabled()`` and
        ``equalizer.vlc_dsp_available()`` — neither of which existed — so
        Rich Presence reported a permanently stopped, untitled player.
        Both methods now exist on :class:`EqualizerManager`.
        """
        try:
            state = self._state
            dsp_active = (
                self._use_vlc and self._equalizer.vlc_dsp_available() and self._equalizer.enabled()
            )
            return {
                "state": int(state),
                "state_name": str(state),
                "is_playing": state == PlaybackState.PLAYING,
                "has_source": bool(self.has_source()),
                "title": str(self._current_title),
                "url": str(self._current_url),
                "position_ms": int(self.position()),
                "duration_ms": int(self.duration()),
                "backend": self.backend,
                "equalizer_enabled": bool(self._equalizer.enabled()),
                "preamp_db": float(self._equalizer.preamp()),
                "dsp_active": bool(dsp_active),
            }
        except Exception as exc:
            logger.warning("get_state() failed (non-fatal): %s", exc)
            return {
                "state": STATE_STOPPED,
                "state_name": "stopped",
                "is_playing": False,
                "has_source": False,
                "title": "",
                "url": "",
                "position_ms": 0,
                "duration_ms": 0,
                "backend": self.backend,
                "equalizer_enabled": False,
                "preamp_db": 0.0,
                "dsp_active": False,
            }

    # ------------------------------------------------------------------
    # Backend initialisation
    # ------------------------------------------------------------------
    def _route_native(self, url: str) -> bool:
        from audio.backend_policy import native_candidate, policy
        selected = policy(getattr(self, '_backend_policy', None))
        if selected == 'legacy':
            return False
        remote = url.startswith(('http://', 'https://'))
        if remote:
            info = self._current_info
            from audio.backend_policy import remote_candidate
            if not remote_candidate(info) or not hasattr(self, '_remote_preparation'):
                if selected == 'native':
                    self._report_source_error('Этот сетевой источник не поддерживается выбранным аудиодвижком.')
                    self._set_state(PlaybackState.STOPPED, from_backend=True)
                    return True
                return False
            from audio.backend_policy import certified_platform
            if not certified_platform() and selected == 'auto':
                return False
        elif not native_candidate(url):
            return False
        if selected == 'auto' and getattr(self, '_native_unavailable_reason', None):
            return False
        from audio.native_backend import NativeRustBackend, candidate
        if not remote and not candidate(url):
            return False
        if self._native is None:
            self._native = NativeRustBackend(self, check_runtime=True)
            self._native.observed.connect(self._on_native_snapshot)
            self._native.output_route_changed.connect(self.output_route_changed.emit)
            self._native.unsupported.connect(self._on_native_unsupported)
            self._native.failed.connect(self._on_native_failure)
            self._native.unavailable.connect(self._on_native_unavailable)
            self._native.accepted.connect(self._on_native_accepted)
            self._native.retired.connect(self._on_native_retired)
            self._native.terminal_retirement.connect(self.native_retired.emit)
            from PyQt6.QtCore import QCoreApplication
            app = QCoreApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self._native.shutdown)
        self._native.automatic_fallback = selected == 'auto'
        self._native.set_levels(self._target_volume * self._fade_multiplier, self._muted)
        self._native_active = True
        self._native_legacy_pending = None
        self._native_terminal = self._native_started = self._native_last_values = None
        if not remote:
            self.backend_changed.emit("native")
        self.log_message.emit("Native preparation selected")
        if hasattr(self, '_remote_preparation'):
            self._native.configure_remote(*self._remote_preparation)
        if remote:
            self._native.open_remote(self._current_info, self._source_generation)
        else:
            self._native.open_local(url, self._source_generation)
        return True

    def configure_remote(self, pool, resolver, invalidate=None):
        self._remote_preparation = (pool, resolver, invalidate)

    def set_backend_policy(self, value) -> None:
        """A preference affects the next Open; it never shuts down a live host."""
        self._backend_policy = value

    @property
    def backend_identity(self):
        """Committed identity, fixed until the next explicit playback attempt."""
        return getattr(self, '_attempt_backend_identity', None)

    @property
    def output_route_model(self):
        native = getattr(self, '_native', None)
        return native.output_route.model if native is not None else None

    def request_output_route(self, endpoint):
        if not self._native_active or self._native is None:
            return False
        self._native.output_route.request(endpoint)
        return True

    def _on_native_accepted(self, generation: int) -> None:
        if not self._closed and generation == self._source_generation and self._native_active:
            self._attempt_backend_identity = 'NATIVE'
            self.backend_changed.emit('native')

    def _on_native_unavailable(self, generation: int, code: str) -> None:
        if self._closed or generation != self._source_generation or not self._native_active:
            return
        self._native_unavailable_reason = code
        logger.warning('Native pre-Open rejected generation=%s code=%s; selecting Legacy', generation, code)
        self.log_message.emit('Native недоступен; выбран совместимый аудиодвижок (' + code + ')')
        self._on_native_unsupported(generation)

    def _on_native_retired(self) -> None:
        """Only a completed host join can release a fatal handoff barrier."""
        if self._closed:
            return
        pending = self._native_legacy_pending
        if pending is not None and pending[0] == self._source_generation:
            self._native_legacy_pending = None
            self._on_native_unsupported(self._source_generation)

    def _on_native_unsupported(self, generation: int) -> None:
        if self._closed or generation != self._source_generation or not self._native_active:
            return
        from audio.backend_policy import policy
        if (policy(getattr(self, '_backend_policy', None)) == 'native'
                and self._current_url.startswith(('http://', 'https://'))):
            self._on_native_failure(generation, 'UnsupportedNativeScope')
            return
        self._native_active = False
        self.backend_changed.emit(self.backend)
        # This is pre-Open capability routing, never fallback after native failure.
        if self._use_vlc:
            self._play_stream_vlc(self._current_url)
        else:
            self._play_stream_qt(self._current_url)
        self._schedule_volume_check()

    def _on_native_failure(self, generation: int, code: str) -> None:
        if self._closed or generation != self._source_generation or not self._native_active:
            return
        if code == 'PipeWireServerLost':
            # The vanished output backend cancels any pending automatic
            # continuation after retirement; restarting audio is a new intent.
            self._native_legacy_pending = None
        if self._native_legacy_pending is not None and code == 'RuntimeClosed':
            # Failure belongs to the outgoing host, not the incoming Legacy
            # source. Keep that source pending until joined fatal retirement.
            self._native_unavailable_reason = 'RetiredFatal'
            self._native.retire_failed_host()
            return
        backend = getattr(self, '_native', None)
        fatal = code in ('RuntimeClosed', 'PipeWireServerLost') or (code == 'BackendFailure' and backend is not None
                                            and backend.snapshot is None)
        if fatal and getattr(self, '_native_unavailable_reason', None) not in (
                'RetiredFatal', 'RetirementFailed'):
            # A prior source failure can suppress a duplicate UI error, but it
            # must never suppress retirement of a subsequently closed host.
            self._native_unavailable_reason = 'RetiredFatal'
            backend.retire_failed_host()
        key = (generation, "Failed")
        if self._native_terminal is not None and self._native_terminal[0] == generation:
            return
        self._native_terminal = key
        if code == 'NativeRetirementFailed':
            self._native_unavailable_reason = 'RetirementFailed'
        self._set_state(PlaybackState.STOPPED, from_backend=True)
        message = ("Звуковой сервер отключился. Воспроизведение остановлено. После восстановления звука перезапустите проигрыватель."
                   if code == 'PipeWireServerLost' else
                   "Формат этого сетевого источника пока не поддерживается выбранным аудиодвижком."
                   if code == 'UnsupportedNativeScope' else
                   "Не удалось воспроизвести источник. Повторите попытку или выберите другой трек.")
        self._report_source_error(message)
        # No source_failed/provider retry signal: it can trigger hidden transport failover.

    def _on_native_snapshot(self, generation: int, snap) -> None:
        if self._closed or generation != self._source_generation or not self._native_active:
            return
        self.native_observed.emit(snap)
        if generation != self._source_generation:
            return # Successor adoption already published the new logical play.
        pending = self._native_legacy_pending
        if pending is not None:
            from audio.native_backend import quiesced
            if quiesced(snap):
                self._native_legacy_pending = None
                self._on_native_unsupported(generation)
            return
        if self._transport_stopped and snap.state != "Closed":
            return
        capabilities = (snap.can_seek, getattr(snap, "timeline_confidence", None), snap.state)
        if capabilities != getattr(self, "_native_capabilities", None):
            self._native_capabilities = capabilities
            self.capabilities_changed.emit()
        if hasattr(snap, "volume"):
            previous_levels = (self._target_volume, self._muted)
            wanted = self._native._shared.get('levels')
            converged = (wanted is not None and
                         abs(wanted[0] - snap.volume) < 1e-6 and wanted[1] == snap.muted)
            if (converged or snap.failure) and self._fade_multiplier == 1.0:
                self._target_volume, self._muted = snap.volume, snap.muted
                if previous_levels != (self._target_volume, self._muted):
                    self.volume_changed.emit(self._target_volume)
        if snap.failure or snap.state == "Failed":
            self._on_native_failure(generation, snap.failure or "BackendFailure")
            return
        mapping = {"Playing": PlaybackState.PLAYING, "Paused": PlaybackState.PAUSED,
                   "Opening": PlaybackState.BUFFERING, "Ready": PlaybackState.BUFFERING,
                   "Seeking": PlaybackState.BUFFERING, "Ended": PlaybackState.STOPPED,
                   "Closed": PlaybackState.STOPPED, "OutputLost": PlaybackState.PAUSED}
        if getattr(snap, 'execution', None) in ('Rebuffering', 'RefreshingSource') and snap.state != 'Paused':
            self._set_state(PlaybackState.BUFFERING, from_backend=True)
        elif snap.state in mapping:
            self._set_state(mapping[snap.state], from_backend=True)
        if generation != self._source_generation or not self._native_active:
            return
        values = (snap.position_ns, snap.duration_ns, snap.duration_confidence)
        previous = self._native_last_values
        self._native_last_values = values
        if snap.position_ns is not None and (previous is None or values[0] != previous[0]):
            self._emit_position(snap.position_ns // 1_000_000)
        if generation != self._source_generation or not self._native_active:
            return
        if previous is None or values[1:] != previous[1:]:
            self.duration_changed.emit((snap.duration_ns or 0) // 1_000_000)
        if snap.state == "Playing" and self._native_started != generation:
            self._native_started = generation
            self.source_started.emit(generation)
        if snap.state == "Ended" and self._native_terminal is None:
            self._native_terminal = (generation, "Ended")
            self._last_completed_native_generation = snap.generation
            self.playback_finished.emit()

    def accept_successor(self, authority, info, snapshot):
        """Adopt one proven native logical transition; never Open/Stop the output."""
        if not self._native_active or self._closed:
            raise ValueError('SuccessorNativeBackendRequired')
        generation = self._source_generation + 1
        self._native.adopt_successor(authority, snapshot, generation)
        self._source_generation = generation
        self._current_info, self._current_url = info, info.url
        lease = getattr(self, '_audio_cache_lease', None)
        if lease is not None:
            lease.close()
            self._audio_cache_lease = None
        self._native_started = generation
        retired = getattr(self._native, '_retired', False)
        self._native_terminal = (generation, 'Failed') if retired else None
        self._native_last_values = None
        self._transport_stopped = retired
        if not retired:
            self._source_error_reported = self._active_failure_reported = self._eof_emitted = False
        self._seek_timer.stop()
        self._pending_seek_ms = None
        self._confirmed_native_position = ((snapshot.position_ns or 0) // 1_000_000,
                                           time.monotonic(), generation)
        self.source_started.emit(generation)
        self.duration_changed.emit((snapshot.duration_ns or 0) // 1_000_000)
        self._emit_position((snapshot.position_ns or 0) // 1_000_000)

    def accept_source_shift(self, source, transport=None):
        """Publish a native Committed source without starting a logical play."""
        from dataclasses import replace
        from core.canonical_tracks import Provider
        from core.playback_orchestration import transport_query
        remote = source.identity.provider != Provider.LOCAL
        if not self._native_active or self._current_info is None or (remote and transport is None):
            raise ValueError('SourceShiftActiveBindingRequired')
        url = transport.url if remote else source.identity.provider_id
        self._current_info = replace(self._current_info, url=url, query=transport_query(source.identity),
            remote_source=source if remote else None, transient_url=remote,
            http_headers=dict(transport.headers) if remote else {},
            webpage_url=transport_query(source.identity) if remote else '', cache_lease=None)
        lease = getattr(self, '_audio_cache_lease', None)
        if lease is not None:
            lease.close()
            self._audio_cache_lease = None
        self._current_url = url
        self.playback_source_changed.emit(source.identity)

    def _init_vlc_backend(self) -> None:
        if not _VLC_AVAILABLE:
            self._use_vlc = False
            msg = (
                "python-vlc not found — using the Qt/FFmpeg backend. The real DSP "
                "equalizer is unavailable. Install with: pip install python-vlc, and "
                "make sure VLC itself is installed system-wide."
            )
            logger.warning(msg)
            self.log_message.emit(msg)
            return

        try:
            self._vlc_instance = _vlc.Instance(
                "--no-video", "--quiet", "--intf=dummy", "--no-snapshot-preview"
            )
            if self._vlc_instance is None:
                raise RuntimeError("vlc.Instance() returned None")

            self._vlc_mp = self._vlc_instance.media_player_new()
            if self._vlc_mp is None:
                raise RuntimeError("media_player_new() returned None")

            self._equalizer.attach_vlc_player(self._vlc_mp)

            self._vlc_poll_timer = QTimer(self)
            self._vlc_poll_timer.setInterval(VLC_POLL_INTERVAL_MS)
            self._vlc_poll_timer.timeout.connect(self._poll_vlc)
            self._vlc_poll_timer.start()

            self._vlc_startup_timer = QTimer(self)
            self._vlc_startup_timer.setSingleShot(True)
            self._vlc_startup_timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._vlc_startup_timer.timeout.connect(self._on_vlc_startup_timeout)

            self._use_vlc = True
            msg = "Using the VLC backend — the real DSP equalizer is enabled."
            logger.info(msg)
            self.log_message.emit(msg)
        except Exception as exc:
            logger.warning("VLC backend init failed (%s); falling back to Qt/FFmpeg.", exc)
            self._equalizer.detach_vlc_backend()
            self._teardown_vlc()
            self._use_vlc = False
            self.log_message.emit(f"VLC unavailable ({exc}); using the Qt/FFmpeg backend.")

    def _connect_qt_player(self) -> None:
        if self._qt_wired:
            return
        player = self._player
        player.positionChanged.connect(self._on_qt_position)
        player.durationChanged.connect(self._on_qt_duration)
        player.playbackStateChanged.connect(self._on_qt_playback_state)
        player.mediaStatusChanged.connect(self._on_qt_media_status)
        player.errorOccurred.connect(self._on_qt_error)
        if hasattr(player, "bufferProgressChanged"):
            player.bufferProgressChanged.connect(self._on_qt_buffer_progress)
        self._qt_wired = True

    # ------------------------------------------------------------------
    # VLC polling
    # ------------------------------------------------------------------
    def _poll_vlc(self) -> None:
        """Translate libVLC's polled state into Qt signals."""
        if (getattr(self, "_vlc_startup_generation", None) is not None
                and time.monotonic() >= self._vlc_startup_deadline):
            self._cancel_vlc_startup()
        if getattr(self, "_native_active", False):
            return
        if not self._use_vlc or self._vlc_mp is None or self._closed or self._transport_stopped:
            return
        try:
            mp = self._vlc_mp
            generation = self._source_generation
            raw_state = mp.get_state()
            if raw_state != _vlc.State.Playing:
                self._cancel_vlc_startup()
            if raw_state == _vlc.State.Ended and not self._vlc_eof_armed:
                return
            if raw_state in (_vlc.State.Playing, _vlc.State.Paused):
                self._vlc_eof_armed = True

            duration_ms = max(0, int(mp.get_length()))
            if duration_ms != self._vlc_last_duration:
                self._vlc_last_duration = duration_ms
                self.duration_changed.emit(duration_ms)
            if generation != self._source_generation or self._transport_stopped:
                return

            position_ms = max(0, int(mp.get_time()))
            self._emit_position(position_ms)
            if generation != self._source_generation or self._transport_stopped:
                return

            # A real truncated HTTP response can leave libVLC in Playing with
            # time frozen at zero and no EncounteredError. Reuse this existing
            # poll; do not add a permanent watchdog thread or timer.
            now = time.monotonic()
            if (raw_state != _vlc.State.Playing or self._seek_guard_until
                    or self._pending_seek_ms is not None):
                self._vlc_progress_ms, self._vlc_progress_at = position_ms, now
            elif position_ms != self._vlc_progress_ms:
                self._vlc_progress_ms, self._vlc_progress_at = position_ms, now
            elif now - self._vlc_progress_at >= 8.0:
                if self._emit_active_remote_failure("stall", allow_no_progress=True):
                    return

            if raw_state == _vlc.State.Error:
                from audio.transport_diagnostics import observe_signal
                observe_signal(self, "BACKEND_ERROR_SIGNAL")
                if self._emit_active_remote_failure("backend"):
                    return
                self._fallback_to_qt(self._current_url, "VLC не смог воспроизвести источник")
                return
            if raw_state == _vlc.State.Ended and self._unexpected_remote_eof(position_ms, duration_ms):
                from audio.transport_diagnostics import observe_signal
                observe_signal(self, "BACKEND_EOF_SIGNAL")
                self._emit_active_remote_failure("early_eof")
                return
            mapped = _VLC_STATE_MAP.get(raw_state, PlaybackState.STOPPED)
            if self._set_state(mapped, from_backend=True):
                if generation != self._source_generation or self._transport_stopped:
                    return
                if mapped == PlaybackState.PLAYING:
                    self._vlc_levels_pending = False
                    self._restore_audio_levels()
                # Kept for backwards compatibility: these two signals have
                # always carried playback-state codes under VLC (and Qt
                # MediaStatus codes under Qt). New code should use
                # ``state_changed``/``media_status_changed`` respectively.
                self.media_status_changed.emit(int(mapped))
                self.status_changed.emit(int(mapped))

            if generation != self._source_generation or self._transport_stopped:
                return
            if (mapped in (PlaybackState.PLAYING, PlaybackState.PAUSED)
                    and getattr(self, "_vlc_levels_pending", False)):
                # Publishing native Playing alone must not restore levels;
                # retain restoration on an actual backend poll/time observation.
                self._vlc_levels_pending = False
                self._restore_audio_levels()
            if position_ms > 0 and not self._seek_guard_until and mapped == PlaybackState.PLAYING:
                self._cancel_vlc_startup()
            self._trace_backend_progress(position_ms)
            if raw_state == _vlc.State.Ended and not self._vlc_eof_emitted:
                self._vlc_eof_emitted = True
                self.log_message.emit("End of media")
                if generation == self._source_generation and not self._transport_stopped:
                    self.playback_finished.emit()
            elif raw_state in (_vlc.State.Playing, _vlc.State.Paused):
                self._vlc_eof_emitted = False
        except Exception as exc:
            logger.warning("VLC poll error (non-fatal): %s", exc)

    def _on_vlc_started(self, generation: int) -> None:
        if getattr(self, "_native_active", False):
            return
        if generation == self._source_generation and self._use_vlc and not self._closed and not self._transport_stopped:
            self._vlc_eof_armed = True
            self._trace_playing()
            mp = getattr(self, "_vlc_mp", None)
            if mp is not None and not getattr(self, "_vlc_pause_requested", False):
                try:
                    playing = mp.get_state() == _vlc.State.Playing
                except Exception as exc:
                    logger.debug("Cannot verify VLC Playing: %s", type(exc).__name__)
                    playing = False
                if playing:
                    if self._state != PlaybackState.PLAYING:
                        # Keep mixer readiness independent of the earlier UI
                        # state, including reentrant volume/mute subscribers.
                        self._vlc_levels_pending = True
                    changed = self._set_state(PlaybackState.PLAYING, from_backend=True)
                    if (generation != self._source_generation or not self._use_vlc
                            or self._closed or self._transport_stopped or self._vlc_pause_requested):
                        return
                    if changed:
                        self.media_status_changed.emit(int(PlaybackState.PLAYING))
                        if (generation != self._source_generation or self._transport_stopped
                                or not self._use_vlc or self._vlc_pause_requested):
                            return
                        self.status_changed.emit(int(PlaybackState.PLAYING))
                    if (generation != self._source_generation or self._transport_stopped
                            or not self._use_vlc or self._vlc_pause_requested):
                        return
                    self._arm_vlc_startup(generation)
            self.source_started.emit(generation)

    def _arm_vlc_startup(self, generation: int) -> None:
        """Observe only startup; normal polling remains at its original cadence."""
        if generation == self._vlc_startup_seen_generation:
            return  # Resume/duplicate Playing must not reopen a startup window.
        self._vlc_startup_seen_generation = generation
        if (self._vlc_startup_timer is None or self._vlc_start_manager is None
                or self._vlc_pause_requested or self._pending_seek_ms is not None
                or self._seek_guard_until):
            return
        self._vlc_startup_generation = generation
        self._vlc_startup_deadline = time.monotonic() + VLC_STARTUP_OBSERVATION_MAX_MS / 1000
        def position_ready(_event):
            # Native thread: no libVLC calls and no widgets. Read fresh time in Qt.
            if _event.u.new_time <= 0:
                return
            try:
                self._vlc_time_ready.emit(generation)
            except (RuntimeError, ReferenceError):
                return
        self._vlc_startup_callback = position_ready
        try:
            if self._vlc_start_manager.event_attach(_vlc.EventType.MediaPlayerTimeChanged, position_ready) != 0:
                raise RuntimeError("Cannot observe startup time")
            self._vlc_startup_timer.start(VLC_STARTUP_OBSERVATION_MAX_MS)
        except Exception as exc:
            logger.debug("Startup observer unavailable: %s", type(exc).__name__)
            self._cancel_vlc_startup()  # Optional observer; normal polling still works.

    def _cancel_vlc_startup(self) -> None:
        self._vlc_startup_generation = None  # Invalidate queued callbacks first.
        self._vlc_startup_deadline = 0.0
        timer = getattr(self, "_vlc_startup_timer", None)
        if timer is not None:
            timer.stop()
        callback = getattr(self, "_vlc_startup_callback", None)
        self._vlc_startup_callback = None
        manager = getattr(self, "_vlc_start_manager", None)
        if callback is not None and manager is not None:
            try:
                manager.event_detach(_vlc.EventType.MediaPlayerTimeChanged)
            except Exception as exc:
                logger.debug("Cannot detach startup observer: %s", type(exc).__name__)

    def _on_vlc_startup_timeout(self) -> None:
        if self._vlc_startup_generation is None:
            return
        remaining = self._vlc_startup_deadline - time.monotonic()
        if remaining > 0:
            # An old/early timeout cannot close a newer source's window.
            self._vlc_startup_timer.start(max(1, int(remaining * 1000) + 1))
        else:
            self._cancel_vlc_startup()

    def _on_vlc_startup_position(self, generation: int) -> None:
        if getattr(self, "_native_active", False):
            return
        if (generation != self._source_generation or generation != self._vlc_startup_generation
                or not self._use_vlc or self._closed or self._transport_stopped
                or self._vlc_pause_requested or self._pending_seek_ms is not None or self._seek_guard_until):
            return
        # Existing authoritative position, seek, state and EOF guards apply.
        self._poll_vlc()

    def _on_vlc_error(self, generation: int) -> None:
        if getattr(self, "_native_active", False):
            return
        if (generation == self._source_generation and self._use_vlc
                and not self._closed and not self._transport_stopped):
            from audio.transport_diagnostics import observe_signal
            observe_signal(self, "BACKEND_ERROR_SIGNAL")
            if self._emit_active_remote_failure("backend"):
                return
            # libVLC can leave Error for Ended before the next poll. The native
            # event is authoritative; pre-start Ended alone is still stale-safe.
            self._fallback_to_qt(self._current_url, "VLC не смог воспроизвести источник")

    def _detach_vlc_start_event(self) -> None:
        self._cancel_vlc_startup()
        if self._vlc_start_manager is not None:
            try:
                self._vlc_start_manager.event_detach(_vlc.EventType.MediaPlayerPlaying)
                self._vlc_start_manager.event_detach(_vlc.EventType.MediaPlayerEncounteredError)
            except Exception as exc:
                logger.debug("Cannot detach VLC start observer: %s", exc)
            self._vlc_start_manager = None
            self._vlc_start_callback = None
            self._vlc_error_callback = None

    def _watch_vlc_start(self) -> None:
        self._detach_vlc_start_event()
        if not hasattr(self._vlc_mp, "event_manager"):
            return
        generation = self._source_generation
        def started(_event):
            # libVLC thread: emit only; lifetime/state validation runs in Qt.
            try:
                self._vlc_started.emit(generation)
            except (RuntimeError, ReferenceError):
                return
        def failed(_event):
            try:
                self._vlc_error.emit(generation)
            except (RuntimeError, ReferenceError):
                return
        manager = self._vlc_mp.event_manager()
        if manager.event_attach(_vlc.EventType.MediaPlayerPlaying, started) != 0:
            raise RuntimeError("Cannot observe VLC playback start")
        self._vlc_start_manager = manager
        self._vlc_start_callback = started
        if manager.event_attach(_vlc.EventType.MediaPlayerEncounteredError, failed) != 0:
            self._detach_vlc_start_event()
            raise RuntimeError("Cannot observe VLC playback error")
        self._vlc_error_callback = failed

    # ------------------------------------------------------------------
    # Position reporting and seeking
    # ------------------------------------------------------------------
    def _emit_position(self, position_ms: int) -> None:
        """Emit a position update unless a recent seek makes it stale.

        Both backends keep reporting the pre-seek position for a short
        while after a seek is issued. Forwarding those values made the
        progress slider jump backwards and then forwards again, and when
        the user was still dragging it fought the drag. Updates are
        therefore suppressed until the backend reports a position near the
        requested one, or the guard window expires.
        """
        settling_seek = bool(self._seek_guard_until)
        if self._seek_guard_until:
            near_target = abs(position_ms - self._last_requested_seek_ms) <= SEEK_SETTLE_TOLERANCE_MS
            if near_target:
                self._seek_guard_until = 0.0
            elif time.monotonic() < self._seek_guard_until:
                return
            else:
                logger.debug("Seek guard expired before the backend caught up")
                self._seek_guard_until = 0.0
        if (position_ms >= 0 and self._state == PlaybackState.PLAYING
                and not self._transport_stopped):
            previous, observed_at, generation = self._confirmed_native_position
            now = time.monotonic()
            # Qt/FFmpeg may report the declared duration as its final position
            # after a truncated response. That one jump is not decoded progress.
            implausible_jump = (bool(getattr(self._current_info, "transient_url", False))
                                and not settling_seek and generation == self._source_generation
                                and observed_at > 0 and position_ms - previous >
                                max(3000, int((now - observed_at) * 2000) + 2000))
            if not implausible_jump:
                self._confirmed_native_position = (position_ms, now, self._source_generation)
        self.position_changed.emit(position_ms)

    def confirmed_position(self) -> tuple[int, float, int]:
        """Last backend-observed position, excluding synthetic seek/slider updates."""
        return self._confirmed_native_position

    def can_seek_current(self) -> bool:
        if getattr(self, "_native_active", False):
            snap = self._native.snapshot
            return bool(snap and snap.can_seek and snap.state in ("Playing", "Paused", "Seeking"))
        if self._use_vlc and self._vlc_mp is not None:
            try:
                return bool(self._vlc_mp.is_seekable())
            except Exception:
                return False
        return not self._player.source().isEmpty()

    def _unexpected_remote_eof(self, position_ms: int, duration_ms: int) -> bool:
        info = self._current_info
        expected = max(duration_ms, int(getattr(info, "duration_s", 0) * 1000))
        if self._confirmed_native_position[2] == self._source_generation:
            position_ms = self._confirmed_native_position[0]
        return bool(info and getattr(info, "transient_url", False)
                    and self._confirmed_native_position[2] == self._source_generation
                    and self._confirmed_native_position[0] > 0 and expected > 0
                    and expected - position_ms > max(15000, int(expected * .05)))

    def _emit_active_remote_failure(self, reason: str, *, allow_no_progress: bool = False) -> bool:
        """Publish a single active remote failure; teardown errors are ignored."""
        info = self._current_info
        if (self._closed or self._switching_source or self._transport_stopped
                or self._active_failure_reported or info is None
                or not getattr(info, "transient_url", False)
                or self._confirmed_native_position[2] != self._source_generation
                or (self._confirmed_native_position[0] <= 0 and not allow_no_progress)):
            return False
        generation = self._source_generation
        from audio.transport_diagnostics import failure_snapshot, observe_signal
        if reason == "stall":
            observe_signal(self, "STALL_DETECTED")
        self._transport_failure = failure_snapshot(self, reason)
        self._active_failure_reported = True
        self._active_failure_pending = True
        try:
            self.stop()
            self.remote_stream_failed.emit(generation, reason)
        finally:
            self._active_failure_pending = False
        return True

    @engine_transaction()
    def seek_ms(self, position_ms: int, *, immediate: bool = False) -> None:
        """Seek to ``position_ms``.

        Rapid calls (a slider drag) are coalesced: only the final position
        within :data:`SEEK_DEBOUNCE_MS` reaches the backend. This is what
        prevents the race where several in-flight seeks resolve out of
        order and playback lands somewhere the user never asked for.

        The UI is updated immediately so the slider still tracks the drag.

        Args:
            position_ms: Target position; negative values clamp to 0.
            immediate: Bypass debouncing, for programmatic seeks such as
                restoring a saved position.
        """
        position_ms = max(0, int(position_ms))
        if getattr(self, "_native_active", False):
            if self.can_seek_current():
                self._pending_seek_ms = position_ms
                if immediate:
                    self._seek_timer.stop()
                    self._commit_seek()
                elif not self._seek_timer.isActive():
                    self._seek_timer.start()
            return

        if not self.has_source():
            logger.debug("Ignoring seek with no media loaded")
            return
        if self._state == PlaybackState.STOPPED:
            logger.debug("Ignoring seek while stopped")
            return

        duration = self.duration()
        if duration > 0:
            position_ms = min(position_ms, duration)

        self._cancel_vlc_startup()
        self._pending_seek_ms = position_ms
        self.position_changed.emit(position_ms)  # keep the slider responsive

        if immediate:
            self._seek_timer.stop()
            self._commit_seek()
        elif not self._seek_timer.isActive():
            self._seek_timer.start()

    def _commit_seek(self) -> None:
        """Send the coalesced seek to the backend and flush stale state."""
        position_ms = self._pending_seek_ms
        self._pending_seek_ms = None
        if position_ms is None or self._closed:
            return

        if getattr(self, "_native_active", False):
            self._native.seek_ns(position_ms * 1_000_000)
            return
        self._last_requested_seek_ms = position_ms
        self._seek_guard_until = time.monotonic() + (SEEK_GUARD_MS / 1000.0)

        # Flush any DSP state we actually own. libVLC and Qt flush their
        # own decode buffers on seek, but a Python-side filter cascade
        # would otherwise carry pre-seek samples across the discontinuity
        # and ring audibly.
        self._reset_dsp_state()

        try:
            if self._use_vlc and self._vlc_mp is not None:
                if not self._vlc_mp.is_seekable():
                    logger.info("Current media is not seekable; ignoring seek")
                    self._seek_guard_until = 0.0
                    return
                self._vlc_mp.set_time(int(position_ms))
            else:
                self._qt_last_observed_position = int(position_ms)
                self._player.setPosition(int(position_ms))
            logger.debug("Seeked to %d ms", position_ms)
        except Exception as exc:
            self._seek_guard_until = 0.0
            logger.warning("Seek to %d ms failed: %s", position_ms, exc)
            self.error_occurred.emit(f"Seek failed: {exc}")

    def _reset_dsp_state(self) -> None:
        """Clear filter memory in any Python-side DSP backend."""
        try:
            backend = self._equalizer.backend()
            reset = getattr(backend, "reset_state", None)
            if callable(reset):
                reset()
        except Exception as exc:
            logger.debug("DSP reset skipped: %s", exc)

    # ------------------------------------------------------------------
    # Source / transport
    # ------------------------------------------------------------------
    def has_source(self) -> bool:
        if getattr(self, "_native_active", False):
            return bool(self._current_url)
        if self._use_vlc:
            return bool(self._current_url) and self._vlc_mp is not None and self._vlc_mp.get_media() is not None
        return not self._player.source().isEmpty()

    def position(self) -> int:
        if getattr(self, "_native_active", False):
            snap = self._native.snapshot
            return (snap.position_ns or 0) // 1_000_000 if snap else 0
        if self._use_vlc and self._vlc_mp is not None:
            try:
                return max(0, int(self._vlc_mp.get_time()))
            except Exception:
                return 0
        return int(self._player.position())

    def source_generation(self) -> int:
        """Identity of a load/restart; pause, resume and seek keep the same value."""
        return self._source_generation

    def transport_diagnostics(self) -> dict:
        """Latest active-source failure only; fixed schema and no media URL."""
        record = getattr(self, "_transport_failure", {})
        return dict(record) if record and record.get("generation") == self.source_generation() else {}

    def duration(self) -> int:
        if getattr(self, "_native_active", False):
            snap = self._native.snapshot
            return (snap.duration_ns or 0) // 1_000_000 if snap else 0
        if self._use_vlc and self._vlc_mp is not None:
            try:
                return max(0, int(self._vlc_mp.get_length()))
            except Exception:
                return 0
        return int(self._player.duration())

    def _trace_event(self, name: str, **fields) -> None:
        from core.playback_trace import event
        info = getattr(self, "_current_info", None)
        fields.setdefault("generation", getattr(self, "_source_generation", 0))
        fields.setdefault("backend_code", 1 if getattr(self, "_use_vlc", False) else 2)
        if name == "SOURCE_ACCEPTED":
            from audio.transport_diagnostics import backend_identity
            logger.info("SOURCE_ACCEPTED backend=%s generation=%s monotonic_ns=%s",
                        backend_identity(self.backend), fields["generation"], time.monotonic_ns())
        event(name, getattr(self, "_trace_attempt", 0),
              getattr(info, "cache_key", ""), **fields)

    def _trace_playing(self) -> None:
        if not getattr(self, "_trace_playing_sent", False):
            self._trace_playing_sent = True
            self._trace_event("ENGINE_PLAYING_STATE")

    def _trace_backend_progress(self, position: int) -> None:
        # Called only from native position observations, not optimistic seek UI.
        if (getattr(self, "_trace_progress_sent", False) or self._state != PlaybackState.PLAYING
                or position <= 0 or time.monotonic() < self._seek_guard_until):
            return
        self._trace_progress_sent = True
        self._trace_event("FIRST_POSITION_ADVANCE", position_ms=position)

    @engine_transaction(TransitionOwner.PLAY)
    def play_stream(self, info: "StreamInfo", *, fade_in: bool = False) -> None:
        """Load and start a resolved stream.

        Tear-down order matters: cancel the resolver, kill any running
        crossfade, hard-stop the previous decoder, and only then touch the
        new media object. Skipping the crossfade cancellation used to
        leave a fade-out running into the new track until it reached
        silence.
        """
        if self._closed:
            return
        url = getattr(info, "url", "")
        if not url:
            self.error_occurred.emit("Empty stream URL")
            return

        from audio.backend_policy import local_path
        normalized = local_path(url)
        if normalized is not None:
            url = normalized

        from utils.audio_cache import pin, pin_if_cached
        next_lease = None
        if not url.startswith(('http://','https://')):
            try:
                next_lease = pin(url) if getattr(info, 'cache_lease', None) is not None else pin_if_cached(url)
            except (OSError, ValueError) as exc:
                self.error_occurred.emit(str(exc))
                return
        title = getattr(info, "title", "") or getattr(info, "query", "") or "Unknown"
        logger.info("Switching to track: %s", title)
        logger.debug("Resolved playable source (URL omitted)")

        self._cancel_current_worker()
        self.cancel_fade()
        if fade_in:
            self.set_fade_multiplier(0.0)

        # Drop any queued seek belonging to the outgoing track, otherwise
        # it would fire against the new one.
        self._seek_timer.stop()
        self._pending_seek_ms = None
        self._seek_guard_until = 0.0

        self._volume_timer.stop()
        self._cancel_vlc_startup()
        self._vlc_startup_seen_generation = None
        self._vlc_pause_requested = False
        self._vlc_levels_pending = False
        self._source_generation += 1
        self._attempt_backend_identity = None
        self._active_failure_reported = False
        self._confirmed_native_position = (0, 0.0, self._source_generation)
        self._vlc_progress_ms = 0
        self._vlc_progress_at = time.monotonic()
        self._vlc_eof_armed = False
        self._transport_stopped = False
        self._switching_source = True
        try:
            self._stop_previous_stream()
        finally:
            self._switching_source = False
        previous_lease = getattr(self, '_audio_cache_lease', None)
        self._audio_cache_lease = next_lease
        if previous_lease is not None:
            previous_lease.close()
        self._source_error_reported = False
        self._eof_emitted = False
        self._current_info = info
        from audio.transport_diagnostics import mark_source
        mark_source(self)
        from core.playback_trace import request_id
        attempt = getattr(info, "play_request_id", 0)
        # Repeat/restart is a fresh attempt even when reusing the same payload.
        self._trace_attempt = attempt if attempt and attempt != getattr(self, "_trace_source_attempt", None) else request_id()
        self._trace_source_attempt = attempt
        self._trace_playing_sent = False
        self._trace_progress_sent = False
        if self._trace_attempt != attempt:
            self._trace_event("PLAY_REQUEST")
        self._trace_event("ENGINE_MEDIA_START")
        self._reset_dsp_state()
        self._set_state(PlaybackState.BUFFERING)
        self._restore_audio_levels()

        self._current_title = title
        self._current_url = url
        self._vlc_last_duration = 0
        self._qt_last_observed_position = 0
        self.position_changed.emit(0)
        self.duration_changed.emit(0)
        self.source_changed.emit(self._current_title)
        self.log_message.emit(f"Load ({self.backend}): {self._current_title}")
        self._set_state(PlaybackState.BUFFERING)

        # Local files carry tags; fetch them off-thread so the UI does not
        # stutter on the track change.
        if not url.startswith(("http://", "https://")):
            self._metadata.request(url)

        try:
            if getattr(self, '_native_unavailable_reason', None) == 'RetirementFailed':
                self._report_source_error('Аудиодвижок не завершил остановку. Перезапустите приложение.')
                self._set_state(PlaybackState.STOPPED, from_backend=True)
                return
            if self._route_native(url):
                return
            if getattr(self, "_native", None) is not None and self._native_active:
                self._native_legacy_pending = (self._source_generation, url)
                self._native.stop_for(self._source_generation)
                if not self._native.has_runtime:
                    self._native_legacy_pending = None
                    self._on_native_unsupported(self._source_generation)
                return
            if self._use_vlc:
                self._play_stream_vlc(url)
            else:
                self._play_stream_qt(url)
            self._schedule_volume_check()
        except Exception as exc:
            logger.error("play_stream failed: %s", exc)
            self._report_source_error(str(exc))
            self._set_state(PlaybackState.STOPPED, from_backend=True)

    def _stop_previous_stream(self) -> None:
        """Hard-stop the previous decoder before loading new media."""
        if getattr(self, "_native", None) is not None and self._native_active:
            self._native.command("stop")
        if self._use_vlc and self._vlc_mp is not None:
            try:
                self._vlc_mp.stop()
            except Exception as exc:
                logger.warning("VLC stop() error: %s", exc)
        try:
            self._player.stop()
        except Exception as exc:
            logger.debug("Qt stop() error: %s", exc)

    def _play_stream_qt(self, url: str) -> None:
        if any(k.lower() in {'authorization', 'cookie', 'proxy-authorization'} for k in getattr(self._current_info, 'http_headers', {})):
            self._report_source_error('Для этого источника нужна авторизация, недоступная в выбранном аудиодвижке.')
            self._set_state(PlaybackState.STOPPED, from_backend=True)
            return
        self._player.stop()
        qurl = QUrl(url) if url.startswith(("http://", "https://")) else QUrl.fromLocalFile(url)
        if not qurl.isValid():
            self._report_source_error("Invalid playable URL")
            self._set_state(PlaybackState.STOPPED, from_backend=True)
            return
        self._player.setSource(qurl)
        self._trace_event("SOURCE_ACCEPTED")
        self._trace_event("ENGINE_MEDIA_READY")
        self._restore_audio_levels()
        self._trace_event("ENGINE_PLAY_CALL")
        self._player.play()
        self._attempt_backend_identity = 'LEGACY_QT'
        logger.debug("Qt playback started at volume %.2f", self._volume)

    def _play_stream_vlc(self, url: str) -> None:
        if any(k.lower() in {'authorization', 'cookie', 'proxy-authorization'} for k in getattr(self._current_info, 'http_headers', {})):
            self._report_source_error('Для этого источника нужна авторизация, недоступная в выбранном аудиодвижке.')
            self._set_state(PlaybackState.STOPPED, from_backend=True)
            return
        if self._vlc_instance is None or self._vlc_mp is None:
            self._fallback_to_qt(url, "VLC backend unavailable")
            return

        self._vlc_eof_emitted = False
        try:
            self._vlc_mp.stop()
        except Exception as exc:
            logger.warning("VLC stop before load failed: %s", exc)

        media = None
        try:
            media = self._vlc_instance.media_new(url)
            if media is None:
                raise RuntimeError("vlc.media_new() returned None")

            # Network caching smooths out yt-dlp-resolved HTTP streams.
            media.add_option(f":network-caching={VLC_NETWORK_CACHING_MS}")
            headers = getattr(self._current_info, "http_headers", {})
            for name, option in (("user-agent", "http-user-agent"), ("referer", "http-referrer")):
                value = next((str(v) for k, v in headers.items() if k.lower() == name), "")
                if value:
                    if any(c in value for c in "\r\n\x00"):
                        raise ValueError("Invalid HTTP header value")
                    media.add_option(f":{option}={value}")
            self._vlc_mp.set_media(media)
            self._trace_event("SOURCE_ACCEPTED")
            self._trace_event("ENGINE_MEDIA_READY")
            # A short track can start and end between two 200 ms polls.
            self._watch_vlc_start()

            # The equalizer must be re-applied after a media change or
            # libVLC drops the curve for the new stream.
            try:
                self._equalizer.reattach_vlc_player(self._vlc_mp)
            except Exception as exc:
                logger.warning("Failed to re-attach the equalizer: %s", exc)

            self._trace_event("ENGINE_PLAY_CALL")
            if self._vlc_mp.play() == -1:
                raise RuntimeError("VLC.play() returned -1")
            self._attempt_backend_identity = 'LEGACY_VLC'
            self._restore_audio_levels()
            logger.debug("VLC playback started at volume %d", self._vlc_volume_int())
        except Exception as exc:
            logger.warning("VLC play failed (%s); falling back to Qt.", exc)
            self._fallback_to_qt(url, f"Ошибка VLC: {exc}; источник передан Qt")
        finally:
            # libvlc_media_new_location returns a media with refcount 1;
            # set_media takes its own reference, so ours must be dropped
            # or every track leaks a media object.
            if media is not None:
                try:
                    media.release()
                except Exception as exc:
                    logger.warning("VLC media release failed: %s", exc)

    def _report_source_error(self, message: str) -> None:
        if self._source_error_reported:
            return
        self._source_error_reported = True
        self._trace_event("PLAYBACK_FAILED")
        logger.error("Playback source failed: %s", message)
        self.error_occurred.emit(message)
        self.log_message.emit(message)

    def _fallback_to_qt(self, url: str, reason: str) -> None:
        committed = getattr(self, '_attempt_backend_identity', None) == 'LEGACY_VLC'
        # Once failed, VLC stays disabled for this engine instance. A future
        # explicit reinitialization may restore it; source changes do not.
        self._use_vlc = False
        self._equalizer.detach_vlc_backend()
        self._teardown_vlc()
        self.backend_changed.emit(BACKEND_QT)
        self._qt_fallback_generation = self._source_generation
        self._report_source_error(reason)
        if committed:
            # A committed playback attempt never silently changes transport.
            # Future explicit Opens can use Qt after this VLC retirement.
            self._set_state(PlaybackState.STOPPED, from_backend=True)
            return
        self._set_state(PlaybackState.BUFFERING, from_backend=True)
        try:
            self._play_stream_qt(url)
        except Exception as exc:
            logger.exception("Qt fallback failed")
            self._emit_fallback_failure(str(exc))
            self._report_source_error(str(exc))
            self._set_state(PlaybackState.STOPPED, from_backend=True)

    def restart(self) -> None:
        """Reload the current source even when EOF has put transport in STOPPED."""
        if self._current_info is not None:
            self.play_stream(self._current_info)

    def play(self) -> None:
        if getattr(self, "_native_active", False):
            self._transport_stopped = False
            self._native.command("resume")
            return
        if not self.has_source():
            self.error_occurred.emit("No source loaded")
            return
        if self._state == PlaybackState.PLAYING:
            return
        self._transport_stopped = False
        if self._use_vlc and self._vlc_mp is not None:
            try:
                self._vlc_pause_requested = False
                if self._vlc_mp.play() == -1:
                    raise RuntimeError("VLC.play() returned -1")
                return
            except Exception as exc:
                self._fallback_to_qt(self._current_url, f"Ошибка запуска VLC: {exc}")
                return
        self._player.play()

    def pause(self) -> None:
        if getattr(self, "_native_active", False):
            self._native.command("pause")
            return
        self.cancel_fade()
        if self._state not in (PlaybackState.PLAYING, PlaybackState.BUFFERING):
            logger.debug("Ignoring pause in state %s", self._state)
            return
        if self._use_vlc and self._vlc_mp is not None:
            try:
                self._vlc_pause_requested = True
                self._cancel_vlc_startup()
                # pause() toggles VLC; rapid repeated Pause must be idempotent.
                self._vlc_mp.set_pause(1)
                return
            except Exception as exc:
                self._report_source_error(f"VLC pause failed: {exc}")
                return
        self._player.pause()

    def toggle(self) -> None:
        if self.is_playing():
            self.pause()
        else:
            self.play()

    @engine_transaction(terminal=True)
    def stop(self) -> None:
        if getattr(self, "_native_active", False):
            self._transport_stopped = True
            self._native_legacy_pending = None
            self._native.stop_for(self._source_generation)
            self._seek_timer.stop()
            self._pending_seek_ms = None
            if not self._native.has_runtime:
                self._set_state(PlaybackState.STOPPED, from_backend=True)
            return
        self._transport_stopped = True
        self._cancel_vlc_startup()
        self._vlc_eof_armed = False
        self.cancel_fade()
        self._seek_timer.stop()
        self._pending_seek_ms = None
        self._seek_guard_until = 0.0
        self._reset_dsp_state()
        if self._use_vlc and self._vlc_mp is not None:
            try:
                self._vlc_mp.stop()
            except Exception as exc:
                logger.warning("VLC stop() failed: %s", exc)
        try:
            self._player.stop()
        except Exception as exc:
            logger.debug("Qt stop() failed: %s", exc)
        if not self._set_state(PlaybackState.STOPPED, from_backend=True):
            # The GUI may be resolving a source while the decoder is already
            # stopped. An explicit Stop must still cancel that pending request.
            self.playback_state_changed.emit(int(PlaybackState.STOPPED))

    @engine_transaction()
    def clear_source(self) -> None:
        """Stop and detach media, so Play cannot resurrect a removed queue entry."""
        self.stop()
        lease = getattr(self, '_audio_cache_lease', None)
        if lease is not None:
            lease.close()
            self._audio_cache_lease = None
        self._current_info = None
        self._current_url = ""
        self._current_title = ""
        self._switching_source = True
        try:
            if self._vlc_mp is not None:
                self._vlc_mp.set_media(None)
            self._player.setSource(QUrl())
        except Exception as exc:
            logger.warning("Cannot detach cleared media: %s", exc)
        finally:
            self._switching_source = False
        self.position_changed.emit(0)
        self.duration_changed.emit(0)

    def is_playing(self) -> bool:
        return self._state == PlaybackState.PLAYING

    # ------------------------------------------------------------------
    # Volume
    # ------------------------------------------------------------------
    def _vlc_volume_int(self) -> int:
        return int(round(max(0.0, min(1.0, self._volume)) * 100))

    def set_volume(self, volume: float) -> None:
        """Set user preference, including zero, independently of mute/fade."""
        self._target_volume = max(0.0, min(1.0, float(volume)))
        self._restore_audio_levels()
        self.volume_changed.emit(self._target_volume)

    def set_target_volume(self, volume: float) -> None:
        self.set_volume(volume)

    def volume(self) -> float:
        return self._target_volume

    def effective_volume(self) -> float:
        return 0.0 if self._muted else self._target_volume * self._fade_multiplier

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._restore_audio_levels()

    def is_muted(self) -> bool:
        return self._muted

    def fade_generation(self) -> int:
        return self._fade_generation

    def set_fade_multiplier(self, multiplier: float, *, generation: int | None = None) -> None:
        if generation is not None and generation != self._fade_generation:
            return
        self._fade_multiplier = max(0.0, min(1.0, float(multiplier)))
        self._fading = self._fade_multiplier != 1.0
        self._restore_audio_levels()

    def _vlc_audio_controls_ready(self) -> bool:
        """Return whether libVLC has a live audio output to control.

        Fedora's VLC PipeWire output crashes inside ``audio_set_volume`` when
        it is called on a freshly-created media player before playback has
        created an audio stream.  Volume and mute are preferences, so it is
        safe to retain them until VLC reports Playing/Paused; ``_poll_vlc``
        reapplies both as soon as that transition happens.
        """
        return (
            self._use_vlc
            and self._vlc_mp is not None
            and bool(self._current_url)
            and not getattr(self, "_vlc_levels_pending", False)
            and self._state in (PlaybackState.PLAYING, PlaybackState.PAUSED)
        )

    def _restore_audio_levels(self) -> None:
        """Reapply the same logical mute and effective volume to both outputs."""
        self._volume = self.effective_volume()
        if getattr(self, "_native_active", False):
            self._native.set_levels(self._target_volume * self._fade_multiplier, self._muted)
            return
        # Do not touch libVLC before it owns a live audio stream.  In
        # particular, loading saved volume during MainWindow construction
        # happens while the VLC player has no media; the PipeWire plugin in
        # VLC 3.0.24 can segfault in that state instead of returning an error.
        if self._vlc_audio_controls_ready():
            try:
                self._vlc_mp.audio_set_volume(self._vlc_volume_int())
                self._vlc_mp.audio_set_mute(self._muted)
            except Exception as exc:
                logger.warning("VLC volume restore failed: %s", exc)
        try:
            self._output.setVolume(self._volume)
            self._output.setMuted(self._muted)
        except Exception as exc:
            logger.warning("Qt volume restore failed: %s", exc)

    def _schedule_volume_check(self) -> None:
        """Start the bounded volume-verification retry loop.

        The previous code fired ``QTimer.singleShot`` at 250 ms, 750 ms and
        1500 ms unconditionally, because some decoders report "playing"
        before their mixer is wired up. This checks whether the volume
        actually took effect and stops as soon as it did, instead of
        stamping on it three times regardless — which also meant a
        crossfade in progress could be overwritten.
        """
        self._volume_retries = 0
        self._restore_audio_levels()
        self._volume_timer.start(250)

    def _verify_volume(self) -> None:
        if self._closed or self._volume_retries >= 4:
            return
        self._volume_retries += 1

        if self._fading:
            # A crossfade owns the volume right now; do not fight it.
            return

        applied = True
        try:
            if self._vlc_audio_controls_ready():
                applied = abs(int(self._vlc_mp.audio_get_volume()) - self._vlc_volume_int()) <= 1
            else:
                applied = abs(float(self._output.volume()) - self._volume) <= 0.01
        except Exception as exc:
            logger.debug("Cannot verify backend volume: %s", exc)
            applied = False

        if applied:
            logger.debug("Volume confirmed after %d check(s)", self._volume_retries)
            return

        logger.debug("Volume not applied yet (attempt %d); re-applying", self._volume_retries)
        self._restore_audio_levels()
        self._volume_timer.start(250 * (self._volume_retries + 1))

    # ------------------------------------------------------------------
    # Crossfade / resolver coordination
    # ------------------------------------------------------------------
    def cancel_fade(self) -> None:
        """Stop any running fade and restore the user's target volume.

        Without this a fade-out started at the end of the previous track
        keeps lowering the volume of the new one until it reaches silence.
        """
        if self._fade_timer is not None:
            try:
                self._fade_timer.stop()
            except Exception as exc:
                logger.warning("Cannot stop fade timer: %s", exc)
            self._fade_timer = None
        self._fade_generation += 1
        self._fading = False
        self._fade_multiplier = 1.0
        self._restore_audio_levels()

    def bind_resolve_worker(self, worker: Optional[QThread]) -> None:
        """Track the yt-dlp resolve thread so a track change can cancel it."""
        if worker is self._current_worker:
            return
        self._cancel_current_worker()
        self._current_worker = worker

    def set_resolve_token(self, token: int) -> None:
        """Store resolver identity; fade cancellation uses its own generation."""
        self._resolve_token = int(token)

    @property
    def resolve_token(self) -> Optional[int]:
        return self._resolve_token

    def _cancel_current_worker(self) -> None:
        worker = self._current_worker
        self._current_worker = None
        if worker is None:
            return
        try:
            stop = getattr(worker, "stop", None)
            if callable(stop):
                stop()
            if hasattr(worker, "requestInterruption"):
                worker.requestInterruption()
            worker.quit()
            if not worker.wait(1500):
                logger.warning("Resolve worker did not stop within 1.5 s")
        except Exception as exc:
            logger.warning("Failed to cancel resolve worker: %s", exc)

    # ------------------------------------------------------------------
    # Qt backend signal handlers (inactive while VLC is in use)
    # ------------------------------------------------------------------
    def _on_qt_duration(self, duration_ms: int) -> None:
        if not getattr(self, "_native_active", False) and not self._use_vlc and not self._switching_source and not self._closed:
            self.duration_changed.emit(self._player.duration())

    def _on_qt_position(self, position_ms: int) -> None:
        if getattr(self, "_native_active", False) or self._use_vlc or self._switching_source or self._closed:
            return
        generation = self._source_generation
        current = self._player.position()
        previous = getattr(self, "_qt_last_observed_position", current)
        self._qt_last_observed_position = current
        self._emit_position(current)
        if generation != self._source_generation or self._closed:
            return
        # Qt may never emit BufferedMedia after a seek. A genuinely advancing
        # backend position is sufficient to reconcile a lingering BUFFERING
        # state, but a seek's immediate positionChanged is not.
        if (current > previous and not self._seek_guard_until
                and self._state == PlaybackState.BUFFERING
                and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState):
            self._set_state(PlaybackState.PLAYING, from_backend=True)
        self._trace_backend_progress(current)

    def _on_qt_playback_state(self, state: QMediaPlayer.PlaybackState) -> None:
        if getattr(self, "_native_active", False) or self._use_vlc or self._switching_source or self._closed:
            return
        if state != self._player.playbackState():
            return
        mapping = {
            QMediaPlayer.PlaybackState.PlayingState: PlaybackState.PLAYING,
            QMediaPlayer.PlaybackState.PausedState: PlaybackState.PAUSED,
            QMediaPlayer.PlaybackState.StoppedState: PlaybackState.STOPPED,
        }
        self._set_state(mapping.get(state, PlaybackState.STOPPED), from_backend=True)

    def _on_qt_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if getattr(self, "_native_active", False) or self._use_vlc or self._switching_source or self._closed:
            return
        # A queued status from a replaced source must not advance the queue.
        if status != self._player.mediaStatus():
            return
        generation = self._source_generation
        code = _enum_value(status)
        self.media_status_changed.emit(code)
        self.status_changed.emit(code)
        if generation != self._source_generation:
            return

        if status == QMediaPlayer.MediaStatus.StalledMedia:
            self.stalled.emit()
            self.log_message.emit("Network stall — buffering")
            self._set_state(PlaybackState.BUFFERING, from_backend=True)
        elif status in (
            QMediaPlayer.MediaStatus.LoadingMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
        ):
            self.log_message.emit("Buffering...")
            self._set_state(PlaybackState.BUFFERING, from_backend=True)
        elif status == QMediaPlayer.MediaStatus.BufferedMedia:
            self.log_message.emit("Buffer ready")
            self._restore_audio_levels()
            # Qt can report PlayingState before BufferingMedia. Restore our
            # state when buffering completes without a second state signal.
            if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._set_state(PlaybackState.PLAYING, from_backend=True)
        elif status == QMediaPlayer.MediaStatus.LoadedMedia:
            self.log_message.emit("Media loaded")
            self._restore_audio_levels()
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            from audio.transport_diagnostics import observe_signal
            observe_signal(self, "BACKEND_EOF_SIGNAL")
            if self._unexpected_remote_eof(self._player.position(), self._player.duration()):
                self._emit_active_remote_failure("early_eof")
                return
            self._set_state(PlaybackState.STOPPED, from_backend=True)
            if generation != self._source_generation:
                return
            if not self._eof_emitted:
                self._eof_emitted = True
                self.log_message.emit("End of media")
                if generation == self._source_generation:
                    self.playback_finished.emit()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            from audio.transport_diagnostics import observe_signal
            observe_signal(self, "BACKEND_ERROR_SIGNAL")
            if self._emit_active_remote_failure("backend"):
                return
            self._report_source_error("Invalid media (codec or URL)")
            self.cancel_fade()
            self._set_state(PlaybackState.STOPPED, from_backend=True)
        elif status == QMediaPlayer.MediaStatus.NoMedia:
            self.log_message.emit("No media")

    def _on_qt_buffer_progress(self, progress: float) -> None:
        if self._use_vlc:
            return
        self.buffering.emit(self._player.bufferProgress() < 1.0)

    def _emit_fallback_failure(self, detail: str) -> None:
        generation = self._source_generation
        if (getattr(self, "_qt_fallback_generation", None) == generation
                and getattr(self, "_qt_terminal_error_generation", None) != generation):
            self._qt_terminal_error_generation = generation
            self.source_failed.emit(generation, detail)

    def _on_qt_error(self, error: QMediaPlayer.Error, error_string: str) -> None:
        if self._use_vlc or self._switching_source or self._closed or error == QMediaPlayer.Error.NoError:
            return
        if error != self._player.error():
            return
        from audio.transport_diagnostics import observe_signal
        observe_signal(self, "BACKEND_ERROR_SIGNAL", error_code=_enum_value(error))
        if self._emit_active_remote_failure("transport" if error == getattr(QMediaPlayer.Error, "NetworkError", None) else "backend"):
            return
        detail = self._player.errorString() or error_string or getattr(error, "name", str(error))
        if getattr(self._current_info, "transient_url", False):
            detail = getattr(error, "name", "RemoteMediaError")
        logger.error("Qt player error: %s", detail)
        self._emit_fallback_failure(detail)
        self._report_source_error(detail)
        self.cancel_fade()
        self._set_state(PlaybackState.STOPPED, from_backend=True)
        self.log_message.emit(f"Player error: {detail}")

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def cleanup(self) -> None:
        """Release every audio resource. Idempotent, and safe to call twice.

        Must be called from the main window's ``closeEvent``. It was never
        called before, so libVLC's media player, instance and equalizer
        handles all survived until process exit — which on Windows is a
        common cause of a hang on close.
        """
        if self._closed:
            return
        self._closed = True
        if getattr(self, "_native", None) is not None:
            self._native.shutdown()
        self._cancel_vlc_startup()
        logger.info("Shutting down the audio engine")

        for timer in (self._seek_timer, self._volume_timer, self._vlc_poll_timer):
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
        self._vlc_poll_timer = None

        self.cancel_fade()
        self._cancel_current_worker()

        try:
            self._metadata.shutdown()
        except Exception as exc:
            logger.debug("Metadata shutdown: %s", exc)

        # Release the equalizer *before* the media player it is bound to:
        # freeing the player first leaves libVLC holding a dangling
        # equalizer reference.
        try:
            self._equalizer.detach_vlc_backend()
        except Exception as exc:
            logger.warning("Equalizer detach failed: %s", exc)

        self._teardown_vlc()

        try:
            self._player.stop()
            self._player.setSource(QUrl())
        except Exception as exc:
            logger.debug("Qt player teardown: %s", exc)

        lease = getattr(self, '_audio_cache_lease', None)
        if lease is not None:
            lease.close()
            self._audio_cache_lease = None
        logger.info("Audio engine shut down cleanly")

    def _teardown_vlc(self) -> None:
        """Stop and release the libVLC objects."""
        self._detach_vlc_start_event()
        if self._vlc_startup_timer is not None:
            self._vlc_startup_timer.stop()
        if self._vlc_poll_timer is not None:
            try:
                self._vlc_poll_timer.stop()
            except Exception as exc:
                logger.warning("Cannot stop VLC polling: %s", exc)
            self._vlc_poll_timer = None

        if self._vlc_mp is not None:
            try:
                self._vlc_mp.stop()
            except Exception as exc:
                logger.debug("VLC stop during teardown: %s", exc)
            try:
                self._vlc_mp.release()
            except Exception as exc:
                logger.debug("VLC media player release: %s", exc)
            self._vlc_mp = None

        if self._vlc_instance is not None:
            try:
                self._vlc_instance.release()
            except Exception as exc:
                logger.debug("VLC instance release: %s", exc)
            self._vlc_instance = None


__all__ = [
    "AudioEngine",
    "BACKEND_QT",
    "BACKEND_VLC",
    "MetadataExtractor",
    "PlaybackState",
    "STATE_BUFFERING",
    "STATE_PAUSED",
    "STATE_PLAYING",
    "STATE_STOPPED",
]
