"""Small track presentation boundary: prepared artwork, logical pixels, no IO."""
from dataclasses import dataclass

from PyQt6.QtCore import QRect, QRectF, Qt, QPersistentModelIndex
from PyQt6.QtGui import QColor, QFont, QFontMetrics
from PyQt6.QtWidgets import QStyle

from .sketch import draw_path


@dataclass(frozen=True, slots=True)
class TrackPresentation:
    identity: str
    queue_occurrence: object
    title: str
    artist: str
    album: str
    duration_ms: int
    cover_ref: object | None
    status: str
    available: bool
    selected: bool
    playing: bool
    focused: bool
    hovered: bool


def queue_presentation(index, option):
    """Read existing authoritative state; never request DecorationRole in paint.

    Persistent index identifies a row occurrence even when the same metadata
    object appears twice. No durable track/occurrence IDs are invented here.
    """
    model = index.model()
    track = index.data(Qt.ItemDataRole.UserRole)
    state = option.state
    return TrackPresentation(
        identity=model.queue._track_key(track), queue_occurrence=QPersistentModelIndex(index),
        title=track.title, artist=track.artist, album=track.album,
        duration_ms=int(track.duration_s * 1000),
        cover_ref=model._decorations.get(track.cover_url),
        status=model._statuses.get(index.row(), ''),
        available=(model.queue._track_key(track) not in model.unavailable_keys and
                   index.row() not in model.queue._failed_indices),
        selected=bool(state & QStyle.StateFlag.State_Selected),
        playing=bool(model.accepted and model.playing and model.accepted_index == index.row()),
        focused=bool(state & QStyle.StateFlag.State_HasFocus),
        hovered=bool(state & QStyle.StateFlag.State_MouseOver),
    )


class TrackPainter:
    """Stateless painter shared by future list adapters; no models or managers."""

    @staticmethod
    def paint(painter, rect, track, theme, dpr, font):
        painter.save()
        try:
            painter.setClipRect(rect)
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            row = QRectF(rect).adjusted(2, 3, -2, -3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.selected_fill if track.selected else
                                    theme.hover_fill if track.hovered else theme.queue_surface))
            painter.drawRoundedRect(row, 5, 5)
            if track.selected:
                draw_path(painter, 'underline', QRectF(row.left()+2, row.bottom()-3, 28, 3),
                          color=theme.selected_edge, dpr=dpr)
            marker = QRectF(row.left()+4, row.center().y()-9, 10, 18)
            if track.playing:
                draw_path(painter, 'playing', marker, color=theme.playing_marker, dpr=dpr)
            artwork = QRect(int(row.left()+18), int(row.center().y()-22), 44, 44)
            if track.cover_ref is not None:
                # QIcon holds the model's already decoded cover; no lookup/fetch.
                track.cover_ref.paint(painter, artwork)
            else:
                painter.setBrush(QColor(theme.bg_elevated)); painter.drawRoundedRect(QRectF(artwork), 4, 4)
                draw_path(painter, 'separator', QRectF(artwork.left()+12, artwork.center().y(), 20, 3),
                          color=theme.ink_faint, dpr=dpr)
            text_left = artwork.right()+9
            right = int(row.right()-8)
            body_font = QFont(font)
            body_font.setBold(False)
            metrics = QFontMetrics(body_font)
            seconds = track.duration_ms // 1000
            duration = f'{seconds // 60}:{seconds % 60:02d}'
            duration_width = min(metrics.horizontalAdvance(duration), max(0, (right-text_left)//3))
            title_font = QFont(body_font); title_font.setBold(track.playing)
            painter.setFont(title_font)
            painter.setPen(QColor(theme.text_primary if track.available else theme.disabled_text))
            title_rect = QRect(text_left, rect.top()+7, max(0,right-text_left-duration_width-8), 20)
            title = QFontMetrics(title_font).elidedText(track.title, Qt.TextElideMode.ElideRight, title_rect.width())
            painter.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter, title)
            painter.setFont(body_font)
            painter.setPen(QColor(theme.text_secondary if track.available else theme.disabled_text))
            duration_rect = QRect(right-duration_width, rect.top()+7, duration_width, 20)
            painter.drawText(duration_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(duration, Qt.TextElideMode.ElideRight, duration_width))
            metadata = f'{track.artist} · {track.status}' if track.status else track.artist
            metadata_rect = QRect(text_left, rect.top()+29, max(0, right-text_left), 22)
            painter.drawText(metadata_rect, Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(metadata, Qt.TextElideMode.ElideRight, metadata_rect.width()))
            if track.focused:
                draw_path(painter, 'brackets', row.adjusted(1, 1, -1, -1), color=theme.focus_ink, dpr=dpr)
        finally:
            painter.restore()

    @staticmethod
    def paint_cell(painter, rect, track, theme, dpr, font, text, *, title_column=False, metrics=None):
        """Table/group rendering using the same states without changing columns."""
        painter.save()
        try:
            painter.setClipRect(rect)
            painter.fillRect(rect, QColor(theme.selected_fill if track.selected else
                                          theme.hover_fill if track.hovered else theme.bg_surface))
            content = QRect(rect).adjusted(8, 0, -8, 0)
            if title_column:
                if track.selected:
                    draw_path(painter, 'underline', QRectF(rect.left()+3, rect.bottom()-3, 24, 3),
                              color=theme.selected_edge, dpr=dpr)
                if track.playing:
                    draw_path(painter, 'playing', QRectF(content.left(), rect.center().y()-9, 10, 18),
                              color=theme.playing_marker, dpr=dpr)
                    content.adjust(16, 0, 0, 0)
                if track.cover_ref is not None:
                    artwork = QRect(content.left(), rect.center().y()-18, 36, 36)
                    track.cover_ref.paint(painter, artwork)
                    content.adjust(42, 0, 0, 0)
            text_font = font
            metrics = metrics or QFontMetrics(font)
            if font.bold() != (title_column and track.playing):
                text_font = QFont(font)
                text_font.setBold(title_column and track.playing)
                metrics = QFontMetrics(text_font)
            painter.setFont(text_font)
            painter.setPen(QColor(theme.disabled_text if not track.available else
                                  theme.text_primary if title_column else theme.text_secondary))
            painter.drawText(content, Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0,content.width())))
            if track.focused:
                draw_path(painter, 'brackets', QRectF(rect).adjusted(1, 1, -1, -1), color=theme.focus_ink, dpr=dpr)
        finally:
            painter.restore()
