"""Presentation of existing status strings; no requests, retries or state ownership."""
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QLabel


class StateBlock(QLabel):
    def __init__(self, text='', parent=None):
        super().__init__(text, parent)
        self.setProperty('appearanceState', True)
        self.setIndent(22)
        self._theme = None
        self.kind = 'IDLE'
        self.setText(text)

    def setText(self, text):
        super().setText(text)
        normalized = text.casefold()
        self.kind = ('ERROR' if any(x in normalized for x in ('не удалось', 'ошибка')) else
                     'LOADING' if any(x in normalized for x in ('загрузка', 'сканирование', 'обновление', 'поиск…')) else
                     'EMPTY' if any(x in normalized for x in ('пуст', 'ничего не найдено', 'нет папок')) else
                     'UNAVAILABLE' if any(x in normalized for x in ('недоступ', 'нет доступа', 'файл отсутствует')) else 'IDLE')
        self.set_kind(self.kind)

    def set_kind(self, kind):
        self.kind = kind
        self.setAccessibleDescription(kind)
        if self._theme is not None:
            self.apply_theme(self._theme)

    def apply_theme(self, theme):
        self._theme = theme
        color = theme.error_text if self.kind == 'ERROR' else theme.text_secondary
        style = f'QLabel[appearanceState="true"] {{ color: {color}; background: transparent; }}'
        if self.styleSheet() != style:
            self.setStyleSheet(style)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._theme is None or not self.text():
            return
        painter = QPainter(self)
        painter.setPen(QColor(self._theme.error_text if self.kind == 'ERROR' else
                              self._theme.warning_text if self.kind == 'UNAVAILABLE' else self._theme.ink_secondary))
        painter.drawText(QRect(1, 0, 16, self.height()), Qt.AlignmentFlag.AlignCenter,
                         '!' if self.kind in ('ERROR', 'UNAVAILABLE') else '…' if self.kind == 'LOADING' else '○')
        painter.end()
