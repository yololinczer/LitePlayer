"""UI modules for the application."""

from ui.player_bar import PlayerBar
from ui.widgets import (
    AlbumArtLabel,
    ImageLoader,
    SearchResultsWidget,
    TrackItemWidget,
    apply_cover,
    clean_track_metadata,
    safe_scaled_pixmap,
)

__all__ = [
    "PlayerBar",
    "AlbumArtLabel",
    "ImageLoader",
    "SearchResultsWidget",
    "TrackItemWidget",
    "apply_cover",
    "clean_track_metadata",
    "safe_scaled_pixmap",
]
