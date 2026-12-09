#!/usr/bin/env python3
"""LitePlayer — Dark Premium UI Music Player."""

from __future__ import annotations

import sys
import logging
import os

from PyQt6.QtWidgets import QApplication

from utils.logging_setup import setup_logging


def main() -> int:
    """Main entry point for the application."""
    # Настройка логирования до создания Qt-объектов
    setup_logging()
    logging.getLogger(__name__).info("LitePlayer startup")
    
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # PERF0 is opt-in; ordinary startup imports no benchmark modules.
    perf_probe = None
    if os.environ.get("LITEPLAYER_PERF_CONFIG"):
        from perf.qt_probe import Probe
        perf_probe = Probe(app)
    
    from core.bootstrap_recovery import BootstrapStatus, open_primary, restore_verified_backup, valid_migration_backups
    from utils.paths import set_data_dir
    from ui.bootstrap_recovery import BootstrapRecoveryDialog
    import tempfile

    temporary_profile = None
    result = open_primary()
    while result.status != BootstrapStatus.SUCCESS:
        backups = valid_migration_backups(result.db_path) if result.status == BootstrapStatus.CORRUPT else ()
        logging.getLogger(__name__).error(
            "Profile bootstrap failed: category=%s path=%s schema=%s backups=%s reason=%s",
            result.status.value, result.db_path, result.schema_version, len(backups), result.detail)
        dialog = BootstrapRecoveryDialog(result, backups)
        if not dialog.exec():
            logging.getLogger(__name__).info("Recovery action: exit")
            return 1
        if dialog.choice == "restore":
            logging.getLogger(__name__).info("Recovery action: restore verified backup")
            try:
                restore_verified_backup(result.db_path, backups[0])
            except (OSError, ValueError) as exc:
                logging.getLogger(__name__).error("Backup restore failed: %s", exc)
            result = open_primary(result.db_path)
        elif dialog.choice == "temporary":
            logging.getLogger(__name__).info("Recovery action: temporary profile")
            temporary_profile = tempfile.TemporaryDirectory(prefix="liteplayer-recovery-")
            set_data_dir(temporary_profile.name)
            result = open_primary()
        else:
            return 1
    try:
        import ui.main_window
        window = ui.main_window.MainWindow(db_manager=result.database)
        if temporary_profile is not None:
            window.set_temporary_profile()
        window.start_desktop_media()
        if perf_probe is not None:
            perf_probe.attach(window)
        window.show()
        return app.exec()
    finally:
        if temporary_profile is not None:
            set_data_dir(None)
            temporary_profile.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
