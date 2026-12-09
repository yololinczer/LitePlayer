"""Phase 16.2: isolated primary-profile, SQLite and queue recovery regressions."""

import json
import math
import sqlite3
import time
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from core.bootstrap_recovery import (
    BootstrapResult, BootstrapStatus, open_primary, restore_verified_backup, valid_migration_backups,
)
import core.bootstrap_recovery as recovery
from core.database import DatabaseManager
from core.local_library import LibraryStore
from core.recommendations import PlayStatsStore
from utils import paths
import test_critical_scenarios as critical
from test_appearance_foundation import production_window


def test_bootstrap_healthy_corrupt_future_and_incomplete_are_distinct(tmp_path):
    db_path = tmp_path / "liteplayer.db"
    assert open_primary(db_path).status is BootstrapStatus.SUCCESS
    db_path.write_bytes(b"not a sqlite database")
    assert open_primary(db_path).status is BootstrapStatus.CORRUPT
    db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version=99")
    assert open_primary(db_path).status is BootstrapStatus.INCOMPATIBLE
    db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version=1")
    assert open_primary(db_path).status is BootstrapStatus.CORRUPT


def test_verified_backup_restores_without_destroying_failed_original(tmp_path):
    db_path = tmp_path / "liteplayer.db"
    db = DatabaseManager(db_path)
    db.toggle_favorite({"video_id": "recovered", "title": "Saved"})
    backup = db_path.with_name(db_path.name + ".backup-test")
    with sqlite3.connect(db_path) as source, sqlite3.connect(backup) as target:
        source.backup(target)
    db_path.write_bytes(b"broken-original")
    assert valid_migration_backups(db_path) == (backup,)
    failed = restore_verified_backup(db_path, backup)
    assert failed.read_bytes() == b"broken-original"
    assert open_primary(db_path).status is BootstrapStatus.SUCCESS
    assert DatabaseManager(db_path).is_favorite("youtube:recovered")


def test_invalid_backup_never_replaces_original(tmp_path):
    db_path = tmp_path / "liteplayer.db"
    original = b"broken-original"
    db_path.write_bytes(original)
    backup = db_path.with_name(db_path.name + ".backup-bad")
    backup.write_bytes(b"also broken")
    assert valid_migration_backups(db_path) == ()
    with pytest.raises(ValueError):
        restore_verified_backup(db_path, backup)
    assert db_path.read_bytes() == original


def test_failed_atomic_replace_keeps_original_and_sidecar(tmp_path):
    db_path = tmp_path / "liteplayer.db"
    DatabaseManager(db_path)
    backup = db_path.with_name(db_path.name + ".backup-test")
    with sqlite3.connect(db_path) as source, sqlite3.connect(backup) as target:
        source.backup(target)
    db_path.write_bytes(b"broken-original")
    sidecar = Path(str(db_path) + "-wal")
    sidecar.write_bytes(b"diagnostic-wal")
    original_replace = recovery.os.replace
    def fail_publish(source, target):
        if Path(target) == db_path:
            raise OSError("disk full")
        return original_replace(source, target)
    with patch.object(recovery.os, "replace", side_effect=fail_publish):
        with pytest.raises(OSError, match="disk full"):
            restore_verified_backup(db_path, backup)
    assert db_path.read_bytes() == b"broken-original"
    assert sidecar.read_bytes() == b"diagnostic-wal"


def test_repeated_failed_bootstrap_closes_sqlite_connections(tmp_path):
    db_path = tmp_path / "liteplayer.db"
    db_path.write_bytes(b"broken-original")
    fd_dir = Path("/proc/self/fd")
    before = len(list(fd_dir.iterdir())) if fd_dir.exists() else None
    for _ in range(50):
        assert open_primary(db_path).status is BootstrapStatus.CORRUPT
    if before is not None:
        assert len(list(fd_dir.iterdir())) <= before + 2
    assert db_path.read_bytes() == b"broken-original"


def test_temporary_profile_keeps_failed_profile_untouched(tmp_path):
    broken = tmp_path / "primary" / "liteplayer.db"
    broken.parent.mkdir()
    broken.write_bytes(b"broken-original")
    temporary = tmp_path / "temporary"
    paths.set_data_dir(temporary)
    try:
        result = open_primary()
        assert result.status is BootstrapStatus.SUCCESS
        assert result.db_path == temporary / "liteplayer.db"
        assert broken.read_bytes() == b"broken-original"
    finally:
        paths.set_data_dir(None)


