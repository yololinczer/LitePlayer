"""10-band equalizer for LitePlayer.

Architecture
------------
``EqualizerManager``
    Single entry point for the UI and the audio engine. Owns the band
    gains in dB, applies presets, handles bypass, computes the automatic
    preamp, and drives the anti-zipper gain smoother. Broadcasts every
    change over Qt signals.

``VLCEqualizerBackend``
    Wraps ``libvlc``'s native ``AudioEqualizer``. This is the only backend
    that actually alters the sound in this application, because playback
    is performed by libVLC.

``DSPEqualizerBackend``
    A NumPy/SciPy cascade of RBJ peaking biquads, for a future
    ``QAudioSink`` path where raw PCM is available in Python. **It is not
    wired into playback today** — nothing calls ``process()``. It is kept
    (and fixed) so the DSP path is ready, not because it is running.

Anti-zipper smoothing
---------------------
Zipper noise comes from a filter's gain changing in a single step
between two samples. The two backends need different remedies:

* With libVLC the filter lives in C and only its *parameters* are
  reachable. The manager therefore ramps each band toward its target at
  a bounded rate (:class:`GainSmoother`) on a ~60 Hz timer, and pushes
  the interpolated values down. This removes the audible step that a
  dragged slider used to produce. It is parameter smoothing, not
  sample-accurate crossfading — libVLC decides how it applies each
  update internally.
* In :class:`DSPEqualizerBackend`, where the samples *are* in reach, the
  ramp is applied properly: each buffer is split into short segments and
  coefficients are recomputed per segment, so the gain change is spread
  across the block instead of landing on one sample boundary.

Automatic preamp
----------------
Boosting bands pushes the signal above full scale and the output clips.
:func:`compute_auto_preamp` derives a compensating negative preamp from
the current band gains and the manager applies it via
``libvlc_audio_equalizer_set_preamp``. The previous code never called
``set_preamp`` at all, so a Bass Boost preset clipped audibly.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Final, List, Optional, Sequence, Union

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Band definitions
# ---------------------------------------------------------------------------

#: Centre frequencies of the standard 10-band graphic equalizer, in Hz.
#: These match libVLC's own band layout, so index N here is index N there.
BAND_FREQUENCIES: Final[List[int]] = [60, 170, 310, 600, 1000, 3000, 6000, 12000, 14000, 16000]

BAND_LABELS: Final[List[str]] = [
    "60Hz", "170Hz", "310Hz", "600Hz", "1kHz",
    "3kHz", "6kHz", "12kHz", "14kHz", "16kHz",
]

NUM_BANDS: Final[int] = len(BAND_FREQUENCIES)

GAIN_MIN_DB: Final[float] = -20.0
GAIN_MAX_DB: Final[float] = 20.0
DEFAULT_GAIN_DB: Final[float] = 0.0

PREAMP_MIN_DB: Final[float] = -20.0
PREAMP_MAX_DB: Final[float] = 20.0

#: Headroom left below the estimated peak, in dB.
DEFAULT_HEADROOM_DB: Final[float] = 1.0

#: How quickly a band may move, in dB per second. A 12 dB slider jump
#: therefore takes ~75 ms — fast enough to feel instant, slow enough that
#: the step is inaudible.
DEFAULT_SLEW_DB_PER_SEC: Final[float] = 160.0

#: Smoother tick interval in ms (~60 Hz, matched to a typical display).
SMOOTHING_INTERVAL_MS: Final[int] = 16

#: Band gains closer than this are treated as equal, to avoid pushing
#: pointless updates into libVLC.
_GAIN_EPSILON: Final[float] = 0.01

# ---------------------------------------------------------------------------
# Presets (gain in dB, ordered as BAND_FREQUENCIES)
# ---------------------------------------------------------------------------

PRESETS: Final[dict[str, List[float]]] = {
    "Flat":       [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "Bass Boost": [8.0, 6.5, 4.0, 1.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "Electronic": [5.0, 4.0, 1.0, 0.0, -2.0, 2.0, 0.5, 1.0, 3.0, 4.0],
    "Pop":        [-1.5, 2.0, 4.0, 4.5, 3.0, 0.0, -1.0, -1.5, -1.5, -2.0],
    "Rock":       [5.0, 3.5, -2.0, -3.0, -1.0, 2.0, 4.5, 5.5, 5.5, 5.0],
    "Vocal":      [-3.0, -2.0, -1.0, 1.5, 4.5, 4.5, 3.0, 1.0, 0.0, -1.5],
}

PRESET_NAMES: Final[List[str]] = list(PRESETS.keys())


def _clamp(value: float, lo: float = GAIN_MIN_DB, hi: float = GAIN_MAX_DB) -> float:
    """Clamp ``value`` into ``[lo, hi]``, coercing non-finite input to ``lo``."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if v != v:  # NaN
        return 0.0
    return max(lo, min(hi, v))


