"""GUI-owned resolution scheduler/cache; workers only publish queued results.

Two jobs maximum, only one speculative job. A reserved foreground slot avoids
waiting for an uninterruptible prefetch. Obsolete queued work is removed, while
running yt-dlp calls drain cooperatively. No media bytes or URLs are persisted.
"""
from collections import OrderedDict, Counter
from dataclasses import dataclass, replace
import math
import re
import time
from PyQt6 import sip
from PyQt6.QtCore import QObject, QRunnable, QThreadPool, Qt, QTimer, pyqtSignal, pyqtSlot
from core.cache import StreamInfo
from core.playback_trace import event
from utils.track_identity import track_id

FORMAT_PROFILE = 'bestaudio[ext=m4a]/140/bestaudio'
_DRAINING = set()


def source_key(query, profile):
    return track_id({'query': query}), profile


@dataclass(frozen=True)
class CacheEntry:
    info: StreamInfo
    resolved_at: float
    expires_at: float | None
    safe_expiry_deadline: float


class ResolvedStreamCache:
    """Only the owner Qt thread accesses entries (workers never touch them).

    Unknown expiry: five-minute TTL, deliberately conservative and bounded.
    Known expiry: subtract 180 seconds. Deadlines use monotonic time so wall
    clock corrections after insertion cannot extend URL validity.
    """
    def __init__(self, max_entries=64, ttl=300, margin=180, clock=time.monotonic,
                 wall_clock=time.time):
        self.max_entries = max(1, max_entries)
        self.ttl, self.margin = ttl, margin
        self.clock, self.wall_clock = clock, wall_clock
        self.entries = OrderedDict()
        self.counters = Counter()

    def get(self, key):
        entry = self.entries.get(key)
        if entry is not None:
            valid = self.clock() < entry.safe_expiry_deadline
            if valid and not entry.info.url.startswith(('https://', 'http://')):
                from utils.audio_cache import valid_audio
                valid = valid_audio(entry.info.url)
            if valid:
                self.entries.move_to_end(key)
                self.counters['hit'] += 1
                return replace(entry.info, resolution_cache_hit=True,
                               http_headers=dict(entry.info.http_headers))
            self.entries.pop(key)
            self.counters['expired'] += 1
        self.counters['miss'] += 1
        return None

    def put(self, key, info):
        # Local cache files keep lease ownership in the existing StreamCache.
        # ResolvedStreamCache contains only transient remote payloads.
        if not info.transient_url:
            return
        match = re.search(r'(?:[?&](?:expire|expires)=|/expire/)(\d+)', info.url, re.I)
        expiry = float(match[1]) if match else None
        now = self.clock()
        lifetime = self.ttl if expiry is None else expiry - self.wall_clock() - self.margin
        if not math.isfinite(lifetime) or lifetime <= 0:
            return
        clean = replace(info, cache_lease=None, play_request_id=0, resolve_token=0,
                        resolution_cache_hit=False, http_headers=dict(info.http_headers))
        self.entries[key] = CacheEntry(clean, now, expiry, now + lifetime)
        self.entries.move_to_end(key)
        while len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)
            self.counters['evicted'] += 1

    def invalidate(self, key):
        self.entries.pop(key, None)
        self.counters['invalidated'] += 1

    def invalidate_if_url(self, key, failed_url):
        entry = self.entries.get(key)
        if entry is not None and entry.info.url == failed_url:
            self.invalidate(key)
            return True
        return False

    def clear(self):
        self.entries.clear()


class _Bridge(QObject):
    completed = pyqtSignal(object, object, object, object)


class _Job(QRunnable):
    def __init__(self, key, query, resolver, bridge, attempt):
        super().__init__()
        self.setAutoDelete(False)
        self.key, self.query, self.resolver, self.bridge = key, query, resolver, bridge
        self.attempt = attempt
        self.waiters = []
        self.background = True
        self.running = False

    def run(self):
        event('RESOLVE_START', self.attempt, self.key[0])
        info = error = None
        try:
            info = self.resolver(self.query)
            if not isinstance(info, StreamInfo) or not info.url:
                raise ValueError('Resolver не вернул playable source')
        except Exception as exc:
            # Provider exception text may contain a signed URL. UI gets a safe
            # type-based diagnostic; no secret-bearing exception is logged.
            error = 'Не удалось получить источник (' + type(exc).__name__ + ')'
        event('RESOLVE_END', self.attempt, self.key[0], success=error is None)
        self.bridge.completed.emit(self, self.key, info, error)