def test_profile_permission_failure_does_not_use_cache_fallback(tmp_path):
    readonly = tmp_path / "readonly"
    readonly.mkdir()
    readonly.chmod(0o500)
    try:
        if not readonly.parent.is_dir():
            pytest.skip("profile path unavailable")
        result = open_primary(readonly / "liteplayer.db")
        # Root can bypass POSIX permission bits; normal desktop users cannot.
        if result.status is BootstrapStatus.SUCCESS:
            pytest.skip("test process can write into mode-0500 directory")
        assert result.status is BootstrapStatus.PERMISSION
        assert not (readonly / "liteplayer.db").exists()
    finally:
        readonly.chmod(0o700)


def test_recovery_dialog_offers_restore_only_for_corrupt_profile(qapp, tmp_path):
    from PyQt6.QtWidgets import QPushButton
    from ui.bootstrap_recovery import BootstrapRecoveryDialog

    db_path = tmp_path / "liteplayer.db"
    backup = tmp_path / "liteplayer.db.backup-good"
    corrupt = BootstrapRecoveryDialog(BootstrapResult(BootstrapStatus.CORRUPT, db_path), (backup,))
    labels = [button.text() for button in corrupt.findChildren(QPushButton)]
    assert any("Восстановить" in label for label in labels)
    assert any("временный профиль" in label for label in labels)
    corrupt.close()
    future = BootstrapRecoveryDialog(BootstrapResult(BootstrapStatus.INCOMPATIBLE, db_path), (backup,))
    assert not any("Восстановить" in button.text() for button in future.findChildren(QPushButton))
    future.close()


def test_ui_bound_db_lock_is_bounded_and_reads_do_not_take_write_lock(tmp_path):
    db = DatabaseManager(tmp_path / "liteplayer.db")
    playlist = db.create_playlist("Saved")
    held = sqlite3.connect(db.db_path, timeout=0, isolation_level=None)
    held.execute("BEGIN IMMEDIATE")
    try:
        for operation in (
            lambda: db.toggle_favorite({"video_id": "blocked"}),
            lambda: db.add_track_to_playlist(playlist, {"video_id": "blocked"}),
            lambda: db.add_search_query("blocked"),
        ):
            started = time.monotonic()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                operation()
            assert time.monotonic() - started < 1.0
        started = time.monotonic()
        assert db.get_favorites() == []
        assert db.get_search_suggestions("") == []
        assert time.monotonic() - started < 0.5
    finally:
        held.rollback()
        held.close()
    assert db.toggle_favorite({"video_id": "retry"}) is True


def test_main_window_auxiliary_stores_use_bounded_lock_budget(tmp_path):
    path = tmp_path / "liteplayer.db"
    DatabaseManager(path)
    library = LibraryStore(path, lock_timeout=0.25)
    stats = PlayStatsStore(path, lock_timeout=0.25)
    folder = tmp_path / "music"
    folder.mkdir()
    held = sqlite3.connect(path, timeout=0, isolation_level=None)
    held.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            library.add_folder(folder)
        assert time.monotonic() - started < 1.0
        started = time.monotonic()
        stats.record_play({"video_id": "blocked", "title": "Blocked"})
        assert time.monotonic() - started < 1.0
    finally:
        held.rollback()
        held.close()


def test_search_still_runs_when_search_history_write_is_locked(production_window, monkeypatch):
    window, _, _ = production_window
    submitted = []
    monkeypatch.setattr(window._streamer, "search", submitted.append)
    held = sqlite3.connect(window._db.db_path, timeout=0, isolation_level=None)
    held.execute("BEGIN IMMEDIATE")
    try:
        window._dashboard_search.setText("Recovery search")
        started = time.monotonic()
        window._on_search_triggered()
        assert time.monotonic() - started < 1.0
        assert submitted == ["Recovery search"]
    finally:
        held.rollback()
        held.close()
    window._on_search_triggered()
    assert "Recovery search" in window._db.get_search_suggestions("Recovery")


def test_failed_favorites_read_preserves_current_list(production_window, monkeypatch):
    window, _, _ = production_window
    window._db.toggle_favorite({"video_id": "saved", "title": "Saved"})
    window._load_favorites()
    before = window._favorites_widget.count()
    assert before == 1
    def blocked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(window._db, "get_favorites", blocked)
    window._load_favorites()
    assert window._favorites_widget.count() == before


