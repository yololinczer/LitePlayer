"""Virtual rows: fifty thousand entries still allocate one model + one delegate."""
from functools import lru_cache
from PyQt6.QtCore import QAbstractListModel, QModelIndex, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPixmap
from PyQt6.QtWidgets import QStyle, QStyledItemDelegate
from . import sketch
from .tokens import COLORS, PALETTES, palette_name
from .texture import _tile

TRACKS = (
    ('Тёплый свет', 'Маяк', 'После полуночи', '3:42'),
    ('Quiet Objects', 'North Room', 'Still Life', '4:18'),
    ('Медленно', 'Новые берега', 'Контуры', '3:56'),
    ('Paper Moon', 'Small Hours', 'Blue Notes', '5:07'),
    ('Линии на воде', 'Маяк', 'После полуночи', '4:12'),
    ('A Place to Return', 'North Room', 'Still Life', '3:21'),
    ('Полярный вечер', 'Новые берега', 'Контуры', '4:44'),
    ('The Space Between', 'Small Hours', 'Blue Notes', '3:38'),
)

def artwork(variant, size=48, dpr=1.0, mode="contrast"):
    return _artwork(variant, size, dpr, mode, palette_name())

@lru_cache(maxsize=128)
def _artwork(variant, size, dpr, mode, palette):
    p = QPixmap(round(size*dpr), round(size*dpr))
    p.setDevicePixelRatio(dpr)
    palettes = (('#737373','#242424'), ('#A0A0A0','#383838'),
                ('#656565','#202020'), ('#878787','#303030'))
    a, b = palettes[variant % 4]
    painter = QPainter(p)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0, QColor(a)); gradient.setColorAt(1, QColor(b))
    painter.fillRect(0, 0, size, size, gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor('#DEDEDE'))
    painter.drawEllipse(QRectF(size*.48, size*.15, size*.25, size*.25))
    painter.setBrush(QColor(a).darker(125))
    painter.drawEllipse(QRectF(-size*.35, size*.48, size*1.35, size))
    painter.setBrush(QColor(b))
    painter.drawEllipse(QRectF(size*.37, size*.63, size, size))
    painter.end()
    if mode != 'original':
        image=p.toImage().convertToFormat(QImage.Format.Format_RGB888)
        factor=1.26 if mode=='current' else 1.2
        ceiling=248 if mode=='current' else 242
        tint=QColor(PALETTES[palette]['accent' if mode=='pigment' else 'ink'])
        channels=[]
        for source in range(256):
            gray=max(8,min(ceiling,round(128+(source-128)*factor)))
            if mode in ('contrast','current','paper','pigment'):
                weight=(.22 if mode=='pigment' else .12)*(gray/248)
                channels.append(tuple(max(8,min(250,round(gray+(v-255)*weight)))
                                for v in (tint.red(),tint.green(),tint.blue())))
            else:channels.append((gray,gray,gray))
        lookup=[bytes(c[i] for c in channels) for i in range(3)]
        bits=image.bits();bits.setsize(image.sizeInBytes());buffer=memoryview(bits).cast('B')
        # Source drawings are grayscale. Row-wise byte translation preserves the
        # exact tonal map, honors RGB888 padding and avoids Python pixel loops.
        for y in range(image.height()):
            start=y*image.bytesPerLine();end=start+image.width()*3
            gray_row=bytes(buffer[start:end:3])
            for channel in range(3):
                buffer[start+channel:end:3]=gray_row.translate(lookup[channel])
        buffer.release()
        p=QPixmap.fromImage(image);p.setDevicePixelRatio(dpr)
    return p

artwork.cache_info = _artwork.cache_info
artwork.cache_clear = _artwork.cache_clear

def prime_artwork(dpr):
    # Prepare all normal renders before painting; no pixel processing in paint.
    for variant in range(4):
        for size in (40,52,120): artwork(variant,size,dpr,'contrast')
        for size in (40,52): artwork(variant,size,dpr,'current')

class TrackModel(QAbstractListModel):
    def __init__(self, count=50, parent=None):
        super().__init__(parent)
        self.count = count
        self.playing = 0
        self.unavailable = 6
        self.state = 'Default'

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.count

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < self.count:
            return None
        row = index.row()
        track = TRACKS[row % len(TRACKS)]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            status = ' — недоступен' if row == self.unavailable else ''
            return f'{track[0]} — {track[1]}, {track[2]}, {track[3]}{status}'
        if role == Qt.ItemDataRole.UserRole:
            return track
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        # Unavailable tracks remain keyboard discoverable, but fake play rejects them.
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def set_count(self, count):
        self.beginResetModel()
        self.count = int(count)
        self.endResetModel()

    def set_state(self, state):
        self.state = state
        old_unavailable = self.unavailable
        self.unavailable = 2 if state == 'Unavailable' else 6
        # State switches only affect these rows; avoid relayout of 50k entries.
        for row in sorted({old_unavailable, self.unavailable}):
            if 0 <= row < self.count:
                self.dataChanged.emit(self.index(row), self.index(row))

class TrackDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.sketch_enabled = True
        self.paint_count = 0
        self.current_artwork = False
        self.selected_material = None
        self.prepare_material(parent.devicePixelRatioF() if parent else 1.0)

    def prepare_material(self, dpr=1.0):
        self.selected_material = _tile(COLORS['selected'], round(dpr,3), 2, 'painted')

    def sizeHint(self, option, index):
        return QSize(600, 58)

    def paint(self, painter, option, index):
        self.paint_count += 1
        painter.save()
        r = QRectF(option.rect)
        model = index.model()
        unavailable = index.row() == model.unavailable
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hover:
            painter.fillRect(r, QColor(COLORS['surface' if hover and not selected else 'canvas']))
            if selected and self.sketch_enabled:
                painter.save(); painter.translate(r.topLeft())
                wash=sketch.geometry('wash',r.width(),r.height())
                painter.setClipPath(wash)
                painter.drawTiledPixmap(QRectF(0,0,r.width(),r.height()).toRect(), self.selected_material)
                painter.restore()
                # Opaque pigment edge, separate from bright keyboard brackets.
                painter.fillRect(QRectF(r.left()+2,r.top()+8,3,r.height()-16), QColor(COLORS['selected_border']))
            elif selected:
                painter.fillRect(r, QColor(COLORS['selected']))
        title, artist, album, duration = index.data(Qt.ItemDataRole.UserRole)
        x = r.left()
        dpr = painter.device().devicePixelRatioF()
        painter.drawPixmap(int(x+34), int(r.top()+9), artwork(index.row()%4, 40, dpr, 'current' if self.current_artwork and index.row()==model.playing else 'contrast'))
        if index.row() == model.playing:
            if self.sketch_enabled:
                sketch.draw_playing_marker(painter, QRectF(x+9, r.top()+18, 16, 22))
            else:
                painter.setPen(QColor(COLORS['playing']))
                painter.fillRect(QRectF(x+11, r.top()+23, 5, 12), QColor(COLORS['playing']))
        else:
            painter.setPen(QColor(COLORS['muted']))
            painter.drawText(QRectF(x+2, r.top(), 26, 58), Qt.AlignmentFlag.AlignCenter, str(index.row()+1))
        wide = r.width() > 760
        reserved = 290 if wide else 72
        text_width = max(40, r.width()-100-reserved)
        font = QFont(option.font); font.setPixelSize(13); font.setWeight(QFont.Weight.Bold if index.row()==model.playing else QFont.Weight.Medium)
        painter.setFont(font)
        painter.setPen(QColor(COLORS['muted' if unavailable else 'playing' if index.row()==model.playing else 'text']))
        text = title + (' · недоступен' if unavailable else '')
        painter.drawText(QRectF(x+88, r.top()+9, text_width, 22),
                         painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(text_width)))
        font.setPixelSize(12); font.setWeight(QFont.Weight.Normal); painter.setFont(font)
        painter.setPen(QColor(COLORS['muted' if unavailable else 'ink_secondary' if selected or index.row()==model.playing else 'secondary']))
        painter.drawText(QRectF(x+88, r.top()+31, text_width, 20),
                         painter.fontMetrics().elidedText(artist, Qt.TextElideMode.ElideRight, int(text_width)))
        if wide:
            painter.drawText(QRectF(r.right()-280, r.top()+17, 200, 24),
                             painter.fontMetrics().elidedText(album, Qt.TextElideMode.ElideRight, 200))
        painter.setPen(QColor(COLORS['muted']))
        painter.drawText(QRectF(r.right()-62, r.top()+17, 52, 24), duration)
        if selected and not (option.state & QStyle.StateFlag.State_HasFocus):
            painter.save(); painter.translate(x+2,r.top()+40); painter.rotate(-90)
            sketch.draw_ink_line(painter,QRectF(0,0,22,2),'ink_secondary'); painter.restore()
        if option.state & QStyle.StateFlag.State_HasFocus:
            sketch.draw_focus_brackets(painter, r.adjusted(2, 2, -3, -3))
        painter.restore()