# ---------------------------------------------------------------------------
# Qt-free DSP helpers (unit-testable without a QApplication)
# ---------------------------------------------------------------------------

#: Approximate energy coupling between neighbouring bands. Adjacent bands
#: of a 10-band graphic EQ overlap, so their boosts partially sum; a band
#: at +6 dB with a +6 dB neighbour peaks above +6 dB. Derived from the
#: ~-3 dB overlap point of adjacent octave filters.
_ADJACENT_COUPLING: Final[float] = 0.35

#: Coupling two bands out. Small, but keeps wide "smile" curves honest.
_SECOND_COUPLING: Final[float] = 0.12


def estimate_peak_gain_db(gains: Sequence[float]) -> float:
    """Estimate the worst-case boost, in dB, produced by a set of band gains.

    Taking ``max(gains)`` alone under-estimates the true peak, because
    neighbouring bands overlap in frequency and their boosts add. This
    sums each band with a weighted contribution from its two neighbours
    on either side and returns the largest result.

    The model is a heuristic, not a measured true-peak: computing the
    real peak needs the composite frequency response and the programme
    material. It is intentionally slightly pessimistic, since erring
    toward a quieter output is preferable to clipping.

    Returns ``0.0`` when nothing is boosted (cuts never cause clipping).
    """
    if not gains:
        return 0.0

    n = len(gains)
    peak = 0.0
    for i, gain in enumerate(gains):
        contribution = float(gain)
        for offset, weight in ((1, _ADJACENT_COUPLING), (2, _SECOND_COUPLING)):
            for j in (i - offset, i + offset):
                if 0 <= j < n:
                    # Only boosts add headroom pressure; a neighbouring cut
                    # does not reliably cancel this band's own peak.
                    contribution += weight * max(0.0, float(gains[j]))
        peak = max(peak, contribution)
    return max(0.0, peak)


def compute_auto_preamp(
    gains: Sequence[float],
    *,
    headroom_db: float = DEFAULT_HEADROOM_DB,
    floor_db: float = PREAMP_MIN_DB,
) -> float:
    """Return the preamp, in dB, that keeps a boosted EQ curve from clipping.

    The result is ``-(estimated peak + headroom)``, clamped to
    ``[floor_db, 0.0]``. It is never positive: automatic gain control
    exists to prevent clipping, and silently making a track *louder*
    would be a surprise.

    Args:
        gains: Band gains in dB.
        headroom_db: Extra attenuation below the estimated peak.
        floor_db: Most negative preamp permitted.

    Returns:
        Preamp in dB, in ``[floor_db, 0.0]``.
    """
    peak = estimate_peak_gain_db(gains)
    if peak <= 0.0:
        return 0.0
    return _clamp(-(peak + headroom_db), floor_db, 0.0)


class GainSmoother:
    """Rate-limited interpolator that walks band gains toward their targets.

    Ramping at a constant slew rate (dB per second) rather than over a
    fixed duration means a small nudge resolves almost immediately while
    a full-range slam still takes long enough to stay inaudible — which
    is the behaviour a slider drag needs.

    Pure Python and Qt-free so it can be tested directly; the manager
    supplies the clock by calling :meth:`tick`.
    """

    def __init__(
        self,
        num_bands: int = NUM_BANDS,
        *,
        slew_db_per_sec: float = DEFAULT_SLEW_DB_PER_SEC,
        initial: float = DEFAULT_GAIN_DB,
    ) -> None:
        if num_bands <= 0:
            raise ValueError("num_bands must be positive")
        if slew_db_per_sec <= 0.0:
            raise ValueError("slew_db_per_sec must be positive")
        self._n = num_bands
        self._slew = float(slew_db_per_sec)
        self._current: List[float] = [float(initial)] * num_bands
        self._target: List[float] = [float(initial)] * num_bands

    # -- configuration ------------------------------------------------
    @property
    def slew_db_per_sec(self) -> float:
        return self._slew

    def set_slew(self, slew_db_per_sec: float) -> None:
        if slew_db_per_sec <= 0.0:
            raise ValueError("slew_db_per_sec must be positive")
        self._slew = float(slew_db_per_sec)

    # -- targets ------------------------------------------------------
    def set_target(self, index: int, value: float) -> None:
        if not 0 <= index < self._n:
            raise IndexError(f"band index must be in 0..{self._n - 1}")
        self._target[index] = float(value)

    def set_targets(self, values: Sequence[float]) -> None:
        for i in range(min(self._n, len(values))):
            self._target[i] = float(values[i])

    def jump_to(self, values: Sequence[float]) -> None:
        """Snap current and target together, skipping the ramp.

        Used when no audio is playing, where a ramp would only delay the
        UI without preventing any artefact.
        """
        for i in range(min(self._n, len(values))):
            self._current[i] = self._target[i] = float(values[i])

    # -- state --------------------------------------------------------
    @property
    def current(self) -> List[float]:
        return list(self._current)

    @property
    def target(self) -> List[float]:
        return list(self._target)

    @property
    def settled(self) -> bool:
        """True when every band has reached its target."""
        return all(
            abs(c - t) <= _GAIN_EPSILON for c, t in zip(self._current, self._target)
        )

    def tick(self, dt_seconds: float) -> tuple[List[float], bool]:
        """Advance the ramp by ``dt_seconds``.

        Returns:
            ``(values, changed)`` — the interpolated gains and whether any
            band moved by more than ``_GAIN_EPSILON`` this tick. ``changed``
            lets the caller skip redundant backend updates.
        """
        max_step = self._slew * max(0.0, float(dt_seconds))
        changed = False
        for i in range(self._n):
            delta = self._target[i] - self._current[i]
            if abs(delta) <= _GAIN_EPSILON:
                if self._current[i] != self._target[i]:
                    self._current[i] = self._target[i]
                    changed = True
                continue
            step = max_step if delta > 0 else -max_step
            if abs(step) >= abs(delta):
                self._current[i] = self._target[i]
            else:
                self._current[i] += step
            changed = True
        return list(self._current), changed


