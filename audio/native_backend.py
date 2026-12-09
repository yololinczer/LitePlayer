"""Local AAC preparation. Qt owns signals/polling; native owns playback state.

No PCM or native callbacks enter Python. All public methods run on the Qt thread.
Creation, metadata I/O and Open submission use one bounded Qt pool job. The pool
is joined explicitly before NativePlayer.shutdown on application exit.
"""
from dataclasses import dataclass
import importlib
import logging
import os
from pathlib import Path
import threading
import math
import stat as file_stat
import time

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, pyqtSignal

logger = logging.getLogger(__name__)


def quiesced(snapshot):
    """Closed is logical; output retirement and media completion are separate."""
    return (snapshot.state == 'Closed' and snapshot.generation is None
            and snapshot.native_epoch is None and not snapshot.output_active
            and snapshot.worker_done)


@dataclass(frozen=True)
class NativeBackendCapabilities:
    local_aac: bool = True
    pause: bool = True
    seek: bool = False  # per-source snapshot enables this after Rust evidence
    logical_position: bool = True
    volume: bool = True
    mute: bool = True
    network: bool = True  # each remote representation still requires the strict gate
    gapless: bool = False


def candidate(path):
    """Cheap pre-routing only; metadata validation occurs off the Qt thread."""
    from audio.backend_policy import native_candidate
    return native_candidate(path)


def supported_local(path):
    from mutagen import MutagenError, File
    from mutagen.mp4 import MP4
    try:
        info = MP4(path).info
    except MutagenError as exc:
        # Valid media in another container is compatibility routing; malformed
        # MP4 is a typed source failure, never a successful zero-audio Ended.
        try:
            other = File(path)
        except (MutagenError, EOFError) as invalid:
            raise ValueError('InvalidSource') from invalid
        if other is None or isinstance(other, MP4):
            raise ValueError('InvalidSource') from exc
        return False
    if not all(hasattr(info, name) for name in ('codec', 'channels', 'sample_rate')):
        raise ValueError('InvalidSource')
    if info.channels <= 0 or info.sample_rate <= 0:
        raise ValueError('InvalidSource')
    return (info.codec == 'mp4a.40.2' and info.channels == 2
            and info.sample_rate in (44100, 48000))


class _Signals(QObject):
    done = pyqtSignal(int, object)


class _RetireJob(QRunnable):
    def __init__(self, token, shared, signals):
        super().__init__()
        self.token, self.shared, self.signals = token, shared, signals

    def run(self):
        try:
            terminal_failure = None
            terminal_snapshot = None
            player = self.shared.get('player')
            if player is not None:
                try:
                    terminal_snapshot = player.shutdown()
                except Exception as exc:
                    # Playback failure can be returned by a completed join.
                    # Only the frozen Native completion fact proves retirement;
                    # an exception string never releases this barrier.
                    if getattr(player, 'retirement_complete', False) is not True:
                        raise
                    terminal_failure = str(exc)
                self.shared.pop('player', None)
            result = {'kind': 'retired', 'terminal_failure': terminal_failure,
                      'player': player, 'snapshot': terminal_snapshot,
                      'first_core_error': getattr(player, 'first_core_error', None),
                      'server_loss': getattr(player, 'pipewire_server_loss', None)}
        except Exception as exc:
            result = {'kind': 'error', 'code': 'NativeRetirementFailed', 'detail': str(exc)}
        self.signals.done.emit(self.token, result)