class PlaybackPreparation(QObject):
    resolved = pyqtSignal(int, object)
    failed = pyqtSignal(int, str, str)
    busy_changed = pyqtSignal(bool)

    def __init__(self, resolver, profile='vlc|' + FORMAT_PROFILE, parent=None, cache=None):
        super().__init__(parent)
        self.resolver, self.profile = resolver, profile
        self.cache = cache if cache is not None else ResolvedStreamCache()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.bridge = _Bridge(self)
        self.bridge.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self.jobs = OrderedDict()
        self.orphaned = set()  # Running force-replaced jobs need Python ownership until completion.
        self.retired = []
        self.closed = False
        self.telemetry = Counter()
        self._prefetched = OrderedDict()
        self._busy = False
        self._drain = QTimer(self)
        self._drain.setInterval(20)
        self._drain.timeout.connect(self._release)

    def request(self, query, token=None, attempt=0, force=False):
        if self.closed:
            return
        try:
            key = source_key(query, self.profile)
        except ValueError:
            if token is not None:
                self.failed.emit(token, query, 'Некорректный адрес источника')
            return
        event('RESOLVE_REQUEST', attempt, key[0])
        if force:
            self.cache.invalidate(key)
            old = self.jobs.pop(key, None)
            if old is not None:
                old.waiters.clear()
                self._prefetched.pop(key, None)
                if not old.running:
                    sip.delete(old)
                else:
                    self.orphaned.add(old)
        info = None if force else self.cache.get(key)
        if info is not None:
            if token is not None and key in self._prefetched:
                self._prefetched.pop(key)
                self.telemetry["prefetch_used"] += 1
            event('RESOLVE_CACHE_HIT', attempt, key[0])
            if token is not None:
                self.resolved.emit(token, replace(info, query=query, play_request_id=attempt))
            return
        event('RESOLVE_CACHE_MISS', attempt, key[0])
        job = self.jobs.get(key)
        if job is None:
            # A stale/invalidated prefetch is not a useful hit or join.
            if key in self._prefetched:
                self._prefetched.pop(key)
                self.telemetry["prefetch_unused"] += 1
            job = _Job(key, query, self.resolver, self.bridge, attempt)
            self.jobs[key] = job
            if token is None:
                self.telemetry["prefetch_started"] += 1
                self._prefetched[key] = None
                while len(self._prefetched) > self.cache.max_entries:
                    self._prefetched.popitem(last=False)
                    self.telemetry["prefetch_unused_evicted"] += 1
        else:
            self.telemetry['deduplicated'] += 1
            event('RESOLVE_JOIN', attempt, key[0], resolver_request_id=job.attempt)
        if token is not None:
            if key in self._prefetched:
                self._prefetched.pop(key)
                self.telemetry["prefetch_used"] += 1
            job.waiters.append((token, attempt, query))
            job.background = False
        self._pump()

    def invalidate_native_source(self, source):
        # A native expiry invalidates transient aliases for that representation.
        # This method runs only on the existing GUI snapshot observer.
        for key, entry in list(self.cache.entries.items()):
            if getattr(entry.info, 'remote_source', None) == source:
                self.cache.invalidate(key)

    def prefetch(self, query):
        # One latest pending candidate, plus at most one running speculative job.
        try:
            key = source_key(query, self.profile) if query else None
        except ValueError:
            query, key = '', None
        for old, job in list(self.jobs.items()):
            if old != key and not job.running and not job.waiters:
                self.jobs.pop(old)
                self._prefetched.pop(old, None)
                self.telemetry["prefetch_cancelled_pending"] += 1
                sip.delete(job)
        if query:
            self.request(query)

    def cancel_waiters(self):
        for key, job in list(self.jobs.items()):
            job.waiters.clear()
            if not job.running:
                self.jobs.pop(key)
                self._prefetched.pop(key, None)
                sip.delete(job)
        self._update_busy()

    def _pump(self):
        active = [j for j in (*self.jobs.values(), *self.orphaned) if j.running]
        pending = sorted((j for j in self.jobs.values() if not j.running), key=lambda j: j.background)
        for job in pending:
            if len(active) >= 2:
                break
            if job.background and active:
                # Do not let speculative jobs occupy both slots, or compete
                # with an active foreground resolution.
                continue
            if not self.pool.tryStart(job):
                self._drain.start()
                break
            job.running = True
            active.append(job)
            self.telemetry['resolver_calls'] += 1
            self.telemetry['peak_active'] = max(self.telemetry['peak_active'], len(active))
        self._update_busy()

    def _update_busy(self):
        busy = bool(self.jobs)
        if busy != self._busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    def _completed(self, job, key, info, error):
        if self.jobs.get(key) is not job:
            self.orphaned.discard(job)
            self.retired.append(job)
            if isinstance(info, StreamInfo) and info.cache_lease is not None:
                info.cache_lease.close()
            self._drain.start()
            self._pump()
            self._release()
            return
        self.jobs.pop(key, None)
        self.retired.append(job)
        if not self.closed and error is None:
            self.cache.put(key, info)
        elif key in self._prefetched:
            self._prefetched.pop(key)
            self.telemetry["prefetch_failed"] += 1
        # Each consumer owns a generation; Streamer validates before publishing.
        for token, attempt, query in job.waiters if not self.closed else ():
            event('RESOLVE_DELIVERED' if error is None else 'PLAYBACK_FAILED',
                  attempt, key[0], resolver_request_id=job.attempt)
            if error is None:
                # Local disk payload leases cannot be shared among consumers.
                payload = replace(info, query=query, play_request_id=attempt)
                if info.cache_lease is not None:
                    from utils.audio_cache import pin
                    try:
                        payload = replace(payload, cache_lease=pin(info.url))
                    except (OSError, ValueError):
                        self.failed.emit(token, query, 'Файл кэша больше недоступен')
                        continue
                self.resolved.emit(token, payload)
            else:
                self.failed.emit(token, query, error)
        if isinstance(info, StreamInfo) and info.cache_lease is not None:
            info.cache_lease.close()
        self._pump()
        self._drain.start()
        self._release()

    def _release(self):
        if self.pool.waitForDone(0):
            for job in self.retired:
                if not sip.isdeleted(job):
                    sip.delete(job)
            self.retired.clear()
            if not self.jobs and not self.orphaned:
                self._drain.stop()
                if self.closed:
                    _DRAINING.discard(self)
        if not self.closed and any(not job.running for job in self.jobs.values()):
            self._pump()

    def is_idle(self):
        idle = not self.jobs and not self.orphaned and self.pool.waitForDone(0)
        if idle and self.retired:
            self._release()
        return idle

    def shutdown(self):
        self.closed = True
        self.cancel_waiters()
        self.cache.clear()
        if not self.is_idle():
            self.setParent(None)
            _DRAINING.add(self)
            self._drain.start()
        return self.is_idle()


