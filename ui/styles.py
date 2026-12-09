"""QSS styles and themes for LitePlayer UI."""

from __future__ import annotations

from pathlib import Path


def get_default_stylesheet() -> str:
    """Get the default QSS stylesheet for the application."""
    return """
/* Dark Premium UI — LitePlayer */

QMainWindow {
    background-color: #121212;
}

QWidget {
    color: #E0E0E0;
    font-family: "Segoe UI", -apple-system, sans-serif;
    font-size: 13px;
    background-color: transparent;
}

QLineEdit {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 12px;
    padding: 12px 16px;
    color: #E0E0E0;
    font-size: 14px;
    selection-background-color: #7C4DFF;
}

QLineEdit:focus {
    border: 1px solid #7C4DFF;
}

QFrame[card="true"],
QFrame[nowPlayingCard="true"] {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 16px;
}

QLabel[cover="true"] {
    background-color: #1A1A1A;
    border: 1px solid #2A2A2A;
    border-radius: 16px;
}

QLabel[cover="true"]:hover {
    border-color: #3A3A3A;
}

QLabel[secondary="true"] {
    color: #A0A0A0;
    font-size: 13px;
}

QLabel[time="true"] {
    color: #A0A0A0;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 11px;
    background: transparent;
    border: none;
    min-width: 42px;
}

QLabel {
    background: transparent;
    border: none;
}

QPushButton[playButton="true"] {
    background-color: #7C4DFF;
    color: #ffffff;
    border: none;
    border-radius: 24px;
    font-weight: 700;
    font-size: 16px;
    padding: 0;
}

QPushButton[playButton="true"]:hover {
    background-color: #8E66FF;
}

QPushButton[playButton="true"]:pressed {
    background-color: #6A3DE6;
}

QPushButton[control="true"] {
    background-color: transparent;
    color: #E0E0E0;
    border: none;
    border-radius: 18px;
    padding: 8px 12px;
    font-size: 16px;
    min-width: 36px;
    min-height: 36px;
}

QPushButton[control="true"]:hover {
    background-color: #282828;
    color: #ffffff;
}

QPushButton[control="true"]:checked {
    color: #7C4DFF;
    background-color: rgba(124, 77, 255, 0.16);
}

QSlider::groove:horizontal {
    height: 3px;
    background: #2A2A2A;
    border-radius: 2px;
}

QSlider::sub-page:horizontal {
    background: #7C4DFF;
    border-radius: 2px;
}

QSlider::handle:horizontal {
    background: transparent;
    border: none;
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 6px;
}

QSlider::handle:horizontal:hover {
    background: #ffffff;
}

QSlider[timeSlider="true"]::groove:horizontal {
    height: 3px;
    background: #2A2A2A;
    border: none;
    border-radius: 2px;
}

QSlider[timeSlider="true"]::sub-page:horizontal {
    background: #7C4DFF;
    border-radius: 2px;
}

QSlider[timeSlider="true"]:hover::groove:horizontal {
    height: 5px;
}

QSlider[timeSlider="true"]:hover::sub-page:horizontal {
    background: #9B74FF;
}

QSlider[timeSlider="true"]::handle:horizontal {
    background: transparent;
    width: 10px;
    height: 10px;
    margin: -4px 0;
    border-radius: 5px;
}

QSlider[timeSlider="true"]:hover::handle:horizontal {
    background: #ffffff;
}

QSlider[volume="true"] {
    min-width: 90px;
}

QSlider[volume="true"]::sub-page:horizontal {
    background: #7C4DFF;
}

QPlainTextEdit,
QPlainTextEdit[log="true"] {
    background-color: #121212;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
    color: #6E6E6E;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 11px;
    padding: 8px;
}

QListWidget[playlist="true"],
QListWidget[songsList="true"],
QListWidget[artistTracks="true"] {
    background-color: #121212;
    border: none;
    border-radius: 10px;
    color: #E0E0E0;
    padding: 4px;
    outline: none;
}

QListWidget::item {
    padding: 6px 8px;
    border-radius: 6px;
    margin: 2px 0;
}

QListWidget[songsList="true"]::item,
QListWidget[artistTracks="true"]::item {
    padding: 4px;
    border-radius: 6px;
    margin: 3px 0;
    background-color: transparent;
}

QListWidget[songsList="true"]::item:selected,
QListWidget[artistTracks="true"]::item:selected,
QListWidget[playlist="true"]::item:selected {
    background-color: rgba(124, 77, 255, 0.22);
    color: #E0E0E0;
}

QListWidget[songsList="true"]::item:hover,
QListWidget[artistTracks="true"]::item:hover,
QListWidget[playlist="true"]::item:hover {
    background-color: #282828;
}

QWidget[searchResults="true"] {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 12px;
}

QLabel[sectionHeader="true"] {
    color: #E0E0E0;
    font-size: 15px;
    font-weight: 700;
    background: transparent;
    border: none;
}

QFrame[topResultCard="true"] {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 12px;
}

QLabel[trackTitle="true"] {
    color: #E0E0E0;
    font-size: 14px;
    font-weight: 600;
    background: transparent;
    border: none;
}

QLabel[nowTitle="true"] {
    color: #ffffff;
    font-size: 28px;
    font-weight: 800;
    background: transparent;
    border: none;
}

QLabel[nowArtist="true"] {
    color: #B0B0B0;
    font-size: 16px;
    background: transparent;
    border: none;
}

QLabel[trackArtist="true"],
QLabel[songArtist="true"] {
    color: #A0A0A0;
    font-size: 12px;
    background: transparent;
    border: none;
}

QLabel[trackDuration="true"],
QLabel[songDuration="true"] {
    color: #8A8A8A;
    font-size: 12px;
    background: transparent;
    border: none;
}

QLabel[miniCover="true"] {
    background-color: #1A1A1A;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
    font-size: 18px;
}

QLabel[miniCover="true"]:hover {
    border-color: #3A3A3A;
}

QLabel[songTitle="true"] {
    color: #E0E0E0;
    font-size: 13px;
    font-weight: 500;
    background: transparent;
    border: none;
}

QWidget[artistView="true"],
QWidget[artistProfileView="true"] {
    background-color: #121212;
    border: none;
    border-radius: 12px;
}

QFrame[artistHeader="true"] {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 14px;
}

QLabel[artistAvatar="true"] {
    background-color: #1A1A1A;
    border: 2px solid #2A2A2A;
    border-radius: 60px;
}

QLabel[artistName="true"] {
    color: #ffffff;
    font-size: 22px;
    font-weight: 800;
    background: transparent;
    border: none;
}

QPushButton[playAllButton="true"] {
    background-color: #7C4DFF;
    color: #ffffff;
    border: none;
    border-radius: 20px;
    font-weight: 700;
    font-size: 13px;
    padding: 8px 20px;
}

QPushButton[playAllButton="true"]:hover {
    background-color: #8E66FF;
}

QPushButton[artistButton="true"] {
    background-color: #282828;
    color: #E0E0E0;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
    font-size: 12px;
    padding: 4px 12px;
}

QPushButton[artistButton="true"]:hover {
    background-color: #333333;
    border: 1px solid #7C4DFF;
}

QLabel[trackNumber="true"] {
    color: #8A8A8A;
    font-size: 14px;
    font-weight: 700;
    background: transparent;
    border: none;
}

QLabel[trackCover="true"] {
    background-color: #1A1A1A;
    border: 1px solid #2A2A2A;
    border-radius: 6px;
    font-size: 16px;
}

QLabel[trackCover="true"]:hover {
    border-color: #3A3A3A;
}

QLabel[artistDesc="true"] {
    color: #A0A0A0;
    font-size: 13px;
    background: transparent;
    border: none;
}

QScrollArea[scrollArea="true"] {
    border: none;
    background: transparent;
}

QScrollArea[scrollArea="true"] > QWidget > QWidget {
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 4px 0;
}

QScrollBar::handle:vertical {
    background: #2A2A2A;
    border-radius: 4px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: #7C4DFF;
}

/* More subtle scrollbar for lyrics area */
QScrollArea[lyricsScroll="true"] QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 0;
}

QScrollArea[lyricsScroll="true"] QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 0.2);
    border-radius: 3px;
    min-height: 20px;
}

QScrollArea[lyricsScroll="true"] QScrollBar::handle:vertical:hover {
    background: rgba(255, 255, 255, 0.4);
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    height: 0;
    background: none;
}

QScrollBar:horizontal {
    background: transparent;
    height: 8px;
}

QScrollBar::handle:horizontal {
    background: #2A2A2A;
    border-radius: 4px;
}

QFrame[albumCard="true"] {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 10px;
}

QFrame[albumCard="true"]:hover {
    background-color: #282828;
    border: 1px solid #7C4DFF;
}

QLabel[albumCover="true"] {
    background-color: #1A1A1A;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
}

QLabel[albumTitle="true"] {
    color: #E0E0E0;
    font-size: 12px;
    font-weight: 500;
    background: transparent;
    border: none;
}

QLabel[albumYear="true"] {
    color: #8A8A8A;
    font-size: 11px;
    background: transparent;
    border: none;
}

QFrame[sidebar="true"],
QWidget[sidebar="true"] {
    background-color: #181818;
    border-right: 1px solid #2A2A2A;
}

QPushButton[navButton="true"] {
    background-color: transparent;
    border: none;
    border-radius: 12px;
    font-size: 22px;
    padding: 12px;
    color: #8A8A8A;
}

QPushButton[navButton="true"]:hover {
    background-color: #282828;
    color: #ffffff;
}

QPushButton[navButton="true"]:checked,
QPushButton[navButton="true"]:checked:hover {
    background-color: rgba(124, 77, 255, 0.22);
    color: #ffffff;
    border: 1px solid #7C4DFF;
}

QPushButton[navButton="true"]:pressed {
    background-color: #333333;
}

QFrame[queuePanel="true"],
QWidget[queuePanel="true"] {
    background-color: #181818;
    border-left: 1px solid #2A2A2A;
}

QListWidget[queueList="true"], QListView[queueList="true"] {
    background-color: transparent;
    border: none;
    outline: none;
    padding: 2px;
}

QListWidget[queueList="true"]::item, QListView[queueList="true"]::item {
    background-color: #121212;
    border: 1px solid #2A2A2A;
    border-radius: 6px;
    padding: 6px;
    margin: 4px 0;
    color: #E0E0E0;
}

QListWidget[queueList="true"]::item:hover, QListView[queueList="true"]::item:hover {
    background-color: #282828;
}

QListWidget[queueList="true"]::item:selected, QListView[queueList="true"]::item:selected {
    background-color: rgba(124, 77, 255, 0.2);
    border: 1px solid #7C4DFF;
    color: #E0E0E0;
}

QPushButton[smallButton="true"] {
    background-color: #121212;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
    padding: 4px 12px;
    color: #E0E0E0;
    font-size: 11px;
}

QPushButton[smallButton="true"]:hover {
    background-color: #282828;
    border-color: #7C4DFF;
}

QPushButton[smallButton="true"]:checked {
    background-color: rgba(124, 77, 255, 0.2);
    border-color: #7C4DFF;
    color: #ffffff;
}

QFrame[bottomBar="true"],
QWidget[bottomBar="true"] {
    background-color: #181818;
    border-top: 1px solid #2A2A2A;
}

QLabel[barTitle="true"] {
    color: #ffffff;
    font-size: 13px;
    font-weight: 700;
    background: transparent;
    border: none;
}

QLabel[barArtist="true"] {
    color: #A0A0A0;
    font-size: 11px;
    background: transparent;
    border: none;
}

QWidget[trackItem="true"] {
    background-color: transparent;
    border-radius: 6px;
}

QWidget[trackItem="true"][playing="true"] {
    background-color: rgba(124, 77, 255, 0.12);
}

QLabel[playIcon="true"] {
    color: #8A8A8A;
    font-size: 14px;
    background: transparent;
    border: none;
}

QWidget[trackItem="true"][playing="true"] QLabel[playIcon="true"] {
    color: #7C4DFF;
}

QLabel[trackAlbum="true"] {
    color: #6E6E6E;
    font-size: 11px;
    background: transparent;
    border: none;
}

QPushButton[trackFav="true"],
QPushButton[muteButton="true"] {
    background-color: transparent;
    border: none;
    border-radius: 6px;
    font-size: 14px;
    padding: 0;
    color: #E0E0E0;
}

QPushButton[trackFav="true"]:hover,
QPushButton[muteButton="true"]:hover {
    background-color: #282828;
}

QMenu {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
    color: #E0E0E0;
    padding: 6px;
}

QMenu::item {
    padding: 6px 16px;
    border-radius: 6px;
}

QMenu::item:selected {
    background-color: #282828;
}

/* Lyrics View Styles - Spotify-like */
QWidget[lyricsView="true"] {
    background-color: #121212;
}

QScrollArea[lyricsScroll="true"] {
    border: none;
    background: transparent;
}

QScrollArea[lyricsScroll="true"] > QWidget > QWidget {
    background: transparent;
}

/* Plain text lyrics */
QLabel[lyricsContent="true"] {
    color: #E0E0E0;
    font-size: 15px;
    padding: 20px;
    background: transparent;
    border: none;
}

/* Synced lyrics lines - inactive state */
QLabel[lyricsLine="true"] {
    color: #555555;
    font-size: 12pt;
    padding: 8px 16px;
    background: transparent;
    border: none;
    border-radius: 8px;
}

QLabel[lyricsLine="true"]:hover {
    color: #888888;
    background-color: rgba(255, 255, 255, 0.05);
}

/* Synced lyrics lines - active state (current line) */
QLabel[lyricsLine="true"][currentLyricsLine="true"] {
    color: #FFFFFF;
    font-size: 14pt;
    font-weight: 700;
    padding: 12px 16px;
    background: transparent;
    border: none;
    border-radius: 8px;
}

/* Purple accent for active line (optional alternative) */
QLabel[lyricsLine="true"][currentLyricsLine="true"]:hover {
    color: #A855F7;
    background-color: rgba(168, 85, 247, 0.1);
}

/* Equalizer Dialog Styles */
QWidget[equalizerDialog="true"] {
    background-color: #121212;
}

QLabel[eqLabel="true"] {
    color: #E0E0E0;
    font-size: 12px;
    font-weight: 600;
    background: transparent;
    border: none;
}

QLabel[eqValue="true"] {
    color: #7C4DFF;
    font-size: 11px;
    font-weight: 700;
    background: transparent;
    border: none;
}

QSlider[eqSlider="true"]::groove:vertical {
    width: 3px;
    background: #2A2A2A;
    border-radius: 2px;
}

QSlider[eqSlider="true"]::sub-page:vertical {
    background: #7C4DFF;
    border-radius: 2px;
}

QSlider[eqSlider="true"]::handle:vertical {
    background: transparent;
    border: none;
    height: 12px;
    width: 12px;
    margin: 0 -5px;
    border-radius: 6px;
}

QSlider[eqSlider="true"]::handle:vertical:hover {
    background: #ffffff;
}

QComboBox[eqCombo="true"] {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
    padding: 6px 12px;
    color: #E0E0E0;
    min-width: 120px;
}

QComboBox[eqCombo="true"]:hover {
    border: 1px solid #7C4DFF;
}

QComboBox[eqCombo="true"]::drop-down {
    border: none;
}

QComboBox[eqCombo="true"]::down-arrow {
    image: none;
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    border-top: 5px solid #7C4DFF;
}

QComboBox[eqCombo="true"] QAbstractItemView {
    background-color: #181818;
    border: 1px solid #2A2A2A;
    border-radius: 8px;
    color: #E0E0E0;
    selection-background-color: rgba(124, 77, 255, 0.2);
}
"""


def apply_stylesheet(widget, style_path: Path | None = None) -> None:
    """Apply stylesheet to a widget from file or use default."""
    if style_path and style_path.exists():
        try:
            with open(style_path, encoding="utf-8") as f:
                widget.setStyleSheet(f.read())
        except Exception:
            widget.setStyleSheet(get_default_stylesheet())
    else:
        widget.setStyleSheet(get_default_stylesheet())
