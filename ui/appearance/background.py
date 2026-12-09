"""Background presentation and import orchestration; no playback dependencies.

A bounded worker lane per purpose (one running plus latest pending). The global
Qt pool owns finite runnables even when a window is deleted. Receiver-bound slots
and generations prevent publication into dead windows or obsolete geometry.
"""
from collections import OrderedDict
from dataclasses import replace
from math import ceil
from pathlib import Path
from threading import Event
from time import perf_counter

from PyQt6.QtCore import QObject, QEvent, QThreadPool, QTimer, Qt, QRectF, QSize, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QImage, QPainter, QPixmap, QColor
from PyQt6.QtWidgets import QWidget, QScrollArea
from PyQt6.sip import isdeleted

from .state import BackgroundMode, BackgroundScaling, ThemeMode
from .texture import CanvasMaterial, get_texture
from .background_storage import BackgroundStorage, decode_image
from .background_worker import BackgroundJob
from .settings import save_appearance, BACKGROUND_PATH_KEY, ASSET_PATH_KEYS

CACHE_BUDGET = 32 * 1024 * 1024


def effective_opacity(intensity, protection):
    if type(intensity) is not int or not 0 <= intensity <= 100:
        raise ValueError('Intensity must be an integer in [0, 100]')
    x = intensity / 100
    return (.12*x + .06*x*x) if protection else (.16*x + .06*x*x)


def image_geometry(source, viewport, scaling):
    """Physical-pixel destination/source rectangles; no stretching."""
    sw, sh, vw, vh = source.width(), source.height(), viewport.width(), viewport.height()
    if min(sw, sh, vw, vh) <= 0:
        raise ValueError('Invalid background geometry')
    if scaling is BackgroundScaling.FIT:
        ratio = min(vw/sw, vh/sh)
        w, h = sw*ratio, sh*ratio
        return QRectF((vw-w)/2, (vh-h)/2, w, h), QRectF(0, 0, sw, sh)
    ratio = max(vw/sw, vh/sh)
    w, h = vw/ratio, vh/ratio
    return QRectF(0, 0, vw, vh), QRectF((sw-w)/2, (sh-h)/2, w, h)


def compose(image, size, dpr, state, tile):
    """Worker-safe QImage composition. Texture is prepared by existing Qt helper."""
    started = perf_counter()
    width, height = ceil(size.width()*dpr), ceil(size.height()*dpr)
    if width*height*4 > CACHE_BUDGET:
        raise ValueError('Размер фона превышает 32 МиБ; уменьшите окно или масштаб')
    result = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    if result.isNull():
        raise MemoryError('Недостаточно памяти для фона')
    base = '#181614' if state.mode is ThemeMode.DARK else '#F3EEE6'
    result.fill(QColor(base))
    painter = QPainter(result)
    try:
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        target, source = image_geometry(image.size(), QSize(width, height), state.background_scaling)
        painter.drawImage(target, image, source)
        # This veil applies even when protection is off (at least 75% before the material layer). It also
        # composites transparent source pixels against the selected canvas.
        veil = QColor(base)
        veil.setAlphaF(1-effective_opacity(state.background_intensity, state.contrast_protection)/.88)
        painter.fillRect(result.rect(), veil)
        painter.setOpacity(.12)
        # Existing neutral material, never pigment-tinted or newly generated here.
        tw, th = tile.width(), tile.height()
        for y in range(0, height, th):
            for x in range(0, width, tw):
                painter.drawImage(x, y, tile)
    finally:
        painter.end()
    result.setDevicePixelRatio(dpr)
    return result, (perf_counter()-started)*1000


class BackgroundOverlay(QWidget):
    """Canvas-only child below normal controls, never a global transparency rule."""
    def __init__(self, parent, renderer):
        super().__init__(parent)
        self.renderer = renderer
        self.setObjectName('appearanceBackgroundCanvas')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setStyleSheet('QWidget#appearanceBackgroundCanvas { background: transparent; border: none; }')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.lower()
        self.hide()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.ChildAdded):
            self.setGeometry(obj.rect())
            self.lower()
        return False

    def paintEvent(self, event):
        raster = self.renderer.raster
        shell = self.renderer.shell
        if raster is None or shell is None or isdeleted(shell):
            return
        painter = QPainter(self)
        try:
            offset = self.mapTo(shell, self.rect().topLeft())
            painter.drawPixmap(-offset.x(), -offset.y(), raster)
        finally:
            painter.end()


