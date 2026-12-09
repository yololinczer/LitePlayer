"""Robust path resolution for LitePlayer.

Replaces the previous behaviour of writing caches and config *inside the
package directory*. That breaks in three common situations:

* the app is installed into a read-only location (``site-packages``,
  ``/usr/lib``, ``Program Files``);
* the app is frozen with PyInstaller (``sys._MEIPASS`` is a temp dir that
  is wiped on exit, so the cover cache would vanish every run);
* the user launches from a different working directory.

Resolution order for writable data:

1. ``$LITEPLAYER_DATA_DIR`` if set (explicit override, useful for tests).
2. Portable mode: ``<package_root>/portable.flag`` exists -> keep data
   next to the app, as portable installs expect.
3. ``QStandardPaths.AppLocalDataLocation`` when Qt is importable.
4. A pure-stdlib per-OS fallback, so this module stays importable (and
  unit-testable) without Qt.

Read-only assets always resolve relative to the package root, with
PyInstaller's ``sys._MEIPASS`` honoured.

This module deliberately imports Qt *lazily and optionally*: importing it
must never fail on a machine without PyQt6.
"""

from __future__ import annotations

import logging
import hashlib
import tempfile
import os
import shutil
import sys
from pathlib import Path
from typing import Final, Optional

logger = logging.getLogger(__name__)

APP_NAME: Final[str] = "LitePlayer"
ORG_NAME: Final[str] = "LitePlayer"

#: Set by :func:`set_data_dir`; overrides every other resolution rule.
_data_dir_override: Optional[Path] = None

#: Guards the one-shot legacy migration so it runs at most once per process.
_migration_done: bool = False

# A temporary fallback is suitable for cache only, never for deleting legacy data.
_data_root_is_temporary: bool = False