def test_playlist_write_failure_emits_feedback_and_retry_succeeds(qapp, tmp_path):
    from integrations.playlist_manager import PlaylistManager
    db = DatabaseManager(tmp_path / "liteplayer.db")
    playlist_id = db.create_playlist("Saved")
    manager = PlaylistManager(db)
    notices = []
    manager.storage_failed.connect(notices.append)
    held = sqlite3.connect(db.db_path, timeout=0, isolation_level=None)
    held.execute("BEGIN IMMEDIATE")
    try:
        assert manager.add_track_to_playlist(playlist_id, {"video_id": "blocked"}) is False
        assert notices and "хранилище" in notices[-1]
    finally:
        held.rollback()
        held.close()
    assert manager.add_track_to_playlist(playlist_id, {"video_id": "blocked"}) is True
    assert len(db.get_playlist_tracks(playlist_id)) == 1


class Settings:
    def __init__(self, raw):
        self.values = {"queue_state": raw}

    def value(self, key, default=""):
        return self.values.get(key, default)

    def setValue(self, key, value):
        self.values[key] = value


def restore_case(snapshot):
    case = critical.QueueTests()
    case.setUp()
    window = case.window
    window._settings = Settings(json.dumps(snapshot))
    window._on_show_track_title_from_metadata = lambda track: None
    critical.ui.json = json
    critical.ui.math = math
    window._restore_queue_state()
    return window


def row(name):
    return {"title": name, "artist": "Artist", "cover_url": "", "stream_url": "",
            "video_id": name, "duration_s": 180.0}


def test_partial_queue_restore_remaps_current_order_and_priority():
    snapshot = {"version": 1, "items": [row("A"), dict(row("B"), duration_s="bad"), row("C")],
                "index": 2, "session": {"order": [2, 1, 0], "cursor": 0,
                                         "priority": [1, 0], "detached_next": 2,
                                         "detached_previous": 1, "detached": False}}
    window = restore_case(snapshot)
    assert [track.title for track in window._playlist.items] == ["A", "C"]
    assert window._playlist.current_index == 1
    session = window._playlist.session_snapshot()
    assert session["order"] == [1, 0]
    assert session["priority"] == [0]
    assert session["detached_next"] == 1
    assert session["detached_previous"] is None
    from core.durable_sources import safe_recovery_snapshot
    assert window._settings.value("queue_recovery_snapshot") == safe_recovery_snapshot(json.dumps(snapshot))


def test_invalid_current_uses_nearest_survivor_and_bad_traversal_keeps_rows():
    snapshot = {"version": 1, "items": [row("A"), {"broken": True}, row("C")],
                "index": 1, "session": {"order": [99], "cursor": 0}}
    window = restore_case(snapshot)
    assert [track.title for track in window._playlist.items] == ["A", "C"]
    assert window._playlist.current_index == 1
    assert window._playlist.session_snapshot()["order"] == []


def test_valid_snapshot_and_all_invalid_behave_conservatively():
    valid = {"version": 1, "items": [row("A"), row("B")], "index": 1}
    window = restore_case(valid)
    assert [track.title for track in window._playlist.items] == ["A", "B"]
    assert window._playlist.current_index == 1
    assert "queue_recovery_snapshot" not in window._settings.values
    all_bad = {"version": 1, "items": [{"bad": True}], "index": 0}
    window._settings = Settings(json.dumps(all_bad))
    window._restore_queue_state()
    assert [track.title for track in window._playlist.items] == ["A", "B"]
    assert "queue_recovery_snapshot" in window._settings.values
    for _ in range(50):
        window._restore_queue_state()
    assert set(window._settings.values) == {"queue_state", "queue_recovery_snapshot"}


def test_queue_recovery_maps_duplicate_occurrences_by_index():
    duplicate = row("A")
    snapshot = {"version": 1, "items": [duplicate, {"bad": True}, duplicate, row("C")],
                "index": 2, "session": {"order": [3, 2, 1, 0], "cursor": 1,
                                         "priority": [2, 0], "detached_next": None,
                                         "detached_previous": None, "detached": False}}
    window = restore_case(snapshot)
    assert [track.title for track in window._playlist.items] == ["A", "A", "C"]
    assert window._playlist.current_index == 1
    assert window._playlist.session_snapshot()["order"] == [2, 1, 0]