class _OpenJob(QRunnable):
    def __init__(self, token, path, timeline, shared, cancelled, signals):
        super().__init__()
        self.token, self.path, self.timeline = token, path, timeline
        self.shared, self.cancelled, self.signals = shared, cancelled, signals

    def run(self):
        result = {'kind': 'cancelled'}
        capability = None
        try:
            if not self.cancelled.is_set():
                from core.cache import StreamInfo
                if isinstance(self.path, StreamInfo):
                    from audio.remote_preparation import RemoteOpenJob
                    result = RemoteOpenJob.run(self.path, self.shared, self.cancelled)
                    self.signals.done.emit(self.token, result)
                    return
                identity = None
                if self.shared.get('check_runtime'):
                    stat = os.stat(self.path)
                    if not file_stat.S_ISREG(stat.st_mode):
                        raise ValueError('InvalidSource')
                    identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                if not supported_local(self.path):
                    result = {'kind': 'unsupported', 'reason': 'UnsupportedNativeScope'}
                else:
                    player = self.shared.get('player')
                    module = None
                    if self.shared.get('check_runtime'):
                        from audio.backend_policy import certified_platform
                        if not certified_platform():
                            raise RuntimeError('NativePlatformUncertified')
                    if player is None or self.shared.get('check_runtime'):
                        try:
                            module = importlib.import_module('liteplayer_native')
                            if self.shared.get('check_runtime'):
                                from audio.backend_policy import runtime_compatibility
                                if 'runtime_versions' not in self.shared:
                                    self.shared['runtime_versions'] = runtime_compatibility(module)
                                capability = module.inspect_local(self.path)
                                if not capability.can_play:
                                    result = ({'kind': 'error', 'code': 'InvalidSource', 'detail': capability.reason,
                                               'capability': capability}
                                              if capability.reason == 'InvalidSource' else
                                              {'kind': 'unsupported', 'reason': capability.reason, 'capability': capability})
                                    self.signals.done.emit(self.token, result)
                                    return
                            if self.cancelled.is_set():
                                self.signals.done.emit(self.token, {'kind': 'cancelled'})
                                return
                            if player is None:
                                player = module.NativePlayer()
                                self.shared['player'] = player
                        except (ImportError, OSError) as exc:
                            raise RuntimeError('NativeUnavailable') from exc
                    levels = self.shared.get('levels')
                    if levels is not None and not self.cancelled.is_set():
                        for method, value in (('try_set_volume', levels[0]), ('try_set_muted', levels[1])):
                            deadline = time.monotonic() + 10
                            while not self.cancelled.is_set():
                                if time.monotonic() > deadline:
                                    raise RuntimeError('Volume preparation timed out')
                                receipt = getattr(player, method)(value)
                                while (answer := receipt.poll()) is None:
                                    if self.cancelled.is_set():
                                        break
                                    if time.monotonic() > deadline:
                                        raise RuntimeError('Volume preparation timed out')
                                    time.sleep(.001)
                                if self.cancelled.is_set():
                                    break
                                if answer.error_code == 'QueueFull':
                                    time.sleep(.001)
                                    continue
                                if answer.error_code:
                                    raise RuntimeError(answer.error_code)
                                break
                        self.shared['levels_sent'] = levels
                    if not self.cancelled.is_set():
                        if identity is not None:
                            stat = os.stat(self.path)
                            current = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                            if current != identity:
                                raise ValueError('SourceChangedDuringPreparation')
                        result = {'kind': 'opened', 'receipt': player.try_open_local(
                            self.path, self.timeline), 'capability': capability}
        except (OSError, ValueError) as exc:
            result = {'kind': 'error', 'code': 'InvalidSource', 'detail': str(exc)}
        except RuntimeError as exc:
            code = str(exc)
            if code not in ('NativeRuntimeAlreadyActive', 'NativeRuntimeRestartUnsupported',
                            'NativePlatformUncertified', 'NativeAbiMismatch', 'NativeVersionUncertified', 'NativeRetirementFailed'):
                code = 'NativeUnavailable'
            result = {'kind': 'error', 'code': code, 'detail': str(exc)}
        except Exception as exc:
            result = {'kind': 'error', 'code': 'NativeUnavailable', 'detail': str(exc)}
        self.signals.done.emit(self.token, result)