# ---------------------------------------------------------------------------
# Read-only locations (package / bundled assets)
# ---------------------------------------------------------------------------
def package_root() -> Path:
    """Directory containing the application modules (``audio/``, ``ui/``...).

    Under PyInstaller this is the unpacked bundle directory, which is where
    ``--add-data`` assets land.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass).resolve()
    # utils/paths.py -> utils/ -> <package_root>
    return Path(__file__).resolve().parent.parent


def assets_dir() -> Path:
    """Read-only ``assets/`` directory shipped with the application."""
    return package_root() / "assets"


def project_root() -> Path:
    """Deprecated alias for :func:`package_root`.

    The old name suggested a source checkout, which stops being true once
    the app is installed or frozen. Kept so any out-of-tree caller does
    not break.
    """
    return package_root()


def asset_path(*parts: str) -> Path:
    """Absolute path to a bundled asset, e.g. ``asset_path("style.qss")``.

    The path is returned whether or not the file exists; callers that need
    a guarantee should use :func:`read_asset_text`.
    """
    return assets_dir().joinpath(*parts)


def read_asset_text(*parts: str, encoding: str = "utf-8") -> Optional[str]:
    """Read a bundled text asset, returning ``None`` if it is missing.

    Used for optional resources such as ``assets/style.qss`` so a missing
    or unreadable stylesheet degrades to the built-in theme instead of
    raising at startup.
    """
    path = asset_path(*parts)
    try:
        return path.read_text(encoding=encoding)
    except FileNotFoundError:
        logger.debug("Asset not found: %s", path)
    except OSError as exc:
        logger.warning("Could not read asset %s: %s", path, exc)
    return None


# ---------------------------------------------------------------------------
# Writable locations
# ---------------------------------------------------------------------------
def set_data_dir(path: str | os.PathLike[str] | None) -> None:
    """Force the writable data root (mainly for tests and portable builds)."""
    global _data_dir_override, _migration_done, _data_root_is_temporary
    _data_root_is_temporary = False
    _data_dir_override = Path(path).expanduser().resolve() if path is not None else None
    _migration_done = False


def _qt_app_data_dir() -> Optional[Path]:
    """Ask Qt for the platform-correct per-user app data directory."""
    try:
        from PyQt6.QtCore import QCoreApplication, QStandardPaths
    except Exception:  # PyQt6 absent — fall through to the stdlib branch
        return None

    try:
        # QStandardPaths keys off the application/organisation name, so set
        # them if the host app has not done so yet. Without this Qt returns
        # a directory named after the executable ("python").
        if not QCoreApplication.applicationName():
            QCoreApplication.setApplicationName(APP_NAME)
        if not QCoreApplication.organizationName():
            QCoreApplication.setOrganizationName(ORG_NAME)
        location = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation
        )
        return Path(location).resolve() if location else None
    except Exception as exc:
        logger.debug("QStandardPaths lookup failed: %s", exc)
        return None


def _fallback_app_data_dir() -> Path:
    """Per-OS app data directory computed without Qt."""
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return (root / APP_NAME).resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / APP_NAME).resolve()
    xdg = os.environ.get("XDG_DATA_HOME")
    root = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return (root / APP_NAME).resolve()


def is_portable() -> bool:
    """True when a ``portable.flag`` marker sits next to the application."""
    try:
        return (package_root() / "portable.flag").exists()
    except OSError:
        return False


def data_root() -> Path:
    """Writable root for cache, config and logs. Created if absent."""
    if _data_dir_override is not None:
        return _ensure(_data_dir_override, data_directory=True)

    env = os.environ.get("LITEPLAYER_DATA_DIR")
    if env:
        return _ensure(Path(env).expanduser(), data_directory=True)

    if is_portable():
        return _ensure(package_root() / "data", data_directory=True)

    qt_dir = _qt_app_data_dir()
    return _ensure(qt_dir if qt_dir is not None else _fallback_app_data_dir(), data_directory=True)


def _ensure(path: Path, *, data_directory: bool = False) -> Path:
    """Create a path; flag a nonpersistent data root so migration keeps originals."""
    global _data_root_is_temporary
    try:
        path.mkdir(parents=True, exist_ok=True)
        if data_directory:
            _data_root_is_temporary = False
        return path
    except OSError as exc:
        if data_directory:
            _data_root_is_temporary = True
        import tempfile

        fallback = Path(tempfile.gettempdir()) / APP_NAME
        logger.error(
            "Cannot create %s (%s); falling back to %s. Data will not persist.",
            path,
            exc,
            fallback,
        )
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def isolated_data_profile() -> bool:
    """Explicit profiles must isolate all storage, including legacy defaults."""
    return _data_dir_override is not None or bool(os.environ.get("LITEPLAYER_DATA_DIR")) or is_portable()


def database_path() -> Path:
    """Keep existing default profiles; explicit/portable profiles use data_root."""
    if isolated_data_profile():
        return data_root() / "liteplayer.db"
    return Path.home() / ".liteplayer" / "liteplayer.db"


def cache_root() -> Path:
    """Root of the on-disk cache."""
    migrate_legacy_data()
    return _ensure(data_root() / "cache")


def covers_cache_dir() -> Path:
    """Directory holding cached cover-art blobs (``*.img``)."""
    return _ensure(cache_root() / "covers")


def tracks_cache_dir() -> Path:
    """Directory holding cached audio files."""
    return _ensure(cache_root() / "tracks")


def logs_dir() -> Path:
    """Directory for rotating log files."""
    return _ensure(data_root() / "logs")


def config_path() -> Path:
    """Absolute path to ``config.json``."""
    migrate_legacy_data()
    return data_root() / "config.json"


def equalizer_settings_path() -> Path:
    """Absolute path to the persisted equalizer state."""
    return data_root() / "equalizer.json"


# ---------------------------------------------------------------------------
# One-shot migration from the old in-package layout
# ---------------------------------------------------------------------------
def migrate_legacy_data() -> None:
    """Resume a verified copy/delete migration; never trust a bundled marker."""
    global _migration_done
    if _migration_done or _data_dir_override is not None or os.environ.get("LITEPLAYER_DATA_DIR"):
        # Explicit isolated roots must never consume the real checkout's data.
        return
    try:
        legacy_root = package_root()
        target = data_root()
        if _data_root_is_temporary:
            logger.warning("Legacy migration skipped: persistent data directory unavailable; originals preserved")
            return
        # The marker belongs to this data profile, never the distribution.
        marker = target / ".migrated"
        if marker.is_file():
            _migration_done = True
            return
        complete = True
        legacy_cache = legacy_root / "cache"
        if legacy_cache.is_dir() and legacy_cache.resolve() != (target / "cache").resolve():
            complete = _merge_tree(legacy_cache, target / "cache") and complete
        legacy_config = legacy_root / "config.json"
        if legacy_config.is_file() and legacy_config.resolve() != (target / "config.json").resolve():
            complete = _migrate_file(legacy_config, target / "config.json") and complete
        if complete:
            marker.write_text("LitePlayer legacy data migration complete.\n", encoding="utf-8")
            _migration_done = True
        else:
            logger.warning("Legacy migration incomplete; original files preserved. Will retry on next invocation.")
    except OSError as exc:
        logger.warning("Legacy migration incomplete (check free space and permissions): %s", exc)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _migrate_file(source: Path, destination: Path) -> bool:
    """Delete the original only after verifying a complete, published copy.

    Different destination contents are preserved beside a content-addressed
    legacy version. Interrupted staging files are never treated as copies.
    """
    staging = None
    try:
        if source.is_symlink():
            logger.warning("Migration preserves unsupported symbolic link: %s", source)
            return False
        fingerprint = _digest(source)
        out = destination
        if out.exists():
            if not out.is_file() or _digest(out) != fingerprint:
                out = destination.with_name(destination.name + ".legacy-" + fingerprint)
                logger.info("Preserving conflicting legacy version %s as %s", source, out)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists():
            if not out.is_file() or _digest(out) != fingerprint:
                raise OSError("Conflicting legacy destination: " + str(out))
        else:
            fd, name = tempfile.mkstemp(prefix=".migration-", dir=out.parent)
            os.close(fd)
            staging = Path(name)
            shutil.copy2(source, staging)
            with staging.open("rb") as stream:
                os.fsync(stream.fileno())
            if _digest(staging) != fingerprint or _digest(source) != fingerprint:
                raise OSError("Migration content verification failed")
            # Link publishes without overwriting a concurrent destination.
            try:
                os.link(staging, out)
            except FileExistsError:
                if not out.is_file() or _digest(out) != fingerprint:
                    raise OSError("Destination changed during migration")
            if _digest(out) != fingerprint:
                raise OSError("Published copy verification failed")
        if _digest(source) != fingerprint:
            raise OSError("Source changed during migration")
        # Persist the destination directory entry before removing the last
        # original copy (POSIX); on Windows link/copy success is verified above.
        if os.name == "posix":
            fd = os.open(out.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        source.unlink()
        return True
    except OSError as exc:
        logger.warning("Cannot migrate %s; preserving original (check space/permissions): %s", source, exc)
        return False
    finally:
        if staging is not None:
            try:
                staging.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Cannot remove migration staging file %s: %s", staging, exc)


def _merge_tree(source: Path, destination: Path) -> bool:
    """Return full success; remove only verified files and empty directories."""
    complete = True
    try:
        if source.is_symlink():
            logger.warning("Migration preserves symbolic-link directory: %s", source)
            return False
        # Snapshot before deleting entries. Never recurse into symlinks.
        entries = list(source.rglob("*"))
        for item in entries:
            if item.is_symlink():
                logger.warning("Migration preserves symbolic link: %s", item)
                complete = False
            elif item.is_file():
                complete = _migrate_file(item, destination / item.relative_to(source)) and complete
        directories = [p for p in entries if p.is_dir() and not p.is_symlink()]
        for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True) + [source]:
            try:
                if not any(directory.iterdir()):
                    directory.rmdir()
            except OSError as exc:
                logger.warning("Cannot remove empty migration directory %s: %s", directory, exc)
                complete = False
        return complete and not source.exists()
    except OSError as exc:
        logger.warning("Migration directory preserved: %s (%s)", source, exc)
        return False


__all__ = [
    "APP_NAME",
    "ORG_NAME",
    "asset_path",
    "assets_dir",
    "cache_root",
    "config_path",
    "covers_cache_dir",
    "data_root",
    "equalizer_settings_path",
    "is_portable",
    "logs_dir",
    "migrate_legacy_data",
    "package_root",
    "project_root",
    "read_asset_text",
    "set_data_dir",
    "tracks_cache_dir",
]
