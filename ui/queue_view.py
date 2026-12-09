"""Native queue views over PlaylistManager; no independently mutable item list."""
import json
import weakref
from collections import OrderedDict

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QMimeData, QSize, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon, QColor, QPalette, QPen
from PyQt6.QtWidgets import (QListView, QAbstractItemView, QStyledItemDelegate, QWidget,
                            QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QMenu,
                            QProxyStyle, QStyle, QStyleFactory, QApplication)
from PyQt6.sip import isdeleted
from utils.cover_loader import CoverLoader
from ui.elided_label import ElidedLabel
from ui.appearance.states import StateBlock
from ui.appearance.track import TrackPainter, queue_presentation


class QueueModel(QAbstractListModel):
    MIME = 'application/x-liteplayer-queue-row'

    def __init__(self, queue, parent=None):
        super().__init__(parent)
        self.queue = queue
        self.shuffle = False
        self.playing_key = None
        self.pending_key = None
        self.playing = False
        self.accepted = False
        self.accepted_index = None
        self._statuses = {}
        self._revision = 0
        self._moving = False
        # Bounded Qt DecorationRole representations, not an image loader/cache.
        self._decorations = OrderedDict()
        self._requested = set()
        self.unavailable_keys = set()
        queue.playlist_changed.connect(self._queue_changed)
        queue.current_changed.connect(self.refresh_status)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.queue.items)

    def _queue_changed(self):
        if self._moving:
            return
        self.beginResetModel()
        self._revision += 1
        self._statuses = self._status_map()
        self.endResetModel()

    def _status_map(self):
        traversal = self.queue.traversal(shuffle=self.shuffle)
        statuses = {i: 'Уже было' for i in traversal['past']}
        for rank, i in reversed(list(enumerate(traversal['upcoming'], 1))):
            statuses[i] = f'Далее №{rank}'
        for i in traversal["failed"]:
            statuses[i] = 'Недоступен — можно повторить вручную'
        if self.unavailable_keys:
            for i, track in enumerate(self.queue.items):
                if self.queue._track_key(track) in self.unavailable_keys:
                    statuses[i] = 'Локальный файл недоступен'
        selected = self.queue.current_index
        accepted_index = self.accepted_index
        if accepted_index is not None and self.accepted:
            statuses[accepted_index] = '▶ Играет' if self.playing else 'Ⅱ Пауза / завершён'
        if selected >= 0:
            if self.pending_key == self.queue._track_key(self.queue.items[selected]):
                statuses[selected] = 'Загрузка…'
            elif (selected != accepted_index or not self.accepted) and self.queue._track_key(self.queue.items[selected]) not in self.unavailable_keys:
                statuses[selected] = 'Выбран'
        return statuses

    def set_playback(self, *, key, pending, playing, accepted, accepted_index, shuffle):
        values = (key, pending, playing, accepted, accepted_index, shuffle)
        if values == (self.playing_key, self.pending_key, self.playing, self.accepted, self.accepted_index, self.shuffle):
            return
        self.playing_key, self.pending_key, self.playing, self.accepted, self.accepted_index, self.shuffle = values
        self.refresh_status()

    def refresh_status(self, *_args):
        if self._moving:
            return
        statuses = self._status_map()
        old_statuses = self._statuses
        self._statuses = statuses
        for row in set(statuses) | set(old_statuses):
            if 0 <= row < self.rowCount() and statuses.get(row) != old_statuses.get(row):
                self.dataChanged.emit(self.index(row), self.index(row))
        self._statuses = statuses

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.queue.items):
            return None
        track = self.queue.items[index.row()]
        status = self._statuses.get(index.row(), '')
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            seconds = int(track.duration_s)
            return f'{status} · {track.title}\n{track.artist} · {seconds // 60}:{seconds % 60:02d}'
        if role == Qt.ItemDataRole.ToolTipRole:
            return f'{track.title}\n{track.artist}\n{track.album}\n{status}'
        if role == Qt.ItemDataRole.UserRole:
            return track
        if role == Qt.ItemDataRole.DecorationRole and track.cover_url:
            return self._cover_icon(track.cover_url)
        return None

    def _cover_icon(self, url):
        if url in self._decorations:
            self._decorations.move_to_end(url)
            return self._decorations[url]
        if url not in self._requested:
            self._requested.add(url)
            owner = weakref.ref(self)

            def ready(pixmap):
                model = owner()
                if model is None or isdeleted(model):
                    return
                model._requested.discard(url)
                if pixmap is None or pixmap.isNull():
                    return
                model._decorations[url] = QIcon(pixmap)
                while len(model._decorations) > 32:
                    model._decorations.popitem(last=False)
                for row, track in enumerate(model.queue.items):
                    if track.cover_url == url:
                        index = model.index(row)
                        model.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])
            CoverLoader.instance().load_cover(url, ready)
        return self._decorations.get(url)

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled

    def supportedDropActions(self):
        return Qt.DropAction.MoveAction

    def mimeTypes(self):
        return [self.MIME]

    def mimeData(self, indexes):
        mime = QMimeData()
        if indexes:
            mime.setData(self.MIME, json.dumps({'row': indexes[0].row(), 'revision': self._revision}).encode())
        return mime

    def dropMimeData(self, mime, action, row, column, parent):
        if action == Qt.DropAction.IgnoreAction:
            return True
        if action != Qt.DropAction.MoveAction or not mime.hasFormat(self.MIME):
            return False
        try:
            payload = json.loads(bytes(mime.data(self.MIME)))
            source = payload['row']
            if type(source) is not int or payload['revision'] != self._revision:
                return False
        except (ValueError, TypeError, KeyError):
            return False
        destination = row if row >= 0 else (parent.row() if parent.isValid() else self.rowCount())
        return self.moveRows(QModelIndex(), source, 1, QModelIndex(), destination)

    def moveRows(self, source_parent, source_row, count, destination_parent, destination_child):
        if (source_parent.isValid() or destination_parent.isValid() or count != 1 or
                not 0 <= source_row < self.rowCount() or not 0 <= destination_child <= self.rowCount() or
                destination_child in (source_row, source_row + 1)):
            return False
        if not self.beginMoveRows(source_parent, source_row, source_row, destination_parent, destination_child):
            return False
        self._moving = True
        try:
            destination = destination_child - (destination_child > source_row)
            self.queue.move(source_row, destination)
            self._revision += 1
        finally:
            self.endMoveRows()
            self._moving = False
        self.refresh_status()
        return True


class QueueDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.theme = None

    def paint(self, painter, option, index):
        if self.theme is None:
            return super().paint(painter, option, index)
        TrackPainter.paint(painter, option.rect, queue_presentation(index, option),
                           self.theme, painter.device().devicePixelRatioF(), option.font)

    def sizeHint(self, option, index):
        return QSize(180, 60)


class QueueDropStyle(QProxyStyle):
    """Color only the native insertion primitive; keep its native geometry."""
    def __init__(self, parent):
        # Own an independent native style, never QApplication's shared style.
        super().__init__(QStyleFactory.create(QApplication.style().objectName()))
        self.setParent(parent)
        self.theme = None

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_IndicatorItemViewItemDrop and self.theme is not None:
            painter.save()
            painter.setPen(QPen(QColor(self.theme.selected_edge), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(option.rect)
            painter.restore()
        else:
            super().drawPrimitive(element, option, painter, widget)


class QueueView(QListView):
    play_requested = pyqtSignal(int)
    next_requested = pyqtSignal(int)
    remove_requested = pyqtSignal(int)
    favorite_requested = pyqtSignal(int)
    playlist_requested = pyqtSignal(int)

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.setProperty('queueList', True)
        self.setModel(model)
        self.setItemDelegate(QueueDelegate(self))
        self.setIconSize(QSize(44, 44))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setAccessibleName('Очередь воспроизведения')
        self.activated.connect(lambda index: self.play_requested.emit(index.row()))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.setMouseTracking(True)
        self._drop_style = QueueDropStyle(self)
        self.setStyle(self._drop_style)
        # Single-shot preparation outside delegate paint. Existing model owns
        # requests, lifecycle validation and its bounded decoded cover cache.
        self._cover_timer = QTimer(self)
        self._cover_timer.setSingleShot(True)
        self._cover_timer.timeout.connect(self._prepare_visible_covers)
        self.verticalScrollBar().valueChanged.connect(self._schedule_covers)
        model.modelReset.connect(self._schedule_covers)
        model.rowsMoved.connect(self._schedule_covers)
        model.dataChanged.connect(self._schedule_covers)
        owner = parent
        while owner is not None and not hasattr(owner, '_appearance'):
            owner = owner.parent()
        if owner is not None:
            owner._appearance.themeChanged.connect(self.apply_theme)
            self.apply_theme(owner._appearance.theme)

    def apply_theme(self, theme):
        self.itemDelegate().theme = theme
        self._drop_style.theme = theme
        style = f"""
            QListView[queueList="true"] {{ background: {theme.queue_surface}; border: none; outline: none; padding: 2px; }}
            QListView[queueList="true"]::item {{ border: none; padding: 0; margin: 0; background: transparent; }}
            QListView[queueList="true"]::item:selected, QListView[queueList="true"]::item:hover {{ background: transparent; border: none; }}
        """
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Highlight, QColor(theme.selected_edge))
        self.setPalette(palette)
        container = self.parentWidget()
        if container is not None:
            container.setObjectName('appearanceQueueContainer')
            container_style = f"""
                QWidget#appearanceQueueContainer {{ background: {theme.queue_surface}; border: none; }}
                QWidget#appearanceQueueContainer QLabel {{ color: {theme.text_secondary}; }}
                QWidget#appearanceQueueContainer QLabel[sectionHeader="true"] {{ color: {theme.text_primary}; }}
                QWidget#appearanceQueueContainer QPushButton {{ background: {theme.button_surface}; color: {theme.text_primary}; border: 1px solid {theme.ink_faint}; }}
                QWidget#appearanceQueueContainer QPushButton:hover {{ background: {theme.hover_fill}; }}
                QWidget#appearanceQueueContainer QPushButton:pressed {{ background: {theme.selected_fill}; }}
                QWidget#appearanceQueueContainer QPushButton:disabled {{ color: {theme.disabled_text}; }}
            """
            if container.styleSheet() != container_style:
                container.setStyleSheet(container_style)
        self.viewport().update()

    def _schedule_covers(self, *_args):
        if not self._cover_timer.isActive():
            self._cover_timer.start(0)

    def _prepare_visible_covers(self):
        if not self.isVisible():
            return
        # Skip the view's two-pixel padding, which is not a model index.
        start = self.indexAt(QPoint(3, 3)).row()
        if start < 0:
            start = 0
        count = self.viewport().height() // 60 + 2
        for row in range(start, min(start + count, self.model().rowCount())):
            self.model().data(self.model().index(row), Qt.ItemDataRole.DecorationRole)

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_covers()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_cover_timer'):
            self._schedule_covers()

    def keyPressEvent(self, event):
        row = self.currentIndex().row()
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            if row >= 0:
                self.play_requested.emit(row)
        elif (event.key() == Qt.Key.Key_Menu or
              (event.key() == Qt.Key.Key_F10 and
               event.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
            event.accept()
            if row >= 0:
                index = self.currentIndex()
                menu = self.context_menu(index)
                try:
                    menu.exec(self.viewport().mapToGlobal(self.visualRect(index).center()))
                finally:
                    menu.deleteLater()
        elif event.key() == Qt.Key.Key_Delete:
            event.accept()
            if row >= 0:
                self.remove_requested.emit(row)
        elif event.modifiers() & Qt.KeyboardModifier.AltModifier and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            event.accept()
            self.move_selected(-1 if event.key() == Qt.Key.Key_Up else 1)
        else:
            super().keyPressEvent(event)

    def move_selected(self, direction):
        row = self.currentIndex().row()
        target = row + direction
        if 0 <= target < self.model().rowCount():
            self.model().queue.move(row, target)
            self.setCurrentIndex(self.model().index(target))

    def context_menu(self, index):
        menu = QMenu(self)
        metadata = self.model().data(index, Qt.ItemDataRole.UserRole)
        if metadata is None:
            return menu
        # Resolve the row when the action executes, since an EOF can move the selection meanwhile.
        def row():
            return next((i for i, track in enumerate(self.model().queue.items) if track is metadata), -1)
        for text, signal in (('Воспроизвести', self.play_requested), ('Следующим', self.next_requested),
                             ('Удалить', self.remove_requested), ('Избранное', self.favorite_requested),
                             ('В плейлист', self.playlist_requested)):
            action = menu.addAction(text)
            action.triggered.connect(lambda checked=False, output=signal: output.emit(row()))
        for text, direction in (('Выше', -1), ('Ниже', 1)):
            action = menu.addAction(text)
            action.triggered.connect(lambda checked=False, step=direction: self.model().queue.move(row(), row() + step))
        return menu

    def _menu(self, point):
        index = self.indexAt(point)
        if not index.isValid():
            return
        menu = self.context_menu(index)
        try:
            menu.exec(self.viewport().mapToGlobal(point))
        finally:
            menu.deleteLater()


class QueueScreen(QWidget):
    clear_upcoming_requested = pyqtSignal()
    stop_clear_requested = pyqtSignal()
    save_as_playlist_requested = pyqtSignal()
    undo_requested = pyqtSignal()

    def __init__(self, model, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        title = QLabel('Очередь', self)
        title.setProperty('sectionHeader', True)
        root.addWidget(title)
        self.current_label = ElidedLabel('Ничего не играет', self)
        root.addWidget(self.current_label)
        self.legend = QLabel('«Далее №» показывает фактический порядок; «Уже было» — текущий цикл, а не общую историю.', self)
        self.legend.setWordWrap(True)
        root.addWidget(self.legend)
        self.view = QueueView(model, self)
        root.addWidget(self.view, 1)
        self.empty_hint = StateBlock('Очередь пуста. Добавьте треки из поиска, альбома, плейлиста или библиотеки.', self)
        self.empty_hint.setWordWrap(True)
        root.addWidget(self.empty_hint)
        model.modelReset.connect(self._update_empty_hint)
        model.rowsInserted.connect(self._update_empty_hint)
        model.rowsRemoved.connect(self._update_empty_hint)
        self._update_empty_hint()
        actions = QHBoxLayout()
        secondary_actions = QHBoxLayout()
        self.buttons = {}
        for text, callback in (('Выше', lambda: self.view.move_selected(-1)),
                               ('Ниже', lambda: self.view.move_selected(1)),
                               ('Удалить', lambda: self.view.remove_requested.emit(self.view.currentIndex().row())),
                               ('Очистить далее', self.clear_upcoming_requested.emit),
                               ('Сохранить как плейлист', self.save_as_playlist_requested.emit),
                               ('Отменить', self.undo_requested.emit),
                               ('Остановить и очистить', self.stop_clear_requested.emit)):
            button = QPushButton(text, self)
            button.setAccessibleName(text)
            button.clicked.connect(callback)
            if text in ('Сохранить как плейлист', 'Отменить'):
                secondary_actions.addWidget(button)
            else:
                actions.addWidget(button)
            self.buttons[text] = button
        self.buttons['Отменить'].setEnabled(False)
        root.addLayout(actions)
        root.addLayout(secondary_actions)

    def _update_empty_hint(self, *_args):
        self.empty_hint.setVisible(self.view.model().rowCount() == 0)
