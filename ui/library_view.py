"""Model/view library snapshot; persistent state belongs to LibraryStore."""
from collections import OrderedDict
import weakref
from PyQt6.QtCore import QAbstractTableModel, QAbstractListModel, QSize, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QTabWidget, QTableView, QListWidget, QListView, QFileDialog, QLineEdit, QHeaderView, QMenu)
from PyQt6.sip import isdeleted
from core.local_library import search_text, album_key, album_order, group_tracks
from utils.cover_loader import CoverLoader
from ui.appearance.library import LibraryDelegate, VisibleLibraryCovers, build_library_stylesheet
from ui.appearance.states import StateBlock


class LibraryGroupModel(QAbstractListModel):
    def __init__(self,parent=None):
        super().__init__(parent); self.rows=[]
    def set_rows(self,rows):
        self.beginResetModel(); self.rows=rows; self.endResetModel()
    def rowCount(self,parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.rows)
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and 0 <= index.row() < len(self.rows):
            if role in (Qt.ItemDataRole.DisplayRole,Qt.ItemDataRole.ToolTipRole): return self.rows[index.row()][1]
            if role==Qt.ItemDataRole.UserRole: return self.rows[index.row()][0]


class LibraryTrackModel(QAbstractTableModel):
    HEADERS = ('Название', 'Исполнитель', 'Альбом', 'Длительность', 'Доступность')
    def __init__(self, parent=None):
        super().__init__(parent); self.rows = []; self._icons = OrderedDict(); self._pending = set()
    def set_rows(self, rows):
        self.beginResetModel(); self.rows = rows; self.endResetModel()
    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.rows)
    def columnCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.HEADERS)
    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows): return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.UserRole: return row
        if role == Qt.ItemDataRole.ToolTipRole: return '\n'.join((row['title'],row['artist'],row['album'],row['file_path'],row.get('error','')))
        if role == Qt.ItemDataRole.DisplayRole:
            duration = int(row.get('duration_s') or 0)
            return (row['title'],row['artist'],row['album'],f'{duration//60}:{duration%60:02d}',
                    {'AVAILABLE':'Доступен','MISSING':'Файл отсутствует','UNAVAILABLE':'Нет доступа','ERROR':'Ошибка metadata','UNSUPPORTED':'Нет поддержки формата'}.get(row['availability'],'Недоступен'))[index.column()]
        if role == Qt.ItemDataRole.DecorationRole and index.column() == 0 and row.get('cover_url'):
            url = row['cover_url']
            if url in self._icons:
                self._icons.move_to_end(url); return self._icons[url]
            if url not in self._pending:
                self._pending.add(url); owner = weakref.ref(self)
                def ready(pixmap):
                    model = owner()
                    if model is None or isdeleted(model): return
                    model._pending.discard(url)
                    if pixmap is None or pixmap.isNull(): return
                    model._icons[url] = QIcon(pixmap)
                    while len(model._icons) > 32: model._icons.popitem(last=False)
                    for n, track in enumerate(model.rows):
                        if track.get('cover_url') == url:
                            model.dataChanged.emit(model.index(n,0),model.index(n,0),[Qt.ItemDataRole.DecorationRole])
                CoverLoader.instance().load_cover(url, ready)
            return self._icons.get(url)


