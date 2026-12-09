"""Library table/group adapters. No store/scanner access, no IO in paint."""
from PyQt6.QtCore import Qt, QTimer, QPoint, QSize
from PyQt6.QtWidgets import QStyledItemDelegate, QStyle
from .track import TrackPresentation, TrackPainter


def build_library_stylesheet(t):
    return f'''
QWidget#appearanceLibrary {{ background: {t.bg_canvas}; color: {t.text_primary}; }}
QLabel[appearanceLibrary="true"] {{ color: {t.text_secondary}; }}
QLabel[appearanceLibrary="true"][sectionHeader="true"] {{ color: {t.text_primary}; }}
QLineEdit[appearanceLibrary="true"] {{ background: {t.bg_surface}; color: {t.text_primary}; border-color: {t.ink_faint}; }}
QLineEdit[appearanceLibrary="true"]:focus {{ border-color: {t.focus_ink}; }}
QTableView[appearanceLibrary="true"], QListView[appearanceLibrary="true"], QListWidget[appearanceLibrary="true"] {{ background: {t.bg_surface}; color: {t.text_primary}; gridline-color: {t.ink_faint}; border-color: {t.ink_faint}; selection-background-color: {t.selected_fill}; selection-color: {t.text_primary}; }}
QHeaderView[appearanceLibrary="true"]::section {{ background: {t.bg_surface}; color: {t.text_secondary}; border-color: {t.ink_faint}; }}
QTabWidget[appearanceLibrary="true"]::pane {{ background: {t.bg_canvas}; border-color: {t.ink_faint}; }}
QTabBar[appearanceLibrary="true"]::tab {{ background: {t.bg_surface}; color: {t.text_secondary}; border: 1px solid transparent; border-bottom: 2px solid transparent; padding: 6px 10px; }}
QTabBar[appearanceLibrary="true"]::tab:selected {{ background: {t.selected_fill}; color: {t.text_primary}; border-bottom-color: {t.selected_edge}; }}
QTabBar[appearanceLibrary="true"]::tab:focus {{ color: {t.focus_ink}; border-color: {t.focus_ink}; }}
QPushButton[appearanceLibrary="true"] {{ background: {t.button_surface}; color: {t.text_primary}; border-color: {t.ink_faint}; }}
QPushButton[appearanceLibrary="true"]:hover {{ background: {t.hover_fill}; }}
QPushButton[appearanceLibrary="true"]:pressed {{ background: {t.selected_fill}; }}
QPushButton[appearanceLibrary="true"]:focus {{ border-color: {t.focus_ink}; }}
'''


class LibraryDelegate(QStyledItemDelegate):
    def __init__(self, parent, *, playback=lambda: None, group=False):
        super().__init__(parent)
        self.theme = None
        self.playback = playback
        self.group = group

    def sizeHint(self, option, index):
        return super().sizeHint(option, index) if self.group else QSize(80, 48)

    def paint(self, painter, option, index):
        if self.theme is None:
            return super().paint(painter, option, index)
        # Direct public role access avoids QVariant copying the metadata dict
        # for every visible table cell. The model remains unchanged.
        model = index.model()
        data = model.data(index, Qt.ItemDataRole.UserRole)
        flags = option.state
        if self.group:
            identity, available, cover = str(data), True, None
        else:
            identity = data['track_id']
            available = data['availability'] == 'AVAILABLE'
            cover = index.model()._icons.get(data.get('cover_url')) if index.column() == 0 else None
        track = TrackPresentation(identity, None, '', '', '', 0, cover, '', available,
                                  bool(flags & QStyle.StateFlag.State_Selected),
                                  not self.group and identity == self.playback(),
                                  bool(flags & QStyle.StateFlag.State_HasFocus),
                                  bool(flags & QStyle.StateFlag.State_MouseOver))
        TrackPainter.paint_cell(painter, option.rect, track, self.theme,
                                painter.device().devicePixelRatioF(), option.font,
                                model.data(index, Qt.ItemDataRole.DisplayRole) or '',
                                title_column=self.group or index.column() == 0,
                                metrics=option.fontMetrics)


class VisibleLibraryCovers(QTimer):
    """Prepare the existing model's DecorationRole outside delegate painting."""
    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.setSingleShot(True)
        self.timeout.connect(self.prepare)
        view.table.verticalScrollBar().valueChanged.connect(self.schedule)
        view.model.modelReset.connect(self.schedule)
        view.model.dataChanged.connect(self.schedule)

    def schedule(self, *_args):
        if not self.isActive():
            self.start(0)

    def prepare(self):
        table = self.view.table
        if not table.isVisible():
            return
        first = max(0, table.indexAt(QPoint(1, 1)).row())
        count = table.viewport().height() // table.verticalHeader().defaultSectionSize() + 2
        for row in range(first, min(first + count, self.view.model.rowCount())):
            self.view.model.data(self.view.model.index(row, 0), Qt.ItemDataRole.DecorationRole)