class BackgroundRenderer(QObject):
    changed = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.shell = None
        self.source = QImage()
        self.identity = ''
        self.raster = None
        self.raster_key = None
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.overlays = []
        self.generation = 0
        self._active = False
        self._pending = None
        self._closed = False
        self.prepare_count = 0
        self.timings = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._prepare)
        manager.backgroundChanged.connect(self.schedule)
        manager.themeChanged.connect(self.schedule)

    def attach(self, shell, canvases):
        self.shell = shell
        shell.installEventFilter(self)
        self.add_canvases(canvases)
        self.schedule()

    def add_canvases(self, canvases):
        self.overlays = [overlay for overlay in self.overlays if not isdeleted(overlay)]
        seen = {overlay.parentWidget() for overlay in self.overlays}
        # Only explicit page roots and their scroll content canvases. Dense item
        # views, cards, sidebar, PlayerBar and popups keep their normal surfaces.
        for root in canvases:
            if root is None:
                continue
            candidates = [root]
            candidates += [area.widget() for area in root.findChildren(QScrollArea) if area.widget()]
            for widget in candidates:
                if widget in seen:
                    continue
                seen.add(widget)
                self.overlays.append(BackgroundOverlay(widget, self))
        self._refresh()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.DevicePixelRatioChange, QEvent.Type.Show):
            self.schedule()
        return False

    def set_source(self, image, identity):
        self.source, self.identity = image, identity
        self.cache.clear(); self.cache_bytes = 0
        self.raster = None; self.raster_key = None
        self.schedule()

    def _key(self):
        if self.shell is None or isdeleted(self.shell) or self.source.isNull():
            return None
        state = self.manager.state
        if state.background_mode is BackgroundMode.DEFAULT:
            return None
        return (self.identity, self.shell.width(), self.shell.height(), self.shell.devicePixelRatioF(),
                state.background_scaling, state.mode, state.background_intensity, state.contrast_protection)

    @pyqtSlot()
    def schedule(self):
        if self._closed:
            return
        key = self._key()
        if key is None and self.raster is None:
            return
        if key == self.raster_key and key is not None:
            return  # pigment change: no raster work, no IO
        self.generation += 1
        self._pending = None
        self._timer.stop()
        if key is None:
            self.raster = None; self.raster_key = None
            self._refresh()
        elif key in self.cache:
            self.raster = self.cache[key]; self.raster_key = key
            self.cache.move_to_end(key)
            self._refresh()
        else:
            if self.raster_key is not None and self.raster_key[5] is not key[5]:
                # Never briefly display Dark imagery behind newly Light text.
                self.raster = None; self.raster_key = None
                self._refresh()
            self._timer.start()

    @pyqtSlot()
    def _prepare(self):
        key = self._key()
        if self._closed or key is None:
            return
        if self._active:
            self._pending = (self.generation, key)
            return
        state = self.manager.state
        material = CanvasMaterial.DARK if state.mode is ThemeMode.DARK else CanvasMaterial.LIGHT
        tile = get_texture(material, base_color=self.manager.theme.bg_canvas, dpr=key[3]).toImage()
        # The helper tags DPR for pixmaps; tile loops operate in physical pixels.
        tile.setDevicePixelRatio(1)
        source = QImage(self.source)
        size, dpr = QSize(key[1], key[2]), key[3]
        job = BackgroundJob('render', self.generation,
                            lambda: (key, *compose(source, size, dpr, state, tile)))
        job.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self._active = True
        self.prepare_count += 1
        QThreadPool.globalInstance().start(job)

    @pyqtSlot(str, int, object, str)
    def _completed(self, kind, generation, payload, error):
        self._active = False
        self.accept_result(generation, payload, error)
        if self._pending and not self._closed:
            self._pending = None
            self._prepare()

    def accept_result(self, generation, payload, error=''):
        if self._closed or generation != self.generation:
            return False
        if error:
            self.failed.emit(error)
            return False
        key, image, elapsed = payload
        if key != self._key():
            return False
        pixmap = QPixmap.fromImage(image)
        cost = pixmap.width()*pixmap.height()*4
        while self.cache and (len(self.cache) >= 8 or self.cache_bytes+cost > CACHE_BUDGET):
            _, old = self.cache.popitem(last=False)
            self.cache_bytes -= old.width()*old.height()*4
        existing = self.cache.pop(key, None)
        if existing is not None:
            self.cache_bytes -= existing.width()*existing.height()*4
        self.cache[key] = pixmap
        self.cache_bytes += cost
        self.raster, self.raster_key = pixmap, key
        self.timings.append(elapsed)
        self.timings = self.timings[-32:]
        self._refresh()
        return True

    def _refresh(self):
        for overlay in self.overlays:
            if not isdeleted(overlay):
                overlay.setVisible(self.raster is not None)
                overlay.lower(); overlay.update()
        self.changed.emit()

    def shutdown(self):
        self._closed = True
        self.generation += 1
        self._timer.stop(); self._pending = None

    def is_idle(self):
        return not self._active


