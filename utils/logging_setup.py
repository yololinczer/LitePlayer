"""Centralised logging configuration for LitePlayer.

Replaces scattered ``print()`` calls with a single configured root logger
that writes to both the console and a rotating file under
:func:`utils.paths.logs_dir`.

Call :func:`setup_logging` exactly once, as early as possible in
``main()`` — before any Qt object is constructed, so that Qt's own
warnings are captured too.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path
from typing import Final, Optional

from utils.paths import logs_dir

_CONSOLE_FORMAT: Final[str] = "%(levelname)-8s %(name)-28s %(message)s"
_FILE_FORMAT: Final[str] = (
    "%(asctime)s %(levelname)-8s %(name)-28s [%(threadName)s] %(message)s"
)

_configured: bool = False


def setup_logging(
    level: int | str = logging.INFO,
    *,
    log_to_file: bool = True,
    file_name: str = "liteplayer.log",
    max_bytes: int = 2 * 1024 * 1024,
    backup_count: int = 3,
    capture_qt: bool = True,
) -> logging.Logger:
    """Configure the root logger. Safe to call more than once.

    Args:
        level: Threshold for the console handler. ``$LITEPLAYER_LOG_LEVEL``
            overrides it, so users can get debug output without a rebuild.
        log_to_file: Write a rotating log file under the user data dir.
        file_name: Log file name.
        max_bytes: Rotate once the file exceeds this size.
        backup_count: Number of rotated files to keep.
        capture_qt: Route Qt's own ``qDebug``/``qWarning`` messages into
            the logging system instead of stderr.

    Returns:
        The configured root logger.
    """
    global _configured

    env_level = os.environ.get("LITEPLAYER_LOG_LEVEL")
    if env_level:
        level = env_level.upper()
    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)

    root = logging.getLogger()
    if _configured:
        root.setLevel(min(root.level, level))
        return root

    # The file handler always records DEBUG; the console honours `level`.
    root.setLevel(logging.DEBUG)

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(level)
    console.setFormatter(logging.Formatter(_CONSOLE_FORMAT))
    root.addHandler(console)

    if log_to_file:
        handler = _build_file_handler(file_name, max_bytes, backup_count)
        if handler is not None:
            root.addHandler(handler)

    # These libraries are extremely chatty at DEBUG and drown out our own
    # messages; raise their floor rather than lowering ours.
    for noisy in ("urllib3", "requests", "yt_dlp", "PIL", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if capture_qt:
        install_qt_message_handler()

    _configured = True
    logging.getLogger(__name__).debug("Logging configured (console level=%s)", logging.getLevelName(level))
    return root


def _build_file_handler(
    file_name: str, max_bytes: int, backup_count: int
) -> Optional[logging.Handler]:
    """Create the rotating file handler, or ``None`` if the path is unusable."""
    try:
        path: Path = logs_dir() / file_name
        handler = logging.handlers.RotatingFileHandler(
            path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
            delay=True,  # do not create the file until something is logged
        )
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(logging.Formatter(_FILE_FORMAT))
        return handler
    except OSError as exc:
        # A read-only or full disk must not prevent the player from starting.
        logging.getLogger(__name__).warning("File logging disabled: %s", exc)
        return None


def install_qt_message_handler() -> None:
    """Forward Qt's internal messages into the ``qt`` logger."""
    try:
        from PyQt6.QtCore import QtMsgType, qInstallMessageHandler
    except Exception:
        return

    qt_logger = logging.getLogger("qt")
    level_map = {
        QtMsgType.QtDebugMsg: logging.DEBUG,
        QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING,
        QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }

    def handler(mode, context, message: str) -> None:  # noqa: ANN001 - Qt callback
        qt_logger.log(level_map.get(mode, logging.INFO), "%s", message)

    try:
        qInstallMessageHandler(handler)
    except Exception as exc:
        qt_logger.debug("Could not install Qt message handler: %s", exc)


def get_logger(name: str) -> logging.Logger:
    """Convenience wrapper so modules do not import ``logging`` directly."""
    return logging.getLogger(name)


__all__ = ["get_logger", "install_qt_message_handler", "setup_logging"]