class NativeRustBackend(QObject):
    """One persistent player per AudioEngine, with constant-size polling state."""
    output_route_changed = pyqtSignal(str, object)
    observed = pyqtSignal(int, object)
    unsupported = pyqtSignal(int)
    unavailable = pyqtSignal(int, str)
    accepted = pyqtSignal(int)
    retired = pyqtSignal()
    terminal_retirement = pyqtSignal(object, object)
    failed = pyqtSignal(int, str)
    capabilities = NativeBackendCapabilities()

    def __init__(self, parent=None, *, automatic_fallback=False, check_runtime=False):
        super().__init__(parent)
        self._shared = {'check_runtime': True} if check_runtime else {}
        self._refresh = self._refresh_pool = self._refresh_resolver = None
        self.automatic_fallback = automatic_fallback
        self.retiring = False
        self._retired = False
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._signals = _Signals(self)
        self._signals.done.connect(self._opened, Qt.ConnectionType.QueuedConnection)
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self.poll)
        self._token = 0
        self._cancelled = None
        self._job_active = False
        self._next_open = None
        self._open_spec = None
        self._fallback = False
        self._pending = {}  # fixed slots: snapshot, command, open, volume, mute
        self._intent = None
        self._seek = None  # latest-only target, never an unbounded list
        self._generation = None
        self._failed_token = None
        from audio.output_route import OutputRouteController
        self.output_route = OutputRouteController(lambda: self._shared.get('player'), self.output_route_changed.emit)
        self.error_code = None
        self.snapshot = None
        self._shift_binding = None
        self._successor_binding = None
        self._closed = False
        self.seek_attempts = self.seek_submitted = self.queue_full = 0
        self._timer.start()

    def configure_remote(self, pool, resolver, invalidate=None):
        self._refresh_pool, self._refresh_resolver = pool, resolver
        self._refresh_invalidate = invalidate

    def register_source_shift(self, authority, source):
        """One target identity; no URL or new resolver owner."""
        self._shift_binding = (authority, source)

    def register_successor(self, authority, target, transport):
        self._successor_binding = (authority, target, transport)

    def _matching_successor(self, snapshot):
        binding = self._successor_binding
        fact = getattr(getattr(snapshot, 'preparation', None), 'successor', None)
        if binding is None or fact is None or fact.state != 'Committed':
            return False
        from uuid import UUID
        authority, target, _ = binding
        return (fact.authority_id == authority.authority_id
                and fact.old_generation == self._generation == authority.playback_generation
                and fact.new_generation == snapshot.generation == authority.playback_generation + 1
                and bytes(fact.from_queue_entry_id) == UUID(authority.queue.from_queue_entry_id).bytes
                and bytes(fact.to_queue_entry_id) == UUID(target.queue_entry_id).bytes)

    def adopt_successor(self, authority, snapshot, token):
        if not self._matching_successor(snapshot) or self._successor_binding[0].authority_id != authority.authority_id:
            raise ValueError('SuccessorBackendAuthorityMismatch')
        _, target, _ = self._successor_binding
        self._successor_binding = None
        self._generation, self._token = snapshot.generation, token
        self.snapshot = None if self._retired else snapshot
        self._intent = self._seek = None
        self._cancel_refresh()
        if self._retired:
            return  # Adopt the proven identity without recreating media work.
        from core.canonical_tracks import Provider
        if target.source.identity.provider != Provider.LOCAL:
            from services.playback_preparation import NativeSourceRefreshBridge
            if self._refresh is None:
                self._refresh = NativeSourceRefreshBridge(self._shared['player'], target.source,
                    self._refresh_resolver, self._refresh_pool, self)
            else:
                self._refresh.bind_source(target.source, self._refresh_resolver)
        elif self._refresh is not None:
            self._refresh.bind_source(target.source, self._refresh_resolver)

    def _observe_source_shift(self, snapshot):
        binding = self._shift_binding
        prep = snapshot.preparation
        if binding is None or prep.state != 'Committed' or prep.active is None:
            return
        authority, source = binding
        actual = prep.active
        from uuid import UUID
        if ((actual.generation, actual.media_epoch, actual.source_revision) !=
                (authority.generation, authority.media_epoch + 1, authority.source_revision + 1)
                or bytes(actual.canonical_id) != UUID(authority.canonical_id).bytes
                or bytes(actual.queue_entry_id) != UUID(authority.queue_entry_id).bytes
                or bytes(actual.selected_source) != source.key):
            return
        self._shift_binding = None
        if self._refresh is None:
            from core.canonical_tracks import Provider
            if source.identity.provider == Provider.LOCAL:
                return
            from services.playback_preparation import NativeSourceRefreshBridge
            self._refresh = NativeSourceRefreshBridge(self._shared['player'], source,
                self._refresh_resolver, self._refresh_pool, self)
        else:
            self._refresh.bind_source(source, self._refresh_resolver)
        self._refresh.on_request = getattr(self, '_refresh_invalidate', None)

    def open_remote(self, info, token):
        self.open_local(info, token, _remote=True)

    def _cancel_refresh(self):
        if self._refresh is not None:
            self._refresh.bind_source(self._refresh.source, self._refresh.resolver)

    def open_local(self, path, token, *, timeline=None, _remote=False):
        self.output_route.retire()
        self._successor_binding = None
        self._shift_binding = None
        self._cancel_refresh()
        self._token = token
        if self.retiring or self._retired:
            self._failed_token = None
            self._error('NativeRuntimeRestartUnsupported')
            return
        self._failed_token = None
        self.error_code = None
        self._shared.pop('last_capability', None)
        self._fallback = False
        self._preopen_unavailable = None
        self._generation = None
        self.snapshot = None
        self._intent = self._seek = None
        self._pending.clear()
        if self._cancelled is not None:
            self._cancelled.set()
        self._open_spec = (token, path if _remote else os.fspath(path), timeline)
        self._next_open = self._open_spec
        self._start_open()

    def _start_open(self):
        if self._closed or self._job_active or self._next_open is None:
            return
        token, path, timeline = self._next_open
        self._next_open = None
        self._job_active = True
        from audio.remote_preparation import Cancellation
        self._cancelled = Cancellation()
        self._pool.start(_OpenJob(token, path, timeline, self._shared,
                                  self._cancelled, self._signals))

    def _opened(self, token, result):
        if self._closed:
            return
        self._job_active = False
        if result['kind'] == 'retired':
            if getattr(self, 'first_core_error', None) is None:
                self.first_core_error = result.get('first_core_error')
            if getattr(self, 'server_loss', None) is None:
                self.server_loss = result.get('server_loss')
            self.terminal_failure = result.get('terminal_failure')
            self.retiring = False
            self._retired = True
            self._pending.clear()
            self.snapshot = None
            self.terminal_retirement.emit(result.get('player'), result.get('snapshot'))
            self.retired.emit()
            return
        if result['kind'] == 'error' and result['code'] == 'NativeRetirementFailed':
            # Retirement is process-scoped, even if a replacement changed token.
            # Keep the owner reserved; no Legacy output may start without join.
            self._failed_token = None
            self._error(result['code'], result['detail'])
            return
        if token == self._token:
            if result.get('capability') is not None:
                self._shared['last_capability'] = result['capability']
            kind = 'cancelled' if self._cancelled.is_set() else result['kind']
            if kind == 'opened':
                if result.get('remote_source') is not None:
                    from services.playback_preparation import NativeSourceRefreshBridge
                    if self._refresh is None:
                        self._refresh = NativeSourceRefreshBridge(self._shared['player'], result['remote_source'], self._refresh_resolver, self._refresh_pool, self)
                    else:
                        self._refresh.bind_source(result['remote_source'], self._refresh_resolver)
                if self._refresh is not None:
                    self._refresh.on_request = getattr(self, '_refresh_invalidate', None)
                self._pending['open'] = result['receipt']
            elif kind == 'unsupported':
                if self._shared.get('player') is None:
                    self.unsupported.emit(token)
                else:
                    self._fallback = True
                    self._intent = 'stop'
            elif kind == 'error':
                code = result['code']
                if self.automatic_fallback and code in (
                        'NativeUnavailable', 'NativePlatformUncertified', 'NativeAbiMismatch',
                        'NativeVersionUncertified', 'NativeRuntimeRestartUnsupported'):
                    # No Open was submitted; an existing host still needs the
                    # same Closed barrier as an unsupported-source handoff.
                    if self.has_runtime:
                        self._fallback = True
                        self._intent = 'stop'
                        self._preopen_unavailable = code
                    else:
                        self.unavailable.emit(token, code)
                else:
                    self._error(code, result['detail'])
        elif self._next_open is None and self._shared.get('player') is not None:
            self._intent = 'stop'
        self._start_open()

    @property
    def has_runtime(self):
        return self._shared.get('player') is not None

    def stop_for(self, token):
        self._shared.pop('last_capability', None)
        self._token = token
        if self.retiring or self._retired:
            return
        self.command('stop')

    def retire_failed_host(self):
        """Fatal retirement joins off-GUI; never used for preference toggles."""
        if self.retiring or self._retired:
            return
        self.retiring = True
        self._pending.clear()
        self._intent = self._seek = None
        self._next_open = None
        if self._cancelled is not None:
            self._cancelled.set()
        self._job_active = True
        # The same max-one worker serializes any in-flight preparation and join.
        self._pool.start(_RetireJob(self._token, self._shared, self._signals))

    def command(self, operation):
        if self._closed:
            return
        if self._intent == 'stop' and operation != 'stop':
            return
        if operation == 'stop':
            self.output_route.retire()
            self._cancel_refresh()
            self._failed_token = None
            self._fallback = False
            if self._cancelled is not None:
                self._cancelled.set()
            self._next_open = None
            self._seek = None
        self._intent = operation

    def set_levels(self, volume, muted):
        volume = float(volume)
        if not math.isfinite(volume) or not 0 <= volume <= 1:
            raise ValueError('VolumeOutOfRange')
        self._shared['levels'] = (volume, bool(muted))

    def seek_ns(self, position):
        self.seek_attempts += 1
        if self._intent == 'stop' or self.snapshot is None or not self.snapshot.can_seek:
            return False
        self._seek = int(position)
        return True

    def _error(self, code, detail=''):
        if self._failed_token == self._token:
            return
        player = self._shared.get('player')
        self.first_core_error = getattr(player, 'first_core_error', None)
        if code == 'PipeWireServerLost':
            self.server_loss = getattr(player, 'pipewire_server_loss', None)
            self.output_route.server_lost()
        self._failed_token = self._token
        self.error_code = code
        self.snapshot = None
        self._pending.clear()
        self._intent = self._seek = None
        logger.warning('Native backend %s: %s', code, detail)
        self.failed.emit(self._token, code)

    def poll(self):
        if self._closed or self.retiring or self._retired or self._failed_token == self._token:
            return
        player = self._shared.get('player')
        if player is None:
            return
        if getattr(player, 'pipewire_server_loss', None) is not None:
            # A retained Native lifecycle fact dominates older queued snapshots.
            self._error('PipeWireServerLost')
            return
        self.output_route.poll()
        poll_token = self._token
        for key, receipt in tuple(self._pending.items()):
            result = receipt.poll()
            if result is None:
                continue
            self._pending.pop(key, None)
            if result.error_code:
                code = result.error_code
                if code == 'QueueFull':
                    self.queue_full += 1
                    if key == 'open':
                        self._next_open = self._open_spec
                        self._start_open()
                elif code not in ('Superseded', 'InvalidPlaybackState',
                                  'SeekMappingUnavailable', 'SeekOutputUnrealizable', 'TerminalCompletionCommitted',
                                  'SeekTargetOutOfRange', 'RouteBusy', 'OutputRouteRejected', 'StaleOutputRoute', 'ActiveOutputLost'):
                    self._error(code, result.detail)
                    return
                continue
            if result.snapshot is not None and getattr(result.snapshot, 'failure', None) == 'PipeWireServerLost':
                self._error('PipeWireServerLost')
                return
            if key in ('volume', 'mute'):
                continue
            if key == 'open':
                self._generation = result.snapshot.generation
                self.output_route.activate()
                self.accepted.emit(self._token)
                if self._token != poll_token or self._closed:
                    return
            if result.snapshot is not None and (
                    result.snapshot.generation == self._generation
                    or self._matching_successor(result.snapshot)
                    or result.snapshot.state == 'Closed'):
                successor = self._matching_successor(result.snapshot)
                self.snapshot = result.snapshot
                self.output_route.observe(self.snapshot)
                if self._shift_binding is not None:
                    self._observe_source_shift(self.snapshot)
                if self._refresh is not None:
                    self._refresh.observe(self.snapshot)
                if self._fallback and quiesced(self.snapshot):
                    self._fallback = False
                    code = getattr(self, '_preopen_unavailable', None)
                    self._preopen_unavailable = None
                    if code:
                        self.unavailable.emit(self._token, code)
                    else:
                        self.unsupported.emit(self._token)
                else:
                    self.observed.emit(self._token, self.snapshot)
                if successor and self._generation != result.snapshot.generation:
                    self._shared['player'].try_stop()
                    self._error('SuccessorAdoptionMissing')
                    return
                if self._token != poll_token or self._closed:
                    return
        if self._job_active or self._next_open is not None:
            return
        wanted = self._shared.get('levels')
        if wanted is not None and wanted != self._shared.get('levels_sent') and not any(k in self._pending for k in ('volume', 'mute')):
            receipts = [('volume', player.try_set_volume(wanted[0])),
                        ('mute', player.try_set_muted(wanted[1]))]
            full = False
            for key, receipt in receipts:
                result = receipt.poll()
                if result is not None and result.error_code == 'QueueFull':
                    self.queue_full += 1
                    full = True
                else:
                    self._pending[key] = receipt
            if not full:
                self._shared['levels_sent'] = wanted
        if self._intent is not None and 'command' not in self._pending:
            op = self._intent
            receipt = getattr(player, 'try_' + op)()
            result = receipt.poll()
            if result is not None and result.error_code == 'QueueFull':
                self.queue_full += 1
            else:
                self._intent = None
                self._pending['command'] = receipt
        elif self._seek is not None and 'command' not in self._pending:
            receipt = player.try_seek_ns(self._seek)
            result = receipt.poll()
            if result is not None and result.error_code == 'QueueFull':
                self.queue_full += 1
            else:
                self.seek_submitted += 1
                self._seek = None
                self._pending['command'] = receipt
        if 'snapshot' not in self._pending and 'open' not in self._pending:
            self._pending['snapshot'] = player.try_snapshot()

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        if self._refresh is not None:
            self._refresh.close()
        self._timer.stop()
        if self._cancelled is not None:
            self._cancelled.set()
        self._next_open = None
        # Exit-only wait; local finite I/O, no GUI callback needed by this job.
        self._pool.waitForDone()
        player = self._shared.pop('player', None)
        if player is not None:
            player.shutdown()
        # Audio is quiescent before unrelated foreground/prefetch provider I/O
        # drains. The closed bridge cannot publish to this retired player.
        if self._refresh_pool is not None:
            self._refresh_pool.waitForDone()
        self._pending.clear()