class _RefreshSignals(QObject):
    completed = pyqtSignal(object, object, object)


class _RefreshJob(QRunnable):
    def __init__(self, authority, source, resolver, signals):
        import threading
        super().__init__()
        self.setAutoDelete(True)
        self.authority, self.source, self.resolver, self.signals = authority, source, resolver, signals
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.times = {}

    def run(self):
        from services.playback_source_refresh import refresh_playback_source, SourceRefreshError
        self.times['resolver_start'] = time.monotonic_ns()
        candidate = code = None
        try:
            candidate = refresh_playback_source(
                self.source, self.authority.reason, self.resolver,
                cancelled=self.cancelled, deadline=time.monotonic() + 15)
        except SourceRefreshError as exc:
            code = exc.code.value
        except Exception:
            code = 'MalformedCandidate'
        self.times['resolver_complete'] = time.monotonic_ns()
        try:
            self.signals.completed.emit(self, candidate, code)
        except (RuntimeError, ReferenceError):
            pass
        finally:
            self.finished.set()


class NativeSourceRefreshBridge(QObject):
    """Opt-in playback-source renewal on an existing preparation QThreadPool.

    Owner calls observe from its existing native snapshot poll (normally50ms).
    No timer, native callback thread, global executor or production routing change.
    At most one resolver operation, one current authority and one command receipt.
    """
    def __init__(self, player, source, resolver, pool, parent=None, *, ca_pem=None):
        super().__init__(parent)
        from services.playback_source_refresh import LogicalPlaybackSource
        if not isinstance(source, LogicalPlaybackSource) or not isinstance(pool, QThreadPool):
            raise TypeError('InvalidRefreshBridge')
        self.player, self.source, self.resolver, self.pool = player, source, resolver, pool
        self.ca_pem = ca_pem
        self.signals = _RefreshSignals(self)
        self.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self.job = self.authority = self.receipt = None
        self.closed = False
        self.last_started = None
        self.on_request = None
        self.telemetry = Counter()
        self.last_times = {}

    def bind_source(self, source, resolver, *, ca_pem=None):
        """Rebind the one host-owned observer after a track replacement.

        An old operation drains cooperatively before the latest authority starts;
        there is no runnable or response queue per replaced track.
        """
        from services.playback_source_refresh import LogicalPlaybackSource
        if self.closed or not isinstance(source, LogicalPlaybackSource):
            raise ValueError('InvalidRefreshBinding')
        if self.job is not None:
            self.job.cancelled.set()
        self.authority = self.receipt = None
        self.source, self.resolver, self.ca_pem = source, resolver, ca_pem
        self.last_started = None
        self.last_times = {}

    def observe(self, snapshot):
        if self.closed:
            return
        if sip.isdeleted(self):
            self.close()
            return
        authority = snapshot.refresh_request
        self.authority = authority
        if self.receipt is not None and self.receipt.poll() is not None:
            self.last_times['native_acknowledged'] = time.monotonic_ns()
            self.receipt = None
        if self.job is not None:
            if authority is None or authority.request_id != self.job.authority.request_id:
                self.job.cancelled.set()
            return
        if authority is None or authority.request_id == self.last_started:
            return
        if bytes(authority.source_key) != self.source.key:
            self.receipt = self.player.try_reject_source_refresh(authority, 'SourceMismatch')
            self.last_started = authority.request_id
            return
        self.last_started = authority.request_id
        self.last_times = {'python_visible': time.monotonic_ns()}
        if self.on_request is not None:
            self.on_request(self.source)
        self.job = _RefreshJob(authority, self.source, self.resolver, self.signals)
        self.telemetry['requests'] += 1
        self.pool.start(self.job)

    @pyqtSlot(object, object, object)
    def _completed(self, job, candidate, code):
        if self.closed or self.job is not job:
            return
        self.job = None
        self.last_times.update(job.times)
        current = self.authority
        if current is None or current.request_id != job.authority.request_id or job.cancelled.is_set():
            self.telemetry['stale'] += 1
            return
        try:
            if code is None:
                self.receipt = self.player.try_apply_refreshed_source(
                    job.authority, list(candidate.source.key), candidate.url,
                    list(candidate.headers), self.ca_pem)
                self.telemetry['submitted'] += 1
            else:
                self.receipt = self.player.try_reject_source_refresh(job.authority, code)
                self.telemetry['failures'] += 1
        except (ValueError, TypeError):
            self.receipt = self.player.try_reject_source_refresh(job.authority, 'MalformedCandidate')
            self.telemetry['failures'] += 1
        self.last_times['native_submitted'] = time.monotonic_ns()

    def close(self):
        """Cancel this operation; existing pool owner explicitly joins at app exit.

        An uninterruptible third-party resolver cannot be killed safely. Its one
        bounded job drains without native authority or live bridge callbacks.
        """
        if self.closed:
            return
        self.closed = True
        self.authority = self.receipt = None
        if self.job is not None:
            job, self.job = self.job, None
            job.cancelled.set()
            # QThreadPool owns an auto-delete runnable until run() returns.
            # Never tryTake/delete it: completion can race native deletion.
            # A queued cancelled stub exits without calling the provider.
        try:
            self.signals.completed.disconnect(self._completed)
        except (RuntimeError, TypeError):
            pass  # An explicitly destroyed QObject parent already disconnected it.