class BackgroundController(QObject):
    imported = pyqtSignal(str)
    failed = pyqtSignal(str)
    busyChanged = pyqtSignal(bool)
    customSaved = pyqtSignal(int, bool, str)
    customFailed = pyqtSignal(int, str)

    def __init__(self, manager, settings, parent=None, storage=None):
        super().__init__(parent)
        self.manager, self.settings = manager, settings
        self.storage = storage or BackgroundStorage()
        self.renderer = BackgroundRenderer(manager, self)
        self.path = ''
        self.assets = {}
        self.editor_dialog = None
        self.editor_save_generation = None
        self.generation = 0
        self._active = False
        self._pending = None
        self._closed = False
        self._cancel = Event()
        self.import_timings = {}
        self.restore_notice = ''
        self.renderer.failed.connect(self.failed)
        stored = settings.value(BACKGROUND_PATH_KEY, '')
        requested_mode = manager.state.background_mode
        restore = requested_mode is not BackgroundMode.DEFAULT
        stored_mode = requested_mode if restore else (BackgroundMode.CUSTOM if str(stored).split("/")[-1].startswith("custom-") else BackgroundMode.IMPORTED)
        if restore:
            # First frame is the safe Default until a validated owned asset is ready.
            manager.set_state(replace(manager.state, background_mode=BackgroundMode.DEFAULT))
        if stored and self.storage.owns(stored) and Path(stored).name.startswith("custom-" if stored_mode is BackgroundMode.CUSTOM else "background-"):
            self.request(stored, restore=True, activate=restore, mode=stored_mode)
        else:
            if restore:
                self.restore_notice = 'Сохранённый фон недоступен. Используется стандартный фон.'
            if self.storage.directory.is_dir():
                storage = self.storage
                job = BackgroundJob('cleanup', self.generation, lambda: storage.cleanup(''))
                job.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
                self._active = True
                QThreadPool.globalInstance().start(job)
        manager.backgroundChanged.connect(self._mode_changed)

    @pyqtSlot()
    def _mode_changed(self):
        if self.manager.state.background_mode is BackgroundMode.DEFAULT and self._active:
            self.generation += 1
            self._pending = None
            self.busyChanged.emit(False)

    def request(self, path, *, restore=False, activate=True, mode=BackgroundMode.IMPORTED):
        if self._closed or not path:
            return
        self.generation += 1
        request = (self.generation, str(path), restore, activate, mode, None, False)
        self.busyChanged.emit(True)
        if self._active:
            self._pending = request  # one latest pending, no unbounded runnable queue
        else:
            self._start(request)

    def _start(self, request):
        generation, path, restore, activate, mode, artwork, draft = request
        storage, cancelled = self.storage, self._cancel
        def operation():
            if artwork is None:
                image, timing = decode_image(path)
            else:
                image, timing = artwork, {}
            timing.update(asset_mode=mode.value, draft=draft)
            if cancelled.is_set():
                return None
            started = perf_counter()
            staged = '' if restore else storage.stage(image)
            timing['save_ms'] = (perf_counter()-started)*1000
            if cancelled.is_set():
                if staged:
                    storage.discard(staged)
                return None
            return image, staged, path, restore, activate, timing
        job = BackgroundJob('custom' if artwork is not None else 'import', generation, operation)
        job.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self._active = True
        QThreadPool.globalInstance().start(job)

    @pyqtSlot(str, int, object, str)
    def _completed(self, kind, generation, payload, error):
        self._active = False
        if kind != 'cleanup':
            accepted = self.accept_result(generation, payload, error)
            if not accepted and not self._closed and getattr(self, '_editor_restore_generation', None) == generation:
                self._editor_restore_generation = None
                dialog = self.open_editor(ignore_stored=True)
                if dialog is not None:
                    dialog.note.setText(error or 'Сохранённый холст повреждён; открыт пустой холст.')
            if kind == 'custom' and not accepted and not self._closed and generation == self.generation:
                self.customFailed.emit(generation, error or 'Не удалось сохранить рисунок. Проверьте права и свободное место.')
        elif error and not self._closed:
            self.failed.emit('Не удалось очистить старые копии фона: ' + error)
        if self._pending and not self._closed:
            request, self._pending = self._pending, None
            self._start(request)
        else:
            self.busyChanged.emit(False)

    def accept_result(self, generation, payload, error=''):
        staged = payload[1] if payload else ''
        if self._closed or generation != self.generation:
            if staged:
                try:
                    self.storage.discard(staged)
                except OSError:
                    pass  # next startup/import safely reclaims this owned orphan
            return False
        if error or payload is None:
            self.failed.emit(error or 'Не удалось загрузить фон')
            return False
        image, staged, original, restore, activate, timing = payload
        mode = BackgroundMode(timing.get('asset_mode', 'imported'))
        draft = timing.get('draft', False)
        if draft:
            try:
                owned = self.storage.publish(staged, 'draft')
            except (OSError, ValueError) as exc:
                self.failed.emit(str(exc))
                try: self.storage.discard(staged)
                except OSError: pass  # owned pending orphan; safe startup expiry
                return False
            self.import_timings = timing
            self.customSaved.emit(generation, True, owned)
            return True
        previous = self.settings.value(BACKGROUND_PATH_KEY, '') or self.path
        try:
            started = perf_counter()
            owned = original if restore else (self.storage.publish(staged, 'custom') if mode is BackgroundMode.CUSTOM else self.storage.publish(staged))
            timing['publish_ms'] = (perf_counter()-started)*1000
        except (OSError, ValueError) as exc:
            self.failed.emit(str(exc))
            if staged:
                try: self.storage.discard(staged)
                except OSError: pass
            return False
        target_state = replace(self.manager.state, background_mode=mode) if activate else self.manager.state
        if mode is BackgroundMode.CUSTOM and not restore:
            if not save_appearance(self.settings, target_state, ('background_mode',), background_path=owned,
                                   asset_paths={mode: owned, **self._preserved_imported()}):
                # Keep the active image/settings unchanged on a failed Custom commit.
                try: Path(owned).unlink(missing_ok=True)
                except OSError: pass  # owned orphan, reclaimed on next cleanup
                self.failed.emit('Не удалось сохранить настройки фона. Проверьте права и свободное место.')
                return False
        if restore and activate and self.settings.value(BACKGROUND_PATH_KEY, '') != owned:
            if not save_appearance(self.settings, target_state, ('background_mode',), background_path=owned, asset_paths={mode:owned}):
                self.failed.emit('Не удалось сохранить выбранный фон.')
                return False
        self.assets[mode] = (image, owned)
        self.import_timings = timing
        if activate or self.renderer.source.isNull() and mode is BackgroundMode.IMPORTED:
            self.path = owned
            self.renderer.set_source(image, owned)
        if activate:
            self.manager.set_state(target_state)
        if not restore and mode is BackgroundMode.IMPORTED:
            # Persist the owned path and mode as one settings sync. A failed sync
            # restores the old in-memory keys, so subsequent unrelated syncs cannot
            # accidentally publish an uncommitted image/mode.
            if not save_appearance(self.settings, self.manager.state, ('background_mode',), background_path=owned, asset_paths={mode: owned}):
                self.failed.emit('Фон выбран, но настройки не сохранены. Проверьте права и свободное место.')
        try:
            self.storage.cleanup(owned, previous)
        except OSError:
            self.failed.emit('Фон загружен, но старые копии пока не удалось удалить.')
        if mode is BackgroundMode.CUSTOM and not restore:
            self.customSaved.emit(generation, False, owned)
        self.imported.emit(Path(owned).name)
        if mode is BackgroundMode.CUSTOM and getattr(self, '_editor_restore_generation', None) == generation:
            self._editor_restore_generation = None
            self.open_editor()
        return True

    def _preserved_imported(self):
        entry = self.assets.get(BackgroundMode.IMPORTED)
        return {BackgroundMode.IMPORTED: entry[1]} if entry else {}

    def save_custom(self, image, *, draft=False):
        if self._closed:
            return None
        if image.isNull() or image.size() != QSize(960, 540):
            raise ValueError('Custom canvas must be 960×540')
        self.generation += 1
        request = (self.generation, '', False, not draft, BackgroundMode.CUSTOM, QImage(image), draft)
        self.busyChanged.emit(True)
        if self._active:
            self._pending = request
        else:
            self._start(request)
        return self.generation

    def cancel_custom(self, generation):
        if generation == self.generation:
            self.generation += 1
            self._pending = None
        self._editor_restore_generation = None

    def open_editor(self, *, ignore_stored=False):
        if self._closed:
            return
        if self.editor_dialog is not None and not isdeleted(self.editor_dialog):
            self.editor_dialog.raise_(); self.editor_dialog.activateWindow()
            return self.editor_dialog
        from .canvas_dialog import CanvasEditorDialog
        entry = self.assets.get(BackgroundMode.CUSTOM)
        path = self.settings.value(ASSET_PATH_KEYS[BackgroundMode.CUSTOM], '')
        # Opening is a GUI action; an uncached asset is decoded in the existing
        # finite worker lane before enabling an editor, never in paint/input.
        if not ignore_stored and entry is None and path and self.storage.owns(path) and Path(path).is_file():
            self.request(path, restore=True, activate=False, mode=BackgroundMode.CUSTOM)
            self._editor_restore_generation = self.generation
            return
        parent = self.parent() if isinstance(self.parent(), QWidget) else None
        dialog = CanvasEditorDialog(self, entry[0] if entry else None, parent)
        self.editor_dialog = dialog
        dialog.finished.connect(self._editor_closed)
        dialog.destroyed.connect(self._editor_destroyed)
        dialog.show()
        return dialog

    @pyqtSlot(int)
    def _editor_closed(self, result):
        self.editor_dialog = None
        self.editor_save_generation = None

    @pyqtSlot()
    def _editor_destroyed(self):
        if self.editor_dialog is not None and not isdeleted(self.editor_dialog):
            return  # a previous dialog may be deleted after its replacement opens
        if self.editor_save_generation is not None:
            self.cancel_custom(self.editor_save_generation)
        self.editor_dialog = None
        self.editor_save_generation = None

    def choose_mode(self, mode, appearance_controller):
        if mode is BackgroundMode.DEFAULT:
            self.generation += 1; self._pending = None
            self.busyChanged.emit(False)
            appearance_controller.choose('background_mode', mode)
            return
        self.generation += 1
        self._pending = None
        entry = self.assets.get(mode)
        if entry:
            self.path = entry[1]; self.renderer.set_source(*entry)
            state = replace(self.manager.state, background_mode=mode)
            self.manager.set_state(state)
            if not save_appearance(self.settings, state, ('background_mode',), background_path=self.path,
                                   asset_paths={mode:self.path}):
                self.failed.emit('Не удалось сохранить выбранный фон.')
            return
        path = self.settings.value(ASSET_PATH_KEYS[mode], '')
        if path and self.storage.owns(path):
            self.request(path, restore=True, mode=mode)
        elif mode is BackgroundMode.CUSTOM:
            self.open_editor()
        else:
            self.failed.emit('Сначала выберите изображение.')

    def shutdown(self):
        self._closed = True
        self.generation += 1
        self._pending = None
        self._cancel.set()
        self.renderer.shutdown()
        if self.editor_dialog is not None and not isdeleted(self.editor_dialog):
            self.editor_dialog.reject()

    def is_idle(self):
        return not self._active and self.renderer.is_idle()
