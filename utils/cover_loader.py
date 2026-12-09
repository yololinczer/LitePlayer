"""
utils/cover_loader.py

Асинхронный менеджер загрузки HD-обложек для музыкального плеера.

Решает три проблемы из ТЗ:
  - Обложки не загружаются / загружаются в низком качестве (60x60, 120x120)
    -> get_hd_url() апгрейдит YouTube/YTMusic превью до 512x512.
  - UI фризит при загрузке
    -> QNetworkAccessManager работает асинхронно, без блокировки главного потока.
  - Повторная загрузка одинаковых обложек
    -> результаты кэшируются в памяти (dict).
"""

import hashlib
import logging
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import QObject, QUrl, QByteArray, Qt, pyqtSignal
from PyQt6.QtGui import QPixmap, QPainter, QLinearGradient, QColor, QFont, QPen
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply

from utils.paths import covers_cache_dir

logger = logging.getLogger(__name__)


class _PixmapCache(dict):
    """Existing decoded-cover LRU, bounded by physical pixel bytes as well.

    Counting each entry is conservative for implicitly shared pixmaps. Qt
    object/allocator overhead and currently displayed copies are not included.
    Eviction never changes the pixmap delivered to a consumer.
    """

    def __init__(self, budget: int = 64 * 1024 * 1024):
        super().__init__()
        self.budget = max(0, int(budget))
        self.bytes = 0

    @staticmethod
    def _size(pixmap: QPixmap) -> int:
        return pixmap.width() * pixmap.height() * ((pixmap.depth() + 7) // 8)

    def __setitem__(self, key, pixmap):
        self.pop(key, None)
        size = self._size(pixmap)
        if size > self.budget:
            return
        super().__setitem__(key, pixmap)
        self.bytes += size
        while len(self) > 64 or self.bytes > self.budget:
            self.pop(next(iter(self)))

    def pop(self, key, *default):
        present = key in self
        pixmap = super().pop(key, *default)
        if present:
            self.bytes -= self._size(pixmap)
        return pixmap

    def clear(self):
        super().clear()
        self.bytes = 0


class CoverLoader(QObject):
    """
    Менеджер обложек. Используется как синглтон через CoverLoader.instance(),
    либо создаётся один раз в main_window.py и передаётся дочерним виджетам.
    """

    # Сигнал на случай, если кто-то хочет подписаться, а не передавать callback
    cover_ready = pyqtSignal(str, QPixmap)  # (url, pixmap)

    _instance: Optional["CoverLoader"] = None

    # Ссылки превью Google/YTMusic: ...=w60-h60-... / ...=w120-h120...
    _YT_SIZE_RE = re.compile(r"=w\d+-h\d+")
    # Ссылки превью видео YouTube: hqdefault.jpg, mqdefault.jpg, sddefault.jpg, default.jpg
    _YT_HQ_RE = re.compile(r"(?:hqdefault|mqdefault|sddefault|default)\.jpg")

    def __init__(self, parent: Optional[QObject] = None, target_size: int = 512):
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._cache: Dict[str, QPixmap] = _PixmapCache()
        self._pending: Dict[str, List[Callable[[QPixmap], None]]] = {}
        self._target_size = target_size
        self._placeholder = self._build_placeholder()
        self._disk_dir = covers_cache_dir()

    @classmethod
    def instance(cls) -> "CoverLoader":
        if cls._instance is None:
            cls._instance = CoverLoader()
        return cls._instance

    # ------------------------------------------------------------------
    # HD upgrade
    # ------------------------------------------------------------------
    def get_hd_url(self, url: str) -> str:
        """
        Преобразует ссылку превью в HD-версию:
          =w60-h60 / =w120-h120  ->  =w512-h512   (Google/YTMusic thumbnails)
          hqdefault.jpg           ->  maxresdefault.jpg  (YouTube video thumbnails)
        Если паттерн не найден — возвращает url без изменений.
        """
        if not url:
            return url

        hd = url

        if self._YT_SIZE_RE.search(hd):
            hd = self._YT_SIZE_RE.sub(f"=w{self._target_size}-h{self._target_size}", hd)

        if self._YT_HQ_RE.search(hd):
            hd = self._YT_HQ_RE.sub("maxresdefault.jpg", hd)

        return hd

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def load_cover(self, url: str, callback: Callable[[QPixmap], None]) -> None:
        """
        Асинхронно загружает обложку по url (пробуя HD-версию первой) и
        вызывает callback(pixmap), когда она готова.
        При пустом url или ошибке сети отдаёт стилизованный плейсхолдер.
        """
        if not url:
            callback(self._placeholder)
            return

        hd_url = self.get_hd_url(url)

        if hd_url in self._cache:
            pixmap = self._cache.pop(hd_url)
            self._cache[hd_url] = pixmap
            callback(pixmap)
            return

        disk_pixmap = self._load_from_disk(hd_url)
        if disk_pixmap is not None:
            self._cache[hd_url] = disk_pixmap
            while len(self._cache) > 64:
                self._cache.pop(next(iter(self._cache)))
            callback(disk_pixmap)
            return

        if hd_url in self._pending:
            self._pending[hd_url].append(callback)
            return

        self._pending[hd_url] = [callback]
        self._fetch(hd_url, fallback_url=url)

    def clear_cache(self) -> None:
        self._cache.clear()

    def cancel_pending(self) -> None:
        """Release waiters and abort owned replies on full application exit."""
        self._pending.clear()
        for reply in self._nam.findChildren(QNetworkReply):
            try:
                reply._liteplayer_cancelled = True
                reply.abort()
                reply.deleteLater()
            except (RuntimeError, ReferenceError) as exc:
                logger.debug("[CoverLoader] cancelled reply already released: %s", exc)

    @property
    def placeholder(self) -> QPixmap:
        return self._placeholder

    # ------------------------------------------------------------------
    # Internal networking
    # ------------------------------------------------------------------
    def _fetch(self, url: str, fallback_url: Optional[str] = None) -> None:
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(10000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        reply = self._nam.get(request)
        reply.finished.connect(lambda r=reply: self._on_finished(r, url, fallback_url))

    def _on_finished(self, reply: QNetworkReply, url: str, fallback_url: Optional[str]) -> None:
        ok_pixmap: Optional[QPixmap] = None

        try:
            if getattr(reply, "_liteplayer_cancelled", False):
                return
            if reply.error() == QNetworkReply.NetworkError.NoError:
                data: QByteArray = reply.readAll()
                candidate = QPixmap()
                if candidate.loadFromData(data) and not candidate.isNull():
                    ok_pixmap = candidate
                    self._save_to_disk(url, bytes(data))
        except (RuntimeError, ReferenceError) as exc:
            # A reply can be torn down during application shutdown.  Do not
            # let a deleted Qt wrapper escape through its finished slot.
            logger.debug("[CoverLoader] reply was deleted before processing: %s", exc)
        except Exception:
            # A malformed reply or image must still release the reply and
            # complete its waiters through the placeholder/fallback path.
            logger.exception("[CoverLoader] failed to process reply for %s", url)
        finally:
            try:
                reply.deleteLater()
            except (RuntimeError, ReferenceError) as exc:
                logger.debug("[CoverLoader] reply cleanup skipped after deletion: %s", exc)

        if ok_pixmap is not None:
            self._resolve(url, ok_pixmap)
            return

        # HD-версия недоступна (например, maxresdefault.jpg отдал 404) —
        # один раз пробуем откатиться на оригинальный урл, если он отличается.
        if fallback_url and fallback_url != url:
            # Merge waiters when different HD URLs share the same original
            # URL; replacing this entry silently dropped earlier callbacks.
            callbacks = self._pending.pop(url, [])
            if fallback_url in self._pending:
                self._pending[fallback_url].extend(callbacks)
            else:
                self._pending[fallback_url] = callbacks
                self._fetch(fallback_url, fallback_url=None)
            return

        self._resolve(url, self._placeholder)

    def _resolve(self, url: str, pixmap: QPixmap) -> None:
        self._cache.pop(url, None)
        self._cache[url] = pixmap
        while len(self._cache) > 64:
            self._cache.pop(next(iter(self._cache)))
        callbacks = self._pending.pop(url, [])
        for cb in callbacks:
            try:
                cb(pixmap)
            except (RuntimeError, ReferenceError) as exc:
                # Lists are rebuilt while network replies are in flight.  A
                # callback can therefore still hold a Python wrapper whose
                # QLabel/QWidget has already been destroyed by Qt.  Letting
                # that exception escape a Qt slot is fatal in recent PyQt6.
                logger.debug("[CoverLoader] ignored callback for deleted widget: %s", exc)
            except Exception:
                # One consumer must never prevent the other waiters for the
                # same URL from receiving their cover.
                logger.exception("[CoverLoader] cover callback failed for %s", url)
        self.cover_ready.emit(url, pixmap)

    def _disk_path(self, url: str) -> Path:
        digest = hashlib.sha1(url.encode("utf-8", errors="ignore")).hexdigest()
        return self._disk_dir / f"{digest}.img"

    def _load_from_disk(self, url: str) -> Optional[QPixmap]:
        path = self._disk_path(url)
        if not path.exists():
            return None
        pixmap = QPixmap()
        if pixmap.load(str(path)) and not pixmap.isNull():
            return pixmap
        return None

    def _save_to_disk(self, url: str, data: bytes) -> None:
        if not data:
            return
        try:
            self._disk_path(url).write_bytes(data)
        except OSError as exc:
            logger.debug("[CoverLoader] disk cache write failed: %s", exc)

    # ------------------------------------------------------------------
    # Placeholder
    # ------------------------------------------------------------------
    def _build_placeholder(self, size: int = 300) -> QPixmap:
        """Тёмный градиентный плейсхолдер с иконкой ноты."""
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        gradient = QLinearGradient(0, 0, size, size)
        gradient.setColorAt(0.0, QColor("#2a2a2e"))
        gradient.setColorAt(1.0, QColor("#141416"))
        painter.setBrush(gradient)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(0, 0, size, size, size * 0.06, size * 0.06)

        painter.setPen(QPen(QColor("#5a5a60")))
        font = QFont("Segoe UI", int(size * 0.35))
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "♪")

        painter.end()
        return pixmap
