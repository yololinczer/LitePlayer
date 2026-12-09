"""Small, explicit recovery boundary for the primary LitePlayer database.

This module does not select a replacement profile or modify a failed database.
Those actions require a choice in the bootstrap dialog.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from core.database import DatabaseManager
from utils import paths
from utils.config import _locked_config


class BootstrapStatus(str, Enum):
    SUCCESS = "success"
    CORRUPT = "corrupt"
    INCOMPATIBLE = "incompatible"
    PERMISSION = "permission"
    BUSY = "busy"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class BootstrapResult:
    status: BootstrapStatus
    db_path: Path
    database: DatabaseManager | None = None
    detail: str = ""
    schema_version: int | None = None


def primary_database_path() -> Path:
    """Resolve the intended profile, without the cache-oriented temp fallback."""
    override = paths._data_dir_override
    if override is not None:
        return override / "liteplayer.db"
    explicit = os.environ.get("LITEPLAYER_DATA_DIR")
    if explicit:
        return Path(explicit).expanduser().resolve() / "liteplayer.db"
    if paths.is_portable():
        return paths.package_root() / "data" / "liteplayer.db"
    return paths.database_path()


def classify_failure(exc: Exception) -> BootstrapStatus:
    if isinstance(exc, (PermissionError,)):
        return BootstrapStatus.PERMISSION
    if isinstance(exc, ValueError) and "новой версией" in str(exc):
        return BootstrapStatus.INCOMPATIBLE
    if isinstance(exc, sqlite3.DatabaseError):
        message = str(exc).lower()
        if "locked" in message or "busy" in message:
            return BootstrapStatus.BUSY
        if "readonly" in message or "unable to open" in message:
            return BootstrapStatus.PERMISSION
        return BootstrapStatus.CORRUPT
    if isinstance(exc, OSError):
        return BootstrapStatus.PERMISSION
    return BootstrapStatus.UNKNOWN


def open_primary(db_path: Path | None = None) -> BootstrapResult:
    path = Path(db_path) if db_path is not None else primary_database_path()
    version = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite can open an existing database read-only and fail only on a later
        # write. Probe the profile before constructing the main window.
        with tempfile.TemporaryFile(dir=path.parent) as probe:
            probe.write(b"LitePlayer bootstrap probe")
            probe.flush()
        if path.exists() and not os.access(path, os.W_OK):
            raise PermissionError(f"Database is read-only: {path}")
        if path.exists():
            # Classify incompatible/corrupt profiles before DatabaseManager's
            # migration logger prints an exception traceback during startup.
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.25)) as conn:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version > DatabaseManager.SCHEMA_VERSION:
                    raise ValueError("База создана более новой версией LitePlayer")
        database = DatabaseManager(path)
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.25)) as conn:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("SQLite quick_check failed")
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"history", "favorites", "playlists", "playlist_tracks"} <= tables:
                raise sqlite3.DatabaseError("Primary database schema is incomplete")
        return BootstrapResult(BootstrapStatus.SUCCESS, path, database, schema_version=DatabaseManager.SCHEMA_VERSION)
    except Exception as exc:
        return BootstrapResult(classify_failure(exc), path, detail=f"{type(exc).__name__}: {exc}",
                               schema_version=version)


def valid_migration_backups(db_path: Path) -> tuple[Path, ...]:
    """Only backups made by the existing schema migration are candidates."""
    candidates = db_path.parent.glob(db_path.name + ".backup-*")
    valid = []
    for candidate in candidates:
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            with closing(sqlite3.connect(f"{candidate.resolve().as_uri()}?mode=ro", uri=True, timeout=0.25)) as conn:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version > DatabaseManager.SCHEMA_VERSION or version < 0:
                    continue
                if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    continue
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"history", "favorites", "playlists", "playlist_tracks"} <= tables:
                    continue
            valid.append(candidate)
        except (OSError, sqlite3.Error):
            continue
    return tuple(sorted(valid, key=lambda path: path.stat().st_mtime, reverse=True))


def restore_verified_backup(db_path: Path, backup_path: Path) -> Path:
    """Stage and validate a user-selected backup, preserving the failed original."""
    db_path, backup_path = Path(db_path), Path(backup_path)
    if backup_path not in valid_migration_backups(db_path):
        raise ValueError("Резервная копия не прошла проверку")
    with _locked_config(db_path):
        fd, stage_name = tempfile.mkstemp(prefix=db_path.name + ".restore-", dir=db_path.parent)
        stage = Path(stage_name)
        try:
            with os.fdopen(fd, "wb") as target, backup_path.open("rb") as source:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            with closing(sqlite3.connect(f"{stage.resolve().as_uri()}?mode=ro", uri=True)) as conn:
                if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Копия повреждена при подготовке")
            failed = db_path.with_name(db_path.name + ".failed-" + uuid.uuid4().hex)
            if db_path.exists():
                shutil.copy2(db_path, failed)
                with failed.open("rb") as original:
                    os.fsync(original.fileno())
            moved_sidecars = []
            try:
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(db_path) + suffix)
                    if sidecar.exists():
                        diagnostic = Path(str(failed) + suffix)
                        os.replace(sidecar, diagnostic)
                        moved_sidecars.append((sidecar, diagnostic))
                os.replace(stage, db_path)
            except OSError:
                for sidecar, diagnostic in reversed(moved_sidecars):
                    os.replace(diagnostic, sidecar)
                raise
            return failed
        finally:
            stage.unlink(missing_ok=True)