# ---------------------------------------------------------------------------
# Backend 1: python-vlc / libvlc
# ---------------------------------------------------------------------------

try:
    import vlc  # type: ignore
    _VLC_AVAILABLE = True
except Exception:  # not installed, or libvlc.dll missing — the backend is optional
    vlc = None  # type: ignore
    _VLC_AVAILABLE = False


def vlc_available() -> bool:
    """True when ``python-vlc`` and libVLC could be imported."""
    return _VLC_AVAILABLE


class VLCEqualizerBackend:
    """Equalizer backend built on libVLC's native ``AudioEqualizer``.

    ``libvlc_media_player_set_equalizer`` must be called again after any
    change for the running stream to pick it up. That call is not free,
    so :meth:`set_band_gains` batches a whole curve into one update
    instead of one per band — the previous implementation issued ten
    separate ``set_equalizer`` calls per preset change.
    """

    def __init__(self) -> None:
        if not _VLC_AVAILABLE:
            raise RuntimeError("python-vlc is not installed. Install it with: pip install python-vlc")
        self._equalizer = vlc.AudioEqualizer()
        self._player: Optional["vlc.MediaPlayer"] = None
        self._bypassed = False
        self._released = False

    # -- lifecycle ----------------------------------------------------
    def attach(self, player: "vlc.MediaPlayer") -> None:
        """Bind this equalizer to a media player."""
        if self._released:
            raise RuntimeError("backend has been released")
        self._player = player
        self._push()

    def detach(self) -> None:
        """Unbind from the player without destroying the equalizer object."""
        if self._player is not None:
            try:
                self._player.set_equalizer(None)
            except Exception as exc:
                logger.debug("VLC set_equalizer(None) failed during detach: %s", exc)
        self._player = None

    def release(self) -> None:
        """Detach and free the native equalizer handle.

        ``vlc.AudioEqualizer`` wraps a ``libvlc_equalizer_t`` that holds a
        reference count in the C library. Letting it leak keeps a libVLC
        object alive past interpreter shutdown, which is what made the
        old ``cleanup()`` path unsafe.
        """
        self.detach()
        equalizer, self._equalizer = self._equalizer, None
        self._released = True
        if equalizer is not None:
            try:
                release = getattr(equalizer, "release", None)
                if callable(release):
                    release()
            except Exception as exc:
                logger.debug("VLC equalizer release failed: %s", exc)

    @property
    def is_attached(self) -> bool:
        return self._player is not None and not self._released

    # -- parameters ---------------------------------------------------
    def set_preamp(self, preamp_db: float) -> None:
        if self._released or self._equalizer is None:
            return
        try:
            self._equalizer.set_preamp(_clamp(preamp_db, PREAMP_MIN_DB, PREAMP_MAX_DB))
            self._push()
        except Exception as exc:
            logger.warning("VLC set_preamp failed: %s", exc)

    def set_band_gain(self, band_index: int, gain_db: float) -> None:
        self.set_band_gains({band_index: gain_db})

    def set_band_gains(self, gains: dict[int, float] | Sequence[float]) -> None:
        """Apply several bands and push a single update to the player."""
        if self._released or self._equalizer is None:
            return
        items = gains.items() if isinstance(gains, dict) else enumerate(gains)
        try:
            for index, gain in items:
                self._equalizer.set_amp_at_index(_clamp(gain), int(index))
        except Exception as exc:
            logger.warning("VLC set_amp_at_index failed: %s", exc)
            return
        self._push()

    def bypass(self, disable: bool) -> None:
        """Enable or disable the equalizer without discarding band values."""
        self._bypassed = bool(disable)
        self._push()

    def _push(self) -> None:
        """Hand the current equalizer object to libVLC."""
        if self._player is None or self._released:
            return
        try:
            self._player.set_equalizer(None if self._bypassed else self._equalizer)
        except Exception as exc:
            logger.warning("VLC set_equalizer failed: %s", exc)


