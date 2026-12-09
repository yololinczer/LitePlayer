"""Bounded on-disk cache for cover art and other cached blobs.

The previous cover cache in ``utils/cover_loader.py`` wrote one ``*.img``
file per URL and never deleted anything, so the directory grew without
limit (the shipped repository already carried ~9.5 MB across 106 files,
most of them orphaned by long-dead search results).

:class:`DiskCacheManager` adds a size ceiling and a TTL, evicting in
least-recently-used order. It is deliberately dependency-free — no Qt, no
sqlite — so it can be unit-tested and reused from any thread.

Recency tracking
----------------
LRU ordering uses the file's *modification* time rather than its access
time. ``atime`` looks like the obvious choice, but it is unreliable in
practice: Linux mounts default to ``relatime`` (atime is only refreshed
once a day), and Windows often has ``NtfsDisableLastAccessUpdate``
enabled. :meth:`DiskCacheManager.touch` therefore bumps ``mtime``
explicitly on every cache hit, which is portable and cheap.

Writes and touches stamp the file with a strictly increasing timestamp
rather than with the bare wall clock. Several cache operations routinely
land inside the same clock tick, and the resulting identical mtimes make
eviction order arbitrary — a file touched moments ago could be dropped
ahead of an untouched neighbour. See :meth:`DiskCacheManager._stamp`.

Thread safety
-------------
All public methods take a re-entrant lock. Writes go to a temporary file
in the same directory and are then atomically renamed into place, so a
crash or a concurrent reader never observes a half-written image.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Iterable, Optional

logger = logging.getLogger(__name__)

DEFAULT_MAX_BYTES: Final[int] = 50 * 1024 * 1024  # 50 MB
DEFAULT_TTL_SECONDS: Final[float] = 30.0 * 24 * 3600  # 30 days
DEFAULT_SUFFIX: Final[str] = ".img"

#: Minimum interval between automatic prunes triggered by :meth:`put`.
_AUTO_PRUNE_INTERVAL: Final[float] = 30.0

#: Smallest gap forced between two consecutive cache stamps, in seconds.
#: Large enough to survive the 10 ms mtime granularity of older
#: filesystems, small enough that bursts barely run ahead of the clock.
_STAMP_TICK: Final[float] = 0.01

#: How far a stamp may run ahead of the wall clock before it is capped.
_STAMP_MAX_DRIFT: Final[float] = 5.0


@dataclass(frozen=True, slots=True)
class CacheEntry:
    """One file in the cache."""

    path: Path
    size: int
    mtime: float

    @property
    def age(self) -> float:
        """Seconds since this entry was last written or touched."""
        return max(0.0, time.time() - self.mtime)


@dataclass(frozen=True, slots=True)
class PruneResult:
    """Summary of a :meth:`DiskCacheManager.prune` call."""

    removed_files: int = 0
    removed_bytes: int = 0
    expired_files: int = 0
    evicted_files: int = 0
    remaining_files: int = 0
    remaining_bytes: int = 0

    def __str__(self) -> str:
        return (
            f"removed {self.removed_files} file(s) / "
            f"{self.removed_bytes / 1024:.0f} KiB "
            f"({self.expired_files} expired, {self.evicted_files} evicted); "
            f"{self.remaining_files} file(s) / "
            f"{self.remaining_bytes / 1024 / 1024:.1f} MiB remain"
        )


class DiskCacheManager:
    """Size- and age-bounded directory of cached blobs.

    Args:
        directory: Cache directory. Created if missing.
        max_bytes: Soft ceiling on total size. ``prune`` evicts the
            least-recently-used entries until the total fits.
        ttl_seconds: Entries older than this are removed regardless of
            size. Pass ``None`` to disable expiry.
        suffix: File extension managed by this instance. Files with any
            other extension are ignored, so several caches can safely
            share a directory.
        target_ratio: After an eviction the cache is trimmed to this
            fraction of ``max_bytes``. Trimming below the ceiling avoids
            re-running a full prune on every single subsequent write.
    """

    def __init__(
        self,
        directory: str | os.PathLike[str],
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        ttl_seconds: Optional[float] = DEFAULT_TTL_SECONDS,
        suffix: str = DEFAULT_SUFFIX,
        target_ratio: float = 0.9,
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if not 0.1 <= target_ratio <= 1.0:
            raise ValueError("target_ratio must be within [0.1, 1.0]")

        self._dir = Path(directory).expanduser()
        self._max_bytes = int(max_bytes)
        self._ttl = float(ttl_seconds) if ttl_seconds else None
        self._suffix = suffix if suffix.startswith(".") else f".{suffix}"
        self._target_ratio = float(target_ratio)
        self._lock = threading.RLock()
        self._last_auto_prune = 0.0
        self._clock = 0.0  # last stamp issued; see _stamp()

        self._ensure_dir()

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def directory(self) -> Path:
        return self._dir

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def ttl_seconds(self) -> Optional[float]:
        return self._ttl

    def set_max_bytes(self, max_bytes: int) -> None:
        """Change the size ceiling and immediately re-prune if needed."""
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        with self._lock:
            self._max_bytes = int(max_bytes)
        self.prune()

    def set_ttl_seconds(self, ttl_seconds: Optional[float]) -> None:
        """Change the expiry window. ``None`` disables expiry."""
        with self._lock:
            self._ttl = float(ttl_seconds) if ttl_seconds else None
        self.prune()

    # ------------------------------------------------------------------
    # Key / path helpers
    # ------------------------------------------------------------------
    def key_for(self, identifier: str) -> str:
        """Hash an arbitrary string (usually a URL) into a filesystem-safe key.

        SHA-1 is used for continuity with the existing on-disk files, which
        the previous ``CoverLoader`` named ``sha1(url).hexdigest() + ".img"``.
        This is a cache key, not a security primitive.
        """
        return hashlib.sha1(identifier.encode("utf-8", errors="ignore")).hexdigest()

    def path_for(self, identifier: str) -> Path:
        """Absolute path of the cache file backing ``identifier``."""
        return self._dir / f"{self.key_for(identifier)}{self._suffix}"

    # ------------------------------------------------------------------
    # Read / write
    # ------------------------------------------------------------------
    def get(self, identifier: str) -> Optional[bytes]:
        """Return cached bytes, or ``None`` on a miss or an expired entry.

        A hit refreshes the entry's recency so it survives the next prune.
        """
        path = self.path_for(identifier)
        with self._lock:
            try:
                stat = path.stat()
            except OSError:
                return None

            if self._ttl is not None and (time.time() - stat.st_mtime) > self._ttl:
                logger.debug("Cache entry expired: %s", path.name)
                self._unlink(path)
                return None

            try:
                data = path.read_bytes()
            except OSError as exc:
                logger.warning("Could not read cache entry %s: %s", path.name, exc)
                return None

        if not data:
            # A zero-byte file is a previous failed write, not a real hit.
            self._unlink(path)
            return None

        self.touch(path)
        return data

    def has(self, identifier: str) -> bool:
        """True when a live (non-expired) entry exists, without reading it."""
        path = self.path_for(identifier)
        try:
            stat = path.stat()
        except OSError:
            return False
        if stat.st_size == 0:
            return False
        if self._ttl is not None and (time.time() - stat.st_mtime) > self._ttl:
            return False
        return True

    def put(self, identifier: str, data: bytes, *, auto_prune: bool = True) -> Optional[Path]:
        """Store ``data`` under ``identifier``. Returns the path, or ``None`` on failure.

        The write is atomic: content goes to a temp file in the same
        directory, is flushed and ``fsync``-ed, then renamed over the
        target. Readers therefore see either the old file or the complete
        new one, never a truncated image.
        """
        if not data:
            logger.debug("Refusing to cache empty payload for %s", identifier[:64])
            return None

        path = self.path_for(identifier)
        with self._lock:
            self._ensure_dir()
            tmp_fd, tmp_name = -1, ""
            try:
                tmp_fd, tmp_name = tempfile.mkstemp(
                    dir=str(self._dir), prefix=".tmp-", suffix=self._suffix
                )
                with os.fdopen(tmp_fd, "wb") as handle:
                    tmp_fd = -1  # ownership transferred to the file object
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, path)
                tmp_name = ""
                stamp = self._stamp()
                os.utime(path, (stamp, stamp))
            except OSError as exc:
                logger.warning("Cache write failed for %s: %s", path.name, exc)
                if tmp_fd >= 0:
                    os.close(tmp_fd)
                if tmp_name:
                    self._unlink(Path(tmp_name))
                return None

        if auto_prune:
            self._maybe_auto_prune()
        return path

    def touch(self, path: str | os.PathLike[str]) -> None:
        """Mark an entry as recently used by bumping its mtime.

        Uses :meth:`_stamp` rather than ``os.utime(path, None)`` so the
        touched entry sorts strictly ahead of everything already in the
        cache, even when both were written within the same clock tick.
        """
        stamp = self._stamp()
        try:
            os.utime(path, (stamp, stamp))
        except OSError:
            pass  # a concurrent prune may have removed it; harmless

    def touch_identifier(self, identifier: str) -> None:
        """:meth:`touch` addressed by cache key rather than by path."""
        self.touch(self.path_for(identifier))

    def delete(self, identifier: str) -> bool:
        """Remove a single entry. Returns True if a file was deleted."""
        with self._lock:
            return self._unlink(self.path_for(identifier))

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------
    def entries(self) -> list[CacheEntry]:
        """All managed entries, newest first."""
        with self._lock:
            found: list[CacheEntry] = []
            try:
                with os.scandir(self._dir) as it:
                    for item in it:
                        if not item.name.endswith(self._suffix):
                            continue
                        if item.name.startswith(".tmp-"):
                            continue
                        try:
                            if not item.is_file(follow_symlinks=False):
                                continue
                            stat = item.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        found.append(
                            CacheEntry(Path(item.path), stat.st_size, stat.st_mtime)
                        )
            except OSError as exc:
                logger.warning("Could not scan cache directory %s: %s", self._dir, exc)
                return []
        found.sort(key=lambda e: e.mtime, reverse=True)
        return found

    def total_bytes(self) -> int:
        """Current size of the cache in bytes."""
        return sum(entry.size for entry in self.entries())

    def stats(self) -> dict[str, object]:
        """Human-readable snapshot, handy for a settings dialog."""
        entries = self.entries()
        total = sum(e.size for e in entries)
        return {
            "directory": str(self._dir),
            "files": len(entries),
            "bytes": total,
            "megabytes": round(total / 1024 / 1024, 2),
            "max_megabytes": round(self._max_bytes / 1024 / 1024, 2),
            "usage_percent": round(100.0 * total / self._max_bytes, 1) if self._max_bytes else 0.0,
            "ttl_days": round(self._ttl / 86400, 1) if self._ttl else None,
            "oldest_age_days": round(max((e.age for e in entries), default=0.0) / 86400, 1),
        }

    # ------------------------------------------------------------------
    # Pruning
    # ------------------------------------------------------------------
    def prune(self, *, keep: Optional[Iterable[str]] = None) -> PruneResult:
        """Drop expired entries, then evict LRU entries until under the ceiling.

        Args:
            keep: Identifiers that must not be evicted — typically the
                covers for the currently visible tracks, so pruning never
                blanks artwork the user is looking at. Expired entries in
                this set are still kept.

        Returns:
            A :class:`PruneResult` describing what was removed.
        """
        protected: set[Path] = set()
        if keep:
            protected = {self.path_for(item) for item in keep}

        with self._lock:
            self._sweep_temp_files()
            entries = self.entries()
            now = time.time()
            removed_files = removed_bytes = expired = evicted = 0

            survivors: list[CacheEntry] = []
            for entry in entries:
                if self._ttl is not None and (now - entry.mtime) > self._ttl:
                    if entry.path in protected:
                        survivors.append(entry)
                        continue
                    if self._unlink(entry.path):
                        removed_files += 1
                        removed_bytes += entry.size
                        expired += 1
                    continue
                survivors.append(entry)

            total = sum(e.size for e in survivors)
            if total > self._max_bytes:
                target = int(self._max_bytes * self._target_ratio)
                # survivors is newest-first; evict from the tail (oldest).
                for entry in reversed(survivors):
                    if total <= target:
                        break
                    if entry.path in protected:
                        continue
                    if self._unlink(entry.path):
                        total -= entry.size
                        removed_files += 1
                        removed_bytes += entry.size
                        evicted += 1
                survivors = [e for e in survivors if e.path.exists()]

            result = PruneResult(
                removed_files=removed_files,
                removed_bytes=removed_bytes,
                expired_files=expired,
                evicted_files=evicted,
                remaining_files=len(survivors),
                remaining_bytes=sum(e.size for e in survivors),
            )
            self._last_auto_prune = time.time()

        if result.removed_files:
            logger.info("Cover cache prune: %s", result)
        else:
            logger.debug("Cover cache prune: nothing to remove (%s)", result)
        return result

    def clear(self) -> int:
        """Delete every managed entry. Returns the number of files removed."""
        with self._lock:
            count = 0
            for entry in self.entries():
                if self._unlink(entry.path):
                    count += 1
            self._sweep_temp_files()
        logger.info("Cover cache cleared: %d file(s) removed from %s", count, self._dir)
        return count

    def prune_async(self, *, keep: Optional[Iterable[str]] = None) -> threading.Thread:
        """Run :meth:`prune` on a daemon thread.

        Pruning walks the whole directory and issues many ``unlink`` calls;
        on a cold cache over a slow disk that is easily tens of
        milliseconds, which would drop frames if run on the GUI thread.
        """
        keep_list = list(keep) if keep else None
        thread = threading.Thread(
            target=self._prune_quietly,
            args=(keep_list,),
            name="cache-prune",
            daemon=True,
        )
        thread.start()
        return thread

    def _prune_quietly(self, keep: Optional[list[str]]) -> None:
        try:
            self.prune(keep=keep)
        except Exception:  # a background janitor must never kill the process
            logger.exception("Background cache prune failed")

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _maybe_auto_prune(self) -> None:
        """Prune after a write, but at most once per ``_AUTO_PRUNE_INTERVAL``."""
        with self._lock:
            due = (time.time() - self._last_auto_prune) >= _AUTO_PRUNE_INTERVAL
            if due:
                self._last_auto_prune = time.time()
        if due:
            self.prune_async()

    def _stamp(self) -> float:
        """Return a timestamp strictly greater than the previous one.

        Filesystem mtimes are coarse (100 ns on NTFS, but effectively one
        scheduler tick once Python's ``time.time()`` resolution and the
        write path are taken into account), so two cache operations in
        quick succession routinely produce byte-identical mtimes. Sorting
        then breaks ties arbitrarily and eviction can discard the very
        entry that was just used.

        Forcing a minimum gap of ``_STAMP_TICK`` makes ordering total for
        everything this process writes. The value is capped at
        ``_STAMP_MAX_DRIFT`` seconds ahead of the wall clock so a long
        burst of writes cannot push mtimes far into the future; drifting
        *forward* is the safe direction anyway, since TTL expiry measures
        ``now - mtime``.
        """
        with self._lock:
            now = time.time()
            self._clock = min(max(now, self._clock + _STAMP_TICK), now + _STAMP_MAX_DRIFT)
            return self._clock

    def _ensure_dir(self) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.error("Cannot create cache directory %s: %s", self._dir, exc)

    def _sweep_temp_files(self) -> None:
        """Remove ``.tmp-*`` leftovers from writes interrupted by a crash."""
        try:
            with os.scandir(self._dir) as it:
                for item in it:
                    if item.name.startswith(".tmp-"):
                        self._unlink(Path(item.path))
        except OSError:
            pass

    @staticmethod
    def _unlink(path: Path) -> bool:
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            # Common on Windows when another handle still has the file open.
            logger.debug("Could not delete %s: %s", path, exc)
            return False


# ---------------------------------------------------------------------------
# Singleton cache manager for cover art
# ---------------------------------------------------------------------------
_covers_cache: Optional[DiskCacheManager] = None


def covers_cache() -> DiskCacheManager:
    """Return the singleton cover cache manager."""
    global _covers_cache
    if _covers_cache is None:
        from utils.paths import covers_cache_dir

        _covers_cache = DiskCacheManager(covers_cache_dir())
    return _covers_cache


def reset_covers_cache() -> None:
    """Reset the singleton cache manager (mainly for tests)."""
    global _covers_cache
    _covers_cache = None


__all__ = [
    "CacheEntry",
    "DiskCacheManager",
    "PruneResult",
    "covers_cache",
    "reset_covers_cache",
]