class LibraryView(QWidget):
    play_requested = pyqtSignal(dict)
    next_requested = pyqtSignal(dict)
    queue_requested = pyqtSignal(dict)
    favorite_requested = pyqtSignal(dict)
    album_requested = pyqtSignal(object)
    artist_requested = pyqtSignal(str)
    def __init__(self, service, parent=None):
        super().__init__(parent); self.service=service; self.tracks=[]; self.albums={}; self.artists={}
        root=QVBoxLayout(self)
        title=QLabel('Библиотека',self); title.setProperty('sectionHeader',True); root.addWidget(title)
        self.status=StateBlock('Загрузка библиотеки…',self); self.status.setWordWrap(True); root.addWidget(self.status)
        self.add_folder_hint=QPushButton('Добавить папку с музыкой',self)
        self.add_folder_hint.setAccessibleName('Добавить папку с музыкой')
        self.add_folder_hint.clicked.connect(self._choose_folder)
        self.add_folder_hint.hide(); root.addWidget(self.add_folder_hint)
        self.formats_label=QLabel('',self); self.formats_label.setWordWrap(True); root.addWidget(self.formats_label); self.update_formats()
        self.tabs=QTabWidget(self); root.addWidget(self.tabs,1)
        page=QWidget(self); layout=QVBoxLayout(page)
        self.filter=QLineEdit(self); self.filter.setPlaceholderText('Поиск по библиотеке'); self.filter.setAccessibleName('Поиск по библиотеке'); layout.addWidget(self.filter)
        self.filter_status=QLabel('',self); self.filter_status.hide(); layout.addWidget(self.filter_status)
        self.model=LibraryTrackModel(self)
        self.table=QTableView(self); self.table.setModel(self.model); self.table.setAccessibleName('Локальные треки')
        self.table.setIconSize(QSize(36,36))
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows); self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setDefaultSectionSize(48); self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu); self.table.customContextMenuRequested.connect(self._menu)
        self.table.activated.connect(lambda index:self.play_requested.emit(self.model.rows[index.row()]))
        layout.addWidget(self.table,1); buttons=QHBoxLayout()
        self.actions={}
        for text,signal in (('Воспроизвести',self.play_requested),('Следующим',self.next_requested),('В очередь',self.queue_requested),('Избранное',self.favorite_requested)):
            button=QPushButton(text,self); button.setAccessibleName(text); button.clicked.connect(lambda checked=False,out=signal:self._selected(out)); buttons.addWidget(button); self.actions[text]=button
        layout.addLayout(buttons); self.tabs.addTab(page,'Треки')
        self.album_model=LibraryGroupModel(self); self.album_list=QListView(self); self.album_list.setModel(self.album_model); self.album_list.setUniformItemSizes(True)
        self.album_list.activated.connect(lambda index:self.album_requested.emit(self.album_model.data(index,Qt.ItemDataRole.UserRole))); self.tabs.addTab(self.album_list,'Альбомы')
        self.artist_model=LibraryGroupModel(self); self.artist_list=QListView(self); self.artist_list.setModel(self.artist_model); self.artist_list.setUniformItemSizes(True)
        self.artist_list.activated.connect(lambda index:self.artist_requested.emit(self.artist_model.data(index,Qt.ItemDataRole.UserRole))); self.tabs.addTab(self.artist_list,'Исполнители')
        folders_page=QWidget(self); folders_layout=QVBoxLayout(folders_page)
        self.folder_list=QListWidget(self); folders_layout.addWidget(self.folder_list,1)
        folder_buttons=QHBoxLayout()
        for text,callback in (('Добавить папку',self._choose_folder),('Убрать папку',self._remove_folder),('Пересканировать',self.service.rescan)):
            button=QPushButton(text,self); button.setAccessibleName(text); button.clicked.connect(callback); folder_buttons.addWidget(button)
        folders_layout.addLayout(folder_buttons); self.tabs.addTab(folders_page,'Папки')
        self.filter.textChanged.connect(self._filter)
        self._busy=False; self._scan_error=False
        self.service.updated.connect(self.set_snapshot); self.service.scan_state.connect(self._scan_status)
        self.setObjectName('appearanceLibrary')
        for widget in self.findChildren(QWidget):
            widget.setProperty('appearanceLibrary', True)
        owner = parent
        while owner is not None and not hasattr(owner, '_appearance'):
            owner = owner.parent()
        self._appearance_owner = owner
        def playing_identity():
            model = getattr(owner, '_queue_model', None)
            return getattr(owner, '_playing_queue_key', None) if model is not None and model.accepted and model.playing else None
        self.table.setItemDelegate(LibraryDelegate(self.table, playback=playing_identity))
        for view in (self.album_list, self.artist_list):
            view.setItemDelegate(LibraryDelegate(view, group=True))
        self.table.setMouseTracking(True)
        self._visible_covers = VisibleLibraryCovers(self)
        self.tabs.currentChanged.connect(self._visible_covers.schedule)
        if owner is not None:
            owner._appearance.themeChanged.connect(self.apply_theme)
            owner._engine.playback_state_changed.connect(self._refresh_playing)
            owner._queue_model.dataChanged.connect(self._refresh_playing)
            owner._queue_model.modelReset.connect(self._refresh_playing)
            self.apply_theme(owner._appearance.theme)

    @pyqtSlot()
    def _refresh_playing(self):
        self.table.viewport().update()

    @pyqtSlot(object)
    def apply_theme(self, theme):
        style = build_library_stylesheet(theme)
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        self.status.apply_theme(theme)
        for view in (self.table, self.album_list, self.artist_list):
            view.itemDelegate().theme = theme
            view.viewport().update()

    def showEvent(self, event):
        super().showEvent(event)
        self._visible_covers.schedule()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_visible_covers'):
            self._visible_covers.schedule()


    def _scan_status(self,message):
        self._busy=message.startswith(('Сканирование','Обновление'))
        self._scan_error=message.startswith('Не удалось')
        self.status.setText(message)

    def update_formats(self):
        self.formats_label.setText('Форматы текущего движка: ' + (', '.join(sorted(self.service.scanner.extensions)) or 'нет доступных декодеров'))

    def _selected(self, signal):
        index=self.table.currentIndex()
        if index.isValid(): signal.emit(self.model.rows[index.row()])
    def _menu(self, point):
        index=self.table.indexAt(point)
        if not index.isValid(): return
        data=self.model.rows[index.row()]; menu=QMenu(self)
        for text,out in (('Воспроизвести',self.play_requested),('Следующим',self.next_requested),('В очередь',self.queue_requested),('Избранное',self.favorite_requested)):
            action=menu.addAction(text); action.triggered.connect(lambda checked=False,signal=out:signal.emit(data))
        try: menu.exec(self.table.viewport().mapToGlobal(point))
        finally: menu.deleteLater()
    def _filter(self, query):
        key=search_text(query)
        self.model.set_rows([row for row in self.tracks if key in row['search_key']] if key else self.tracks)
        self.filter_status.setVisible(bool(key))
        self.filter_status.setText(f'Найдено: {self.model.rowCount()}' if self.model.rowCount() else 'Ничего не найдено в библиотеке.')
    def set_snapshot(self, snapshot):
        if 'error' in snapshot:
            self.status.setText(snapshot['error']); self.status.set_kind('ERROR'); return
        self.tracks=snapshot['tracks']; self._filter(self.filter.text())
        groups=snapshot if 'albums' in snapshot else group_tracks(self.tracks)
        self.albums=groups['albums']; self.artists=groups['artists']
        self.album_model.set_rows(groups['album_rows']); self.artist_model.set_rows(groups['artist_rows'])
        self.folder_list.clear()
        from PyQt6.QtWidgets import QListWidgetItem
        warnings=[]
        for folder in snapshot['folders']:
            item=QListWidgetItem(folder['path']); item.setData(Qt.ItemDataRole.UserRole,folder['path']); item.setToolTip(folder['warning']); self.folder_list.addItem(item)
            if folder['warning']: warnings.append(folder['warning'])
        if not self._busy and not self._scan_error:
            self.status.setText(('Нет папок. Добавьте музыкальную папку.' if not snapshot['folders'] else f"Треков: {len(self.tracks)}" if self.tracks else 'Библиотека пуста. Нажмите «Пересканировать».') + (' · '+ '; '.join(sorted(set(warnings))) if warnings else ''))
        self.add_folder_hint.setVisible(not snapshot['folders'])
    def add_folder(self,path):
        self.service.configure('add',path)
    def _choose_folder(self):
        path=QFileDialog.getExistingDirectory(self,'Музыкальная папка')
        if path: self.add_folder(path)
        return bool(path)
    def _remove_folder(self):
        item=self.folder_list.currentItem()
        if item:
            self.service.configure('remove',item.data(Qt.ItemDataRole.UserRole))