# ---------------------------------------------------------------------------
# Backend 2: NumPy/SciPy DSP — for a future QAudioSink PCM path
# ---------------------------------------------------------------------------

np = None
lfilter = None
lfilter_zi = None
_DSP_AVAILABLE: bool | None = None


def _load_dsp_dependencies() -> bool:
    """Load the unused PCM backend only when it is explicitly requested."""
    global np, lfilter, lfilter_zi, _DSP_AVAILABLE
    if _DSP_AVAILABLE is None:
        try:
            import numpy as numpy_module
            from scipy.signal import lfilter as filter_function, lfilter_zi as initial_state
        except ImportError:
            _DSP_AVAILABLE = False
        else:
            np, lfilter, lfilter_zi = numpy_module, filter_function, initial_state
            _DSP_AVAILABLE = True
    return _DSP_AVAILABLE


def dsp_available() -> bool:
    """True when NumPy and SciPy are importable."""
    return _load_dsp_dependencies()


class _PeakingBiquad:
    """One RBJ peaking filter with persistent state across buffers.

    Keeping ``zi`` between :meth:`process` calls is what stops a click at
    every buffer boundary; resetting it per block would restart the
    filter's memory 40+ times a second.
    """

    def __init__(self, sample_rate: int, freq: float, q: float = 1.0) -> None:
        if not _load_dsp_dependencies():
            raise RuntimeError("numpy/scipy are required for the DSP backend")
        self.sample_rate = int(sample_rate)
        self.freq = float(freq)
        self.q = float(q)
        self._gain_db = 0.0
        self._b = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        self._a = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        self._zi = np.zeros(2, dtype=np.float64)
        self.set_gain(0.0)

    @property
    def gain_db(self) -> float:
        return self._gain_db

    def set_gain(self, gain_db: float) -> None:
        """Recompute coefficients (RBJ Audio EQ Cookbook, peaking EQ)."""
        gain_db = _clamp(gain_db)
        self._gain_db = gain_db
        amp = 10.0 ** (gain_db / 40.0)
        # Nyquist guard: a band above sample_rate/2 would alias.
        freq = min(self.freq, self.sample_rate * 0.49)
        w0 = 2.0 * np.pi * freq / self.sample_rate
        alpha = np.sin(w0) / (2.0 * self.q)
        cos_w0 = np.cos(w0)

        b0 = 1.0 + alpha * amp
        b1 = -2.0 * cos_w0
        b2 = 1.0 - alpha * amp
        a0 = 1.0 + alpha / amp
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha / amp

        self._b = np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64)
        self._a = np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)

    def reset_state(self) -> None:
        """Clear filter memory (use on seek, never mid-stream)."""
        self._zi = np.zeros(2, dtype=np.float64)

    def process(self, samples: "np.ndarray") -> "np.ndarray":
        if samples.size == 0:
            return samples
        out, self._zi = lfilter(self._b, self._a, samples, zi=self._zi)
        return out


class DSPEqualizerBackend:
    """NumPy/SciPy 10-band peaking cascade for raw PCM.

    **Not currently in the playback path.** LitePlayer decodes through
    libVLC (or Qt's FFmpeg backend), neither of which exposes PCM to
    Python, so nothing calls :meth:`process`. This class is maintained so
    a ``QAudioSink`` path can be added without rewriting the DSP.

    One instance per channel — each filter carries its own state and
    channels must not share it.

    Anti-zipper behaviour: :meth:`process` splits each buffer into
    segments of ``ramp_segment`` samples and steps the gains toward their
    targets once per segment, spreading a slider move over the block
    instead of applying it at a single sample boundary.
    """

    def __init__(
        self,
        sample_rate: int = 44100,
        *,
        q: float = 1.0,
        slew_db_per_sec: float = DEFAULT_SLEW_DB_PER_SEC,
        ramp_segment: int = 64,
        auto_preamp: bool = True,
        headroom_db: float = DEFAULT_HEADROOM_DB,
    ) -> None:
        if not _load_dsp_dependencies():
            raise RuntimeError("numpy/scipy are not installed. Install with: pip install numpy scipy")
        if ramp_segment < 1:
            raise ValueError("ramp_segment must be >= 1")

        self.sample_rate = int(sample_rate)
        self._enabled = True
        self._ramp_segment = int(ramp_segment)
        self._auto_preamp = bool(auto_preamp)
        self._headroom_db = float(headroom_db)
        self._preamp_db = 0.0
        self._preamp_linear = 1.0
        self._filters: List[_PeakingBiquad] = [
            _PeakingBiquad(sample_rate, freq, q=q) for freq in BAND_FREQUENCIES
        ]
        self._smoother = GainSmoother(NUM_BANDS, slew_db_per_sec=slew_db_per_sec)

    # -- parameters ---------------------------------------------------
    def set_band_gain(self, band_index: int, gain_db: float) -> None:
        self._smoother.set_target(band_index, _clamp(gain_db))
        self._refresh_preamp()

    def set_band_gains(self, gains: Sequence[float]) -> None:
        self._smoother.set_targets([_clamp(g) for g in gains])
        self._refresh_preamp()

    def set_preamp(self, preamp_db: float) -> None:
        """Set the preamp manually (ignored while auto-preamp is on)."""
        if self._auto_preamp:
            return
        self._apply_preamp(_clamp(preamp_db, PREAMP_MIN_DB, PREAMP_MAX_DB))

    def set_auto_preamp(self, enabled: bool) -> None:
        self._auto_preamp = bool(enabled)
        self._refresh_preamp()

    def bypass(self, disable: bool) -> None:
        self._enabled = not disable

    def reset_state(self) -> None:
        """Flush all filter memory — call on seek or track change."""
        for flt in self._filters:
            flt.reset_state()

    @property
    def preamp_db(self) -> float:
        return self._preamp_db

    def _refresh_preamp(self) -> None:
        if self._auto_preamp:
            self._apply_preamp(
                compute_auto_preamp(self._smoother.target, headroom_db=self._headroom_db)
            )

    def _apply_preamp(self, preamp_db: float) -> None:
        self._preamp_db = preamp_db
        self._preamp_linear = 10.0 ** (preamp_db / 20.0)

    # -- audio --------------------------------------------------------
    def process(self, samples: "np.ndarray") -> "np.ndarray":
        """Filter one mono buffer of float samples.

        Args:
            samples: 1-D float array for a single channel.

        Returns:
            The filtered buffer, preamp applied and hard-limited to
            ``[-1.0, 1.0]``.
        """
        if samples is None or samples.size == 0:
            return samples

        work = np.asarray(samples, dtype=np.float64)

        if not self._enabled:
            return work.astype(samples.dtype, copy=False)

        segment = self._ramp_segment
        dt = segment / float(self.sample_rate)
        out = np.empty_like(work)

        for start in range(0, work.size, segment):
            stop = min(start + segment, work.size)
            gains, changed = self._smoother.tick(dt)
            if changed:
                for flt, gain in zip(self._filters, gains):
                    if abs(flt.gain_db - gain) > _GAIN_EPSILON:
                        flt.set_gain(gain)
            chunk = work[start:stop]
            for flt in self._filters:
                chunk = flt.process(chunk)
            out[start:stop] = chunk

        out *= self._preamp_linear
        # Final safety net. With the auto preamp engaged this should not
        # trigger; it exists so an extreme manual preamp cannot emit
        # out-of-range samples to the sound card.
        np.clip(out, -1.0, 1.0, out=out)
        return out.astype(samples.dtype, copy=False)


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------

class EqualizerManager(QObject):
    """Central 10-band equalizer state and policy.

    Holds band gains in ``[-20, +20]`` dB, applies presets, handles
    bypass, and forwards changes to whichever backend is attached. UI and
    audio engine both talk to this object and never to a backend
    directly.

    Signals let the UI and the engine react without polling. ``preampChanged``
    is new: it lets the equalizer dialog display the attenuation that the
    automatic gain control is applying, so a user who boosts everything
    can see *why* the result is not louder.
    """

    #: (band_index, gain_db) — one band changed
    bandGainChanged = pyqtSignal(int, float)
    #: full list of gains — preset, reset or load
    gainsChanged = pyqtSignal(list)
    #: equalizer enabled/bypassed
    enabledChanged = pyqtSignal(bool)
    #: preset applied, by name
    presetApplied = pyqtSignal(str)
    #: preamp changed, in dB (driven by the auto-gain control)
    preampChanged = pyqtSignal(float)

    def __init__(
        self,
        backend: Optional[object] = None,
        parent: Optional[QObject] = None,
        *,
        smoothing: bool = True,
        slew_db_per_sec: float = DEFAULT_SLEW_DB_PER_SEC,
        auto_preamp: bool = True,
        headroom_db: float = DEFAULT_HEADROOM_DB,
    ) -> None:
        super().__init__(parent)
        self._gains: List[float] = [DEFAULT_GAIN_DB] * NUM_BANDS
        self._enabled: bool = True
        self._backend = backend
        self._current_preset: str = "Flat"

        self._auto_preamp = bool(auto_preamp)
        self._headroom_db = float(headroom_db)
        self._preamp_db: float = 0.0
        self._manual_preamp_db: float = 0.0

        self._smoothing_enabled = bool(smoothing)
        self._smoother = GainSmoother(NUM_BANDS, slew_db_per_sec=slew_db_per_sec)
        self._smooth_timer = QTimer(self)
        self._smooth_timer.setInterval(SMOOTHING_INTERVAL_MS)
        # A coarse timer would jitter the ramp and reintroduce audible steps.
        self._smooth_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._smooth_timer.timeout.connect(self._on_smooth_tick)

        if backend is not None:
            self._apply_all_to_backend()

    # ------------------------------------------------------------------
    # Backend management
    # ------------------------------------------------------------------
    def set_backend(self, backend: Optional[object]) -> None:
        """Attach an audio backend and push the current curve into it."""
        self._backend = backend
        self._smoother.jump_to(self._gains)
        self._apply_all_to_backend()

    def attach_vlc_player(self, player: "vlc.MediaPlayer") -> None:
        """Create a :class:`VLCEqualizerBackend` and bind it to ``player``."""
        if not _VLC_AVAILABLE:
            logger.warning("Cannot attach VLC equalizer: python-vlc is unavailable")
            return
        try:
            backend = VLCEqualizerBackend()
            backend.attach(player)
            self.set_backend(backend)
            logger.info("Equalizer attached to VLC media player")
        except Exception as exc:
            logger.error("Failed to attach VLC equalizer: %s", exc)

    def reattach_vlc_player(self, player: "vlc.MediaPlayer") -> None:
        """Re-bind after a media change, so the curve survives a track switch."""
        backend = self._backend
        if isinstance(backend, VLCEqualizerBackend):
            try:
                backend.attach(player)
                self._apply_all_to_backend()
                logger.debug("Equalizer re-attached to VLC media player")
            except Exception as exc:
                logger.warning("Failed to re-attach VLC equalizer: %s", exc)
        elif _VLC_AVAILABLE:
            # No backend yet (engine started before VLC was ready) — build one.
            self.attach_vlc_player(player)

    def detach_vlc_backend(self) -> None:
        """Release the native equalizer handle. Called by ``AudioEngine.cleanup``.

        This method was referenced by the engine but never existed, so the
        ``except Exception: pass`` around the call silently swallowed an
        ``AttributeError`` on every shutdown and the libVLC equalizer was
        never freed.
        """
        self.stop_smoothing()
        backend = self._backend
        self._backend = None
        if isinstance(backend, VLCEqualizerBackend):
            try:
                backend.release()
                logger.debug("VLC equalizer backend released")
            except Exception as exc:
                logger.warning("Error releasing VLC equalizer backend: %s", exc)

    def backend(self) -> Optional[object]:
        """The attached backend, or ``None``."""
        return self._backend

    def vlc_dsp_available(self) -> bool:
        """True when a live libVLC equalizer is attached and doing real work.

        Referenced by ``AudioEngine.get_state`` but previously undefined,
        which made the whole ``get_state()`` body raise and fall through
        to its error branch — so Discord Rich Presence always reported a
        stopped player with no title.
        """
        backend = self._backend
        return isinstance(backend, VLCEqualizerBackend) and backend.is_attached

    # ------------------------------------------------------------------
    # Band gains
    # ------------------------------------------------------------------
    def set_band_gain(self, band_index: int, gain_db: float) -> None:
        """Set one band's gain in dB. Values outside ``[-20, 20]`` are clamped."""
        if not 0 <= band_index < NUM_BANDS:
            raise IndexError(f"band_index must be in 0..{NUM_BANDS - 1}")

        gain_db = _clamp(gain_db)
        if abs(self._gains[band_index] - gain_db) <= _GAIN_EPSILON:
            return

        self._gains[band_index] = gain_db
        self._current_preset = "Custom"
        self._push_targets()

        self.bandGainChanged.emit(band_index, gain_db)
        logger.debug("EQ band %d (%s) -> %.1f dB", band_index, BAND_LABELS[band_index], gain_db)

    def set_band_gains(self, gains: Sequence[float]) -> None:
        """Set the whole curve at once (one backend update instead of ten)."""
        values = [_clamp(g) for g in list(gains)[:NUM_BANDS]]
        values += [DEFAULT_GAIN_DB] * (NUM_BANDS - len(values))
        self._gains = values
        self._current_preset = "Custom"
        self._push_targets()
        self.gainsChanged.emit(self.get_gains())

    def get_band_gain(self, band_index: int) -> float:
        return self._gains[band_index]

    def get_gains(self) -> List[float]:
        """Copy of the target gains for all bands."""
        return list(self._gains)

    def get_live_gains(self) -> List[float]:
        """Gains as currently applied, mid-ramp. Useful for a live curve display."""
        return self._smoother.current if self._smoothing_enabled else list(self._gains)

    # ------------------------------------------------------------------
    # Presets
    # ------------------------------------------------------------------
    def apply_preset(self, preset_name: str) -> None:
        """Apply a named preset (see :data:`PRESET_NAMES`)."""
        if preset_name not in PRESETS:
            raise ValueError(f"Unknown preset {preset_name!r}. Available: {PRESET_NAMES}")

        self._gains = list(PRESETS[preset_name])
        self._current_preset = preset_name
        self._push_targets()

        self.gainsChanged.emit(self.get_gains())
        self.presetApplied.emit(preset_name)
        logger.info("EQ preset applied: %s", preset_name)

    def reset(self) -> None:
        """Return every band to 0 dB."""
        self.apply_preset("Flat")

    # ------------------------------------------------------------------
    # Enable / bypass
    # ------------------------------------------------------------------
    def set_enabled(self, enabled: bool) -> None:
        """Enable or bypass the equalizer without losing band settings."""
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled

        backend = self._backend
        if backend is not None and hasattr(backend, "bypass"):
            try:
                backend.bypass(not enabled)
            except Exception as exc:
                logger.warning("Backend bypass failed: %s", exc)

        if enabled:
            self._push_targets()
        else:
            self.stop_smoothing()

        self.enabledChanged.emit(enabled)
        logger.info("EQ %s", "enabled" if enabled else "bypassed")

    def is_enabled(self) -> bool:
        return self._enabled

    def enabled(self) -> bool:
        """Alias for :meth:`is_enabled`.

        ``AudioEngine.get_state`` calls ``equalizer.enabled()``; without
        this alias that call raised ``AttributeError``.
        """
        return self._enabled

    def current_preset(self) -> str:
        return self._current_preset

    # ------------------------------------------------------------------
    # Preamp / automatic gain control
    # ------------------------------------------------------------------
    def preamp(self) -> float:
        """Preamp currently applied, in dB (negative means attenuation)."""
        return self._preamp_db

    def is_auto_preamp(self) -> bool:
        return self._auto_preamp

    def set_auto_preamp(self, enabled: bool) -> None:
        """Turn automatic clipping compensation on or off."""
        self._auto_preamp = bool(enabled)
        self._update_preamp()

    def set_preamp(self, preamp_db: float) -> None:
        """Set the preamp by hand. Ignored while auto-preamp is enabled."""
        self._manual_preamp_db = _clamp(preamp_db, PREAMP_MIN_DB, PREAMP_MAX_DB)
        if self._auto_preamp:
            logger.debug("Manual preamp stored but auto-preamp is active")
            return
        self._update_preamp()

    def set_headroom_db(self, headroom_db: float) -> None:
        """Adjust the safety margin kept below the estimated peak."""
        self._headroom_db = max(0.0, float(headroom_db))
        self._update_preamp()

    def _update_preamp(self, *, force: bool = False) -> None:
        """Recompute the preamp and push it to the backend if it moved.

        ``force`` re-sends the value even when unchanged, which is needed
        after attaching a fresh backend that knows nothing of our state.
        """
        if self._auto_preamp:
            target = compute_auto_preamp(self._gains, headroom_db=self._headroom_db)
        else:
            target = self._manual_preamp_db

        if not force and abs(target - self._preamp_db) <= _GAIN_EPSILON:
            return
        self._preamp_db = target

        backend = self._backend
        if backend is not None and hasattr(backend, "set_preamp"):
            try:
                backend.set_preamp(target)
            except Exception as exc:
                logger.warning("Backend set_preamp failed: %s", exc)

        self.preampChanged.emit(target)
        logger.debug("EQ preamp -> %.2f dB", target)

    # ------------------------------------------------------------------
    # Smoothing
    # ------------------------------------------------------------------
    def set_smoothing_enabled(self, enabled: bool) -> None:
        """Enable or disable the anti-zipper ramp."""
        self._smoothing_enabled = bool(enabled)
        if not enabled:
            self.stop_smoothing()
            self._smoother.jump_to(self._gains)
            self._write_gains_to_backend(self._gains)

    def is_smoothing_enabled(self) -> bool:
        return self._smoothing_enabled

    def set_slew_rate(self, db_per_sec: float) -> None:
        """Change the ramp rate in dB/s (higher is snappier, lower is smoother)."""
        self._smoother.set_slew(db_per_sec)

    def stop_smoothing(self) -> None:
        """Halt the ramp timer. Safe to call when it is not running."""
        if self._smooth_timer.isActive():
            self._smooth_timer.stop()

    def _push_targets(self) -> None:
        """Send the current gains to the backend, ramped or immediately."""
        self._update_preamp()

        if self._backend is None or not self._enabled:
            # Nothing to drive; keep the smoother in sync so a later
            # attach does not produce a ramp from stale values.
            self._smoother.jump_to(self._gains)
            return

        if not self._smoothing_enabled:
            self._smoother.jump_to(self._gains)
            self._write_gains_to_backend(self._gains)
            return

        self._smoother.set_targets(self._gains)
        if not self._smooth_timer.isActive():
            self._smooth_timer.start()

    def _on_smooth_tick(self) -> None:
        """Advance the ramp one tick and push the interpolated curve."""
        dt = SMOOTHING_INTERVAL_MS / 1000.0
        values, changed = self._smoother.tick(dt)
        if changed:
            self._write_gains_to_backend(values)
        if self._smoother.settled:
            self._smooth_timer.stop()

    def _write_gains_to_backend(self, values: Sequence[float]) -> None:
        """Push a full curve to the backend in a single call."""
        backend = self._backend
        if backend is None:
            return
        try:
            setter = getattr(backend, "set_band_gains", None)
            if callable(setter):
                setter(list(values))
                return
            for index, gain in enumerate(values):
                backend.set_band_gain(index, gain)
        except Exception as exc:
            logger.warning("Failed to write gains to backend: %s", exc)

    def _apply_all_to_backend(self) -> None:
        """Force the full state (gains + preamp + bypass) into the backend."""
        backend = self._backend
        if backend is None:
            return
        if hasattr(backend, "bypass"):
            try:
                backend.bypass(not self._enabled)
            except Exception as exc:
                logger.debug("Backend bypass failed: %s", exc)
        if not self._enabled:
            return
        self._update_preamp(force=True)
        self._write_gains_to_backend(self._gains)

    # ------------------------------------------------------------------
    # Band metadata (convenience for the UI)
    # ------------------------------------------------------------------
    @staticmethod
    def band_frequency(band_index: int) -> int:
        return BAND_FREQUENCIES[band_index]

    @staticmethod
    def band_label(band_index: int) -> str:
        return BAND_LABELS[band_index]

    @staticmethod
    def preset_names() -> List[str]:
        return list(PRESET_NAMES)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def to_dict(self) -> dict[str, object]:
        """Serialisable snapshot of the equalizer state."""
        return {
            "enabled": self._enabled,
            "preset": self._current_preset,
            "gains": list(self._gains),
            "auto_preamp": self._auto_preamp,
            "preamp": self._manual_preamp_db,
        }

    def from_dict(self, data: dict[str, object]) -> None:
        """Restore state from :meth:`to_dict` output. Unknown keys are ignored."""
        raw = data.get("gains", self._gains)
        gains = list(raw)[:NUM_BANDS] if isinstance(raw, (list, tuple)) else list(self._gains)
        gains += [DEFAULT_GAIN_DB] * (NUM_BANDS - len(gains))

        self._gains = [_clamp(g) for g in gains]
        self._current_preset = str(data.get("preset", "Custom"))
        self._auto_preamp = bool(data.get("auto_preamp", True))
        self._manual_preamp_db = _clamp(
            float(data.get("preamp", 0.0) or 0.0), PREAMP_MIN_DB, PREAMP_MAX_DB
        )

        # Restoring is not a slider drag: snap rather than ramp.
        self._smoother.jump_to(self._gains)
        self._enabled = bool(data.get("enabled", True))
        self._apply_all_to_backend()

        self.gainsChanged.emit(self.get_gains())
        self.enabledChanged.emit(self._enabled)

    def save_to_file(self, path: Union[str, Path]) -> bool:
        """Write the state to JSON. Returns False instead of raising on failure."""
        target = Path(path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Write-then-rename so a crash cannot leave a truncated file
            # that would fail to parse on the next launch.
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(
                json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            tmp.replace(target)
            return True
        except OSError as exc:
            logger.warning("Could not save equalizer settings to %s: %s", target, exc)
            return False

    def load_from_file(self, path: Union[str, Path]) -> bool:
        """Load state from JSON. Returns False if absent or unreadable."""
        source = Path(path)
        try:
            if not source.exists():
                return False
            data = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("equalizer settings must be a JSON object")
            self.from_dict(data)
            return True
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Could not load equalizer settings from %s: %s", source, exc)
            return False


# ---------------------------------------------------------------------------
# Backwards-compatible aliases
# ---------------------------------------------------------------------------

#: Older modules import ``EqualizerController``; it has always been the manager.
EqualizerController = EqualizerManager

BAND_FREQUENCIES_HZ = BAND_FREQUENCIES

__all__ = [
    "BAND_FREQUENCIES",
    "BAND_FREQUENCIES_HZ",
    "BAND_LABELS",
    "DEFAULT_GAIN_DB",
    "DEFAULT_HEADROOM_DB",
    "DEFAULT_SLEW_DB_PER_SEC",
    "DSPEqualizerBackend",
    "EqualizerController",
    "EqualizerManager",
    "GAIN_MAX_DB",
    "GAIN_MIN_DB",
    "GainSmoother",
    "NUM_BANDS",
    "PREAMP_MAX_DB",
    "PREAMP_MIN_DB",
    "PRESETS",
    "PRESET_NAMES",
    "VLCEqualizerBackend",
    "compute_auto_preamp",
    "dsp_available",
    "estimate_peak_gain_db",
    "vlc_available",
]
