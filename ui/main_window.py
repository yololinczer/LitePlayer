"""Main window for LitePlayer application."""

from __future__ import annotations

import json
import hashlib
import importlib.metadata
import math
import logging
import os
import platform
import random
import re
import sys
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from uuid import uuid4, UUID
from core.canonical_tracks import ProviderIdentity
from core.gapless import (FactualSuccessorSnapshot, GaplessAuthorityError, TransitionOwner,
                          product_transition, queue_mutation)
from core.durable_sources import (
    StablePersistentSource, canonical_uuid, decode_identity, durable_track_data,
    safe_recovery_snapshot,
)
from pathlib import Path
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from core.playback_orchestration import PlaybackSourceContext
from urllib.parse import urlparse, unquote
from utils.paths import config_path as user_config_path
from utils.config import update_config_file

logger = logging.getLogger(__name__)

_RECOVERY_REARM_PROGRESS_MS = 20_000
_RECOVERY_CIRCUIT_WINDOW_S = 300.0
_RECOVERY_CIRCUIT_MAX_EPISODES = 3
_RECOVERY_FAILED_URL_LIMIT = 8

from PyQt6.QtCore import (
    QCoreApplication,
    QEvent,
    QEventLoop,
    QObject,
    QSettings,
    QSignalBlocker,
    QStringListModel,
    QUrl,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QColor, QCursor, QDesktopServices, QKeySequence, QPainter, QPainterPath, QPixmap, QShortcut
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PyQt6.QtWidgets import (
    QApplication,
    QAbstractButton,
    QAbstractSlider,
    QAbstractSpinBox,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDial,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QInputDialog,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QTabBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from audio import AudioEngine, STATE_PLAYING, STATE_PAUSED, STATE_STOPPED
from audio.engine import STATE_BUFFERING
from audio.equalizer import EqualizerManager
from core.cache import (
    ArtistProfile,
    StreamCache,
    StreamInfo,
    YTMusicAlbum,
    YTMusicTrack,
)
from core.database import DatabaseManager
from core.recommendations import PlayStatsStore, RecommendationEngine, RecommendationService
from ui.recommendations_widget import RecommendationsWidget
from ui.queue_view import QueueModel, QueueView, QueueScreen
from core.local_library import LibraryStore
from services.library_service import LibraryService, backend_extensions
from ui.library_view import LibraryView
from ui.appearance.states import StateBlock
import sqlite3
from integrations import DiscordRPC, LyricsManager, GlobalHotkeys
from integrations.playlist_manager import PlaylistManager as UserPlaylistManager
from integrations.search_integration import SearchCategorizer, convert_to_spotify_format, fetch_album_tracks, fetch_artist_details
from services.streamer import Streamer
from ui.player_bar import PlayerBar
from ui.appearance import ThemeManager, ThemeMode
from ui.appearance.shell import CanvasSurface, NavigationButton, Wordmark, build_shell_stylesheet
from ui.appearance.texture import CanvasMaterial
from ui.widgets import (
    AlbumArtLabel,
    ImageLoader,
    SearchResultsWidget,
    TrackItemWidget,
    apply_cover,
    beautify_cached_display_name,
    clean_track_metadata,
    safe_scaled_pixmap,
    _start_download_thread,
    _stop_download_threads,
)
from ui.lyrics_widget import LyricsWidget
from ui.equalizer_widget import EqualizerWidget
from ui.playlist_widget import PlaylistListWidget, PlaylistPage
from ui.spotify_search_widget import SpotifySearchWidget
from ui.album_view import AlbumViewWidget, AlbumInfo
from ui.artist_view import ArtistViewWidget

# Import streamer functions for cache metadata access
from services.streamer import _get_track_metadata
from ui.styles import get_default_stylesheet

REPEAT_OFF = 0
REPEAT_ALL = 1
REPEAT_ONE = 2


def _fmt_ms(ms: int) -> str:
    s = max(0, ms) // 1000
    return f"{s // 60:02d}:{s % 60:02d}"


def _playback_failure_message(detail: str, *, local_missing: bool = False,
                              backend: bool = False) -> tuple[str, str]:
    """Small user vocabulary; raw provider/backend text never reaches the bar."""
    code = (detail or "").casefold()
    if local_missing or "локальный файл не найден" in code or "filenotfounderror" in code:
        return "LOCAL_FILE_MISSING", "Файл не найден"
    if any(token in code for token in ("timeout", "connectionerror", "networkerror", "http 429",
                                      "http error 429", "httperror 429", "http 5", "http error 5",
                                      "httperror 5")):
        return "NETWORK", "Проблема с подключением"
    if any(token in code for token in ("http 403", "http 404", "http error 403", "http error 404",
                                      "httperror 403", "httperror 404", "источник недоступен",
                                      "нет доступного источника", "downloaderror")):
        return "SOURCE_UNAVAILABLE", "Источник недоступен"
    if backend or any(token in code for token in ("codec", "invalid media", "decoder", "resourceerror")):
        return "PLAYBACK", "Не удалось воспроизвести этот источник"
    return "UNKNOWN", "Не удалось воспроизвести трек"


@dataclass
class TrackMetadata:
    """Full track metadata for queue storage."""
    title: str
    artist: str
    cover_url: str
    stream_url: str
    video_id: str
    duration_s: float = 0.0
    webpage_url: str = ""
    track_id: str = ""
    album: str = ""
    source_context: PlaybackSourceContext | None = None  # Immutable runtime snapshot; never serialized.
    artist_browse_id: str = ""
    album_browse_id: str = ""
    queue_entry_id: str = field(default_factory=lambda: str(uuid4()))
    canonical_id: str | None = None
    original_source_identity: ProviderIdentity | None = None
    selected_source_identity: ProviderIdentity | None = None
    metadata_authority: str = 'original_selection'
    persistent_source: StablePersistentSource | None = None
    requires_resolution: bool = False

    def __post_init__(self):
        self.queue_entry_id = str(UUID(self.queue_entry_id))
        self.canonical_id = canonical_uuid(self.canonical_id)
        if self.original_source_identity is None:
            from core.canonical_tracks import Provider
            origin = getattr(self.source_context, 'identity', None)
            key = self.track_id
            video = key[8:] if key.startswith('youtube:') else self.video_id
            if isinstance(origin, ProviderIdentity):
                self.original_source_identity = origin
            elif video and not any(c in video for c in '/:?#'):
                self.original_source_identity = ProviderIdentity(Provider.YOUTUBE, video)
            elif self.stream_url and Path(self.stream_url).is_absolute():
                self.original_source_identity = ProviderIdentity(Provider.LOCAL, os.path.normpath(self.stream_url))
            elif self.stream_url.startswith(('https://', 'http://')):
                from utils.track_identity import track_id
                source_key = track_id({'stream_url': self.stream_url})
                if source_key.startswith('youtube:'):
                    self.original_source_identity = ProviderIdentity(Provider.YOUTUBE, source_key[8:])


@dataclass(frozen=True, slots=True)
class _NavigationEntry:
    """A bounded, widget-free snapshot of one visited page."""
    page: str
    entity: str = ""
    payload: tuple[tuple[str, object], ...] = ()
    scroll: int = 0
    tab: str = ""
    selection: int = -1


@dataclass
class _RemoteRecovery:
    recovery_id: int
    episode_number: int
    request_id: int
    engine_generation: int
    query: str
    queue_entry: TrackMetadata | None
    playing_key: str | None
    position_ms: int
    observed_at: float
    detected_at: float
    provider: str
    source_identity: str
    failed_fingerprint: str
    backend: str = "unknown"
    resolve_started_ns: int = 0
    state: str = "refreshing"
    replacement_generation: int = 0
    seek_issued_at: float = 0.0
    stable_progress_ms: int = 0
    stable_last_position_ms: int = 0
    stable_last_observed_at: float = 0.0

class PlaylistManager(QObject):
    """Manages playlist queue and favorites."""

    playlist_changed = pyqtSignal()
    favorites_changed = pyqtSignal()
    current_changed = pyqtSignal(int)
    # Emitted with (index, was_duplicate) when add_track() is called.
    track_added = pyqtSignal(int, bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._items: list[TrackMetadata] = []
        self._current_index = -1
        self._favorites: list[StreamInfo] = []
        self._shuffle_order: list[int] = []
        self._shuffle_signature = None
        self._shuffle_cursor = -1
        self._navigation_target = None
        self._priority_next = []
        self._failed_indices = set()
        self._detached_next = None
        self._detached_previous = None
        self._explicit_selection = False
        self._detached_selection = False
        self._mutation_revision = 0
        self._authority_domain = str(uuid4())
        self._authority_revision = 0
        self._authority_depth = 0
        self._successor_gate = None
        self._successor_shuffle = False
        self._successor_repeat = REPEAT_OFF

    @queue_mutation
    def set_traversal_policy(self, *, shuffle, repeat):
        self._successor_shuffle, self._successor_repeat = bool(shuffle), int(repeat)

    def snapshot_factual_successor(self):
        """Atomic on the queue's GUI owner; does not materialize a shuffle cycle."""
        current = self.get_current()
        if current is None or self._successor_repeat == REPEAT_ONE:
            return None
        index = self.peek_next_index(shuffle=self._successor_shuffle, repeat=self._successor_repeat)
        if index is None:
            return None
        return FactualSuccessorSnapshot(self._authority_domain, current.queue_entry_id,
            self._items[index].queue_entry_id, self._mutation_revision,
            self._authority_revision, self._authority_revision, self._authority_revision,
            self._authority_revision, self._successor_shuffle, self._successor_repeat)

    def adopt_successor(self, authority, commit=None):
        """CAS against the exact snapshot. Caller holds the product transaction."""
        gate = self._successor_gate
        if (gate is None or not gate.in_transaction or gate.authority != authority
                or commit is None or commit.state != 'Committed'
                or commit.authority_id != authority.authority_id
                or commit.handoff_plan_id != authority.handoff_plan_id
                or commit.prepared_source_id != authority.prepared_source_id):
            raise GaplessAuthorityError('NativeSuccessorCommitRequired')
        if self.snapshot_factual_successor() != authority.queue:
            raise GaplessAuthorityError('SuccessorQueueAuthorityChanged')
        index = self.adjacent_index(1, shuffle=authority.queue.shuffle,
                                    repeat=authority.queue.repeat, automatic=True)
        if index is None or self._items[index].queue_entry_id != authority.queue.to_queue_entry_id:
            raise GaplessAuthorityError('SuccessorTraversalChanged')
        return self.play_at_index(index)

    @queue_mutation
    def reset_shuffle(self) -> None:
        self._shuffle_order = []
        self._shuffle_signature = None
        self._shuffle_cursor = -1
        self._navigation_target = None

    def _ensure_shuffle(self) -> None:
        signature = tuple(self._track_key(item) for item in self._items)
        if self._shuffle_signature == signature and self._shuffle_order:
            return
        if self._successor_gate is not None and self._successor_gate.holds_authority:
            raise GaplessAuthorityError('ShuffleMaterializationRequiresRevocation')
        self._authority_revision += 1
        current = self._current_index
        self._shuffle_order = [i for i in range(len(self._items)) if i != current]
        random.shuffle(self._shuffle_order)
        if current >= 0:
            self._shuffle_order.insert(0, current)
        self._shuffle_cursor = 0 if current >= 0 else -1
        self._shuffle_signature = signature
        self._prioritize_shuffle()

    def _prioritize_shuffle(self) -> None:
        if not self._shuffle_order:
            return
        # Preserve the actual traversal prefix, including deliberate manual replays.
        boundary = self._shuffle_cursor + 1
        history = self._shuffle_order[:boundary]
        remaining = [i for i in self._shuffle_order[boundary:] if i not in self._priority_next]
        self._shuffle_order = history + self._priority_next + remaining
        # Bound explicitly repeated history within a cycle; normal cycles retain all 1000 rows.
        if len(history) > 1000:
            excess = len(history) - 1000
            self._shuffle_order = self._shuffle_order[excess:]
            self._shuffle_cursor -= excess

    def traversal(self, *, shuffle: bool) -> dict:
        if shuffle and self._items:
            self._ensure_shuffle()
            boundary = self._shuffle_cursor + 1
            past = self._shuffle_order[:max(0, boundary - (self._current_index >= 0))]
            upcoming = self._shuffle_order[boundary:]
        else:
            current = self._current_index
            boundary = current + 1 if current >= 0 else (
                self._detached_next if self._detached_next is not None else len(self._items) if self._detached_selection else 0)
            past = list(range(max(0, current))) if current >= 0 else list(range(boundary))
            upcoming = list(range(boundary, len(self._items)))
        upcoming = self._priority_next + [i for i in upcoming if i not in self._priority_next]
        return {"past": list(past), "current": self._current_index,
                "upcoming": [i for i in upcoming if i not in self._failed_indices],
                "failed": tuple(self._failed_indices)}

    def adjacent_index(self, direction: int, *, shuffle: bool, repeat: int, automatic: bool = False) -> int | None:
        if not self._items:
            return None
        if direction > 0 and self._priority_next:
            index = self._priority_next[0]
            if shuffle:
                self._ensure_shuffle()
                self._navigation_target = (index, self._shuffle_cursor + 1)
            return index
        current = self._current_index
        if automatic and repeat == REPEAT_ONE and current >= 0:
            return current
        if not shuffle:
            if current < 0:
                index = self._detached_next if direction > 0 else self._detached_previous
                if index is None:
                    if self._detached_selection and repeat != REPEAT_ALL:
                        return None
                    index = 0 if direction > 0 else -1
            else:
                index = current + direction
            for _ in range(len(self._items)):
                if not 0 <= index < len(self._items):
                    if repeat != REPEAT_ALL:
                        return None
                    index %= len(self._items)
                if index not in self._failed_indices:
                    return index
                index += direction
            return None
        self._ensure_shuffle()
        target = self._shuffle_cursor + direction if current >= 0 or direction > 0 else self._shuffle_cursor
        if len(self._items) == 1 and current >= 0:
            return 0 if repeat == REPEAT_ALL and 0 not in self._failed_indices else None
        for _ in range(len(self._shuffle_order)):
            if not 0 <= target < len(self._shuffle_order):
                break
            index = self._shuffle_order[target]
            if index not in self._failed_indices:
                self._navigation_target = (index, target)
                return index
            target += direction
        if direction > 0 and repeat == REPEAT_ALL:
            self.reset_shuffle()
            self._ensure_shuffle()
            # Same boundary rule as Phase 3: no immediate repetition in multi-row queues.
            if len(self._items) == 1:
                return current if current not in self._failed_indices else None
            return self.adjacent_index(direction, shuffle=True, repeat=REPEAT_OFF)
        return None

    def peek_next_index(self, *, shuffle: bool, repeat: int) -> int | None:
        """Read the authoritative navigation rule without committing a target.

        A new random shuffle cycle is not selected speculatively. Until that
        order is materialized, prefetch abstains instead of changing history/RNG.
        """
        if not shuffle:
            return self.adjacent_index(1, shuffle=False, repeat=repeat, automatic=True)
        if self._priority_next:
            return self._priority_next[0]
        if repeat == REPEAT_ONE and self._current_index >= 0:
            return self._current_index
        signature = tuple(self._track_key(item) for item in self._items)
        if signature != self._shuffle_signature or not self._shuffle_order:
            return None
        previous_target = self._navigation_target
        try:
            # OFF prevents generating a new random cycle on this read-only path.
            effective_repeat = repeat if len(self._items) == 1 else REPEAT_OFF
            return self.adjacent_index(1, shuffle=True, repeat=effective_repeat, automatic=True)
        finally:
            self._navigation_target = previous_target

    @queue_mutation
    def _commit(self, entries: list, *, notify: bool = True) -> None:
        old_current = self._current_index
        old_order = self._shuffle_order
        old_cursor = self._shuffle_cursor
        mapping = {old: new for new, (old, _track) in enumerate(entries) if old is not None}
        if old_current >= 0 and old_current not in mapping:
            self._detached_selection = True
            if old_order:
                ahead = old_order[old_cursor + 1:]
                behind = old_order[:old_cursor]
                next_old = next((i for i in self._priority_next + ahead if i in mapping), None)
                previous_old = next((i for i in reversed(behind) if i in mapping), None)
            else:
                next_old = next((i for i in range(old_current + 1, len(self._items)) if i in mapping), None)
                previous_old = next((i for i in range(old_current - 1, -1, -1) if i in mapping), None)
            self._detached_next = mapping.get(next_old)
            self._detached_previous = mapping.get(previous_old)
        else:
            if old_current < 0 and self._detached_selection:
                future = range(self._detached_next, len(self._items)) if self._detached_next is not None else []
                candidates = [mapping[i] for i in future if i in mapping]
                candidates.extend(i for i, (old, _track) in enumerate(entries) if old is None)
                self._detached_next = min(candidates) if candidates else None
            else:
                self._detached_next = mapping.get(self._detached_next)
            self._detached_previous = mapping.get(self._detached_previous)
        self._items = [track for _old, track in entries]
        self._current_index = mapping.get(old_current, -1)
        self._priority_next = [mapping[i] for i in self._priority_next if i in mapping]
        self._failed_indices = {mapping[i] for i in self._failed_indices if i in mapping}
        self._navigation_target = None
        if old_order:
            prefix = old_order[:old_cursor + 1]
            self._shuffle_cursor = sum(i in mapping for i in prefix) - 1
            self._shuffle_order = [mapping[i] for i in old_order if i in mapping]
            self._shuffle_order.extend(i for i, (old, _track) in enumerate(entries) if old is None)
            self._shuffle_signature = tuple(self._track_key(item) for item in self._items)
        if notify:
            self._notify_mutation(old_current)

    def _notify_mutation(self, old_current: int) -> None:
        self._mutation_revision += 1
        self.playlist_changed.emit()
        if old_current != self._current_index:
            self.current_changed.emit(self._current_index)

    @queue_mutation
    def move(self, from_index: int, to_index: int) -> bool:
        if not (0 <= from_index < len(self._items) and 0 <= to_index < len(self._items)):
            return False
        if from_index == to_index:
            return True
        entries = list(enumerate(self._items))
        entries.insert(to_index, entries.pop(from_index))
        self._commit(entries)
        return True

    @queue_mutation
    def remove_at(self, index: int) -> TrackMetadata | None:
        if not 0 <= index < len(self._items):
            return None
        removed = self._items[index]
        self._commit([(i, item) for i, item in enumerate(self._items) if i != index])
        return removed

    @queue_mutation
    def insert_next(self, metadata: TrackMetadata) -> list[int]:
        return self.insert_next_batch([metadata])

    @queue_mutation
    def insert_next_batch(self, tracks: list[TrackMetadata]) -> list[int]:
        if not tracks:
            return []
        current = self._current_index
        current_track = self.get_current()
        entries = list(enumerate(self._items))
        batch = []
        seen = set()
        for track in tracks:
            key = self._track_key(track)
            if key in seen or (current_track is not None and self._track_key(current_track) == key):
                continue
            seen.add(key)
            existing = next((pos for pos, (_old, value) in enumerate(entries) if self._track_key(value) == key), None)
            old = entries.pop(existing)[0] if existing is not None else None
            batch.append((old, track))
        if not batch:
            return []
        boundary = next((i + 1 for i, (old, _item) in enumerate(entries) if old == current), None)
        if boundary is None:
            boundary = next((i for i, (old, _item) in enumerate(entries) if old == self._detached_next), 0)
        entries[boundary:boundary] = batch
        self._commit(entries, notify=False)
        indices = list(range(boundary, boundary + len(batch)))
        self._priority_next = indices + [i for i in self._priority_next if i not in indices]
        self._prioritize_shuffle()
        if not self._items:
            self._current_index = -1
        # Empty insertion selects the first row, without starting playback.
        if current < 0 and not self._detached_selection and current_track is None and len(entries) == len(batch):
            self._current_index = 0
            self._priority_next = indices[1:]
        self._notify_mutation(current)
        return indices

    @queue_mutation
    def clear_upcoming(self, *, shuffle: bool) -> None:
        future = set(self.traversal(shuffle=shuffle)["upcoming"]) | self._failed_indices
        future.discard(self._current_index)
        self._commit([(i, item) for i, item in enumerate(self._items) if i not in future])

    @queue_mutation
    def detach_selection(self) -> None:
        old_current = self._current_index
        if old_current >= 0:
            upcoming = self.traversal(shuffle=bool(self._shuffle_order))["upcoming"]
            self._detached_next = upcoming[0] if upcoming else None
            self._detached_previous = old_current
        self._current_index = -1
        self._detached_selection = True
        self._notify_mutation(old_current)

    @queue_mutation
    def clear(self) -> None:
        self.set_tracks([])

    @property
    def mutation_revision(self) -> int:
        return self._mutation_revision

    def undo_snapshot(self) -> dict:
        """Keep one in-memory structural snapshot; source and transport live elsewhere."""
        return {"items": tuple(self._items), "current": self._current_index,
                "order": tuple(self._shuffle_order), "cursor": self._shuffle_cursor,
                "priority": tuple(self._priority_next), "failed": frozenset(self._failed_indices),
                "detached_next": self._detached_next, "detached_previous": self._detached_previous,
                "detached": self._detached_selection, "explicit": self._explicit_selection,
                "navigation": self._navigation_target}

    @queue_mutation
    def restore_undo_snapshot(self, snapshot: dict, *, accepted_entry: TrackMetadata | None = None) -> None:
        """Restore queue structure without issuing any playback command."""
        old_current = self._current_index
        self._items = list(snapshot["items"])
        self._current_index = snapshot["current"]
        self._shuffle_order = list(snapshot["order"])
        self._shuffle_cursor = snapshot["cursor"]
        self._priority_next = list(snapshot["priority"])
        self._failed_indices = set(snapshot["failed"])
        self._detached_next = snapshot["detached_next"]
        self._detached_previous = snapshot["detached_previous"]
        self._detached_selection = snapshot["detached"]
        self._explicit_selection = snapshot["explicit"]
        self._navigation_target = snapshot["navigation"]
        if accepted_entry is not None:
            accepted_index = next((i for i, item in enumerate(self._items) if item is accepted_entry), -1)
            if accepted_index >= 0:
                self._current_index = accepted_index
                self._detached_selection = False
                self._detached_next = self._detached_previous = None
                if self._shuffle_order:
                    self._shuffle_cursor = self._shuffle_order.index(accepted_index)
            else:
                # A newly accepted source keeps playing outside the restored queue.
                self._current_index = -1
                self._detached_selection = True
                self._detached_next = 0 if self._items else None
                self._detached_previous = None
                self.reset_shuffle()
        self._shuffle_signature = tuple(self._track_key(item) for item in self._items) if self._shuffle_order else None
        self._notify_mutation(old_current)

    @queue_mutation
    def mark_failed(self, index: int) -> None:
        if 0 <= index < len(self._items):
            self._failed_indices.add(index)
            self._priority_next = [i for i in self._priority_next if i != index]
            self._mutation_revision += 1
            self.playlist_changed.emit()

    def session_snapshot(self) -> dict:
        return {"order": list(self._shuffle_order), "cursor": self._shuffle_cursor,
                "priority": list(self._priority_next), "detached_next": self._detached_next,
                "detached_previous": self._detached_previous, "detached": self._detached_selection}

    @queue_mutation
    def restore_session(self, data: dict) -> bool:
        if not isinstance(data, dict):
            return False
        size = len(self._items)
        order, priority, cursor = data.get("order", []), data.get("priority", []), data.get("cursor", -1)
        valid = lambda value: type(value) is int and 0 <= value < size
        if (not isinstance(order, list) or not isinstance(priority, list) or
                len(order) > size + 1000 or not all(valid(i) for i in order + priority) or
                len(set(priority)) != len(priority) or type(cursor) is not int or
                not -1 <= cursor < max(1, len(order)) or (not order and cursor != -1)):
            return False
        if order and set(order) != set(range(size)):
            return False
        if self._current_index >= 0 and order and (cursor < 0 or order[cursor] != self._current_index):
            return False
        if any(data.get(name) is not None and not valid(data[name]) for name in ("detached_next", "detached_previous")):
            return False
        self._shuffle_order, self._shuffle_cursor = list(order), cursor
        self._shuffle_signature = tuple(self._track_key(item) for item in self._items) if order else None
        self._priority_next = list(priority)
        self._detached_next = data.get("detached_next")
        self._detached_previous = data.get("detached_previous")
        self._detached_selection = data.get("detached", False) is True
        self.playlist_changed.emit()
        return True

    @staticmethod
    def _track_key(metadata: TrackMetadata) -> str:
        from utils.track_identity import track_id
        return track_id({'track_id':metadata.track_id, 'video_id':metadata.video_id,
            'stream_url':metadata.stream_url, 'webpage_url':metadata.webpage_url})

    def find_index(self, metadata: TrackMetadata) -> int:
        """Return the index of the matching track, or -1 if not present."""
        key = self._track_key(metadata)
        for i, item in enumerate(self._items):
            if self._track_key(item) == key:
                return i
        return -1

    @queue_mutation
    def add_track(self, metadata: TrackMetadata) -> int:
        """Append track to queue with full metadata, avoiding duplicates.

        - If the same track already exists it is **moved** to the end of the
          queue (users typically expect "most-recently queued = last played").
        - First insert sets ``current_index`` to 0.

        Returns the new index of the track.
        """
        existing = self.find_index(metadata)
        if existing >= 0:
            metadata.queue_entry_id = self._items[existing].queue_entry_id
            metadata.canonical_id = metadata.canonical_id or self._items[existing].canonical_id
        old_current = self._current_index
        entries = [(i, item) for i, item in enumerate(self._items) if i != existing]
        entries.append((existing if existing >= 0 else None, metadata))
        self._commit(entries, notify=False)
        if old_current < 0 and not self._detached_selection and len(entries) == 1:
            self._current_index = 0
        new_index = len(entries) - 1
        if self._detached_selection and self._detached_next is None:
            self._detached_next = new_index
        self._failed_indices.discard(new_index)
        self._notify_mutation(old_current)
        self.track_added.emit(new_index, existing >= 0)
        return new_index

    @queue_mutation
    def append_batch(self, tracks: list[TrackMetadata]) -> int:
        """Apply add_track's move-to-end duplicate policy with one model redraw."""
        if not tracks:
            return 0
        old_current = self._current_index
        was_empty = not self._items
        detached_without_next = self._detached_selection and self._detached_next is None
        entries = list(enumerate(self._items))
        keys = [self._track_key(item) for _old, item in entries]
        if len(keys) != len(set(keys)):
            # Legacy/restored queues may contain duplicate occurrences. Keep
            # the exact first-match behavior of repeated add_track() calls.
            for track in tracks:
                self.add_track(track)
            return len(tracks)
        ordered = OrderedDict(zip(keys, entries))
        for track in tracks:
            key = self._track_key(track)
            old, prior = ordered.pop(key, (None, None))
            if prior is not None:
                track = replace(track, queue_entry_id=prior.queue_entry_id,
                                canonical_id=track.canonical_id or prior.canonical_id)
            ordered[key] = (old, track)
        entries = list(ordered.values())
        self._commit(entries, notify=False)
        if old_current < 0 and not self._detached_selection and was_empty:
            self._current_index = 0
        if detached_without_next:
            first_key = self._track_key(tracks[0])
            self._detached_next = next(i for i, (_old, item) in enumerate(entries)
                                       if self._track_key(item) == first_key)
        self._notify_mutation(old_current)
        return len(tracks)

    @queue_mutation
    def set_tracks(self, tracks: list[TrackMetadata]) -> None:
        """Replace a Play All queue in one batch, preserving source order."""
        old_current = self._current_index
        self._items = []
        seen = set()
        for track in tracks:
            if track.queue_entry_id in seen:
                track = replace(track, queue_entry_id=str(uuid4()))
            seen.add(track.queue_entry_id)
            self._items.append(track)
        self._current_index = 0 if tracks else -1
        self.reset_shuffle()
        self._priority_next = []
        self._failed_indices.clear()
        self._detached_next = self._detached_previous = None
        self._detached_selection = False
        self._explicit_selection = False
        self._notify_mutation(old_current)

    @queue_mutation
    def replace_current(self, metadata: TrackMetadata) -> None:
        if 0 <= self._current_index < len(self._items):
            previous = self._items[self._current_index]
            metadata.queue_entry_id = previous.queue_entry_id
            if previous.canonical_id:
                # Resolution enriches an existing logical selection; transport
                # candidates have no authority to replace its recording/labels.
                metadata.canonical_id = previous.canonical_id
                metadata.original_source_identity = previous.original_source_identity
                metadata.metadata_authority = previous.metadata_authority
                for name in ('title', 'artist', 'album', 'stream_url', 'webpage_url', 'video_id', 'track_id'):
                    value = getattr(previous, name)
                    if value:
                        setattr(metadata, name, value)
            self._items[self._current_index] = metadata
            if self._shuffle_order:
                self._shuffle_signature = tuple(self._track_key(item) for item in self._items)
            self.playlist_changed.emit()
        else:
            self.add_track(metadata)

    def get_current(self) -> TrackMetadata | None:
        if 0 <= self._current_index < len(self._items):
            return self._items[self._current_index]
        return None

    @queue_mutation
    def next_track(self) -> TrackMetadata | None:
        if self._current_index < len(self._items) - 1:
            self._current_index += 1
            self.current_changed.emit(self._current_index)
            return self._items[self._current_index]
        return None

    @queue_mutation
    def prev_track(self) -> TrackMetadata | None:
        if self._current_index > 0:
            self._current_index -= 1
            self.current_changed.emit(self._current_index)
            return self._items[self._current_index]
        return None

    @queue_mutation
    def play_at_index(self, index: int) -> TrackMetadata | None:
        if 0 <= index < len(self._items):
            self._current_index = index
            if self._shuffle_order:
                target = self._navigation_target
                if target and target[0] == index and 0 <= target[1] < len(self._shuffle_order):
                    self._shuffle_cursor = target[1]
                else:
                    self._shuffle_cursor = self._shuffle_order.index(index)
            self._navigation_target = None
            self._explicit_selection = bool(self._priority_next and self._priority_next[0] == index)
            if self._explicit_selection:
                self._priority_next.pop(0)
            self._failed_indices.discard(index)
            self._detached_next = self._detached_previous = None
            self._detached_selection = False
            self.current_changed.emit(self._current_index)
            return self._items[index]
        return None

    def toggle_favorite(self, info: StreamInfo) -> bool:
        from utils.track_identity import track_id
        identity = track_id({'track_id':info.track_id, 'video_id':info.video_id, 'url':info.url, 'query':info.query})
        for i, fav in enumerate(self._favorites):
            if track_id({"track_id":fav.track_id, "video_id":fav.video_id, "url":fav.url, "query":fav.query}) == identity:
                self._favorites.pop(i)
                self.favorites_changed.emit()
                return False
        self._favorites.append(info)
        self.favorites_changed.emit()
        return True

    def is_favorite(self, metadata: TrackMetadata) -> bool:
        from utils.track_identity import track_id
        identity = self._track_key(metadata)
        for fav in self._favorites:
            if track_id({'track_id':fav.track_id, 'video_id':fav.video_id, 'url':fav.url, 'query':fav.query}) == identity:
                return True
        return False

    @property
    def items(self) -> list[TrackMetadata]:
        return self._items

    @property
    def current_index(self) -> int:
        return self._current_index

    @property
    def favorites(self) -> list[StreamInfo]:
        return self._favorites


class MainWindow(QMainWindow):
    """Main application window for LitePlayer."""

    def __init__(self, db_manager: DatabaseManager | None = None) -> None:
        super().__init__()
        self.setWindowTitle("LitePlayer")
        self.setMinimumSize(1100, 680)
        self.resize(1200, 720)

        from utils.paths import data_root, isolated_data_profile
        if isolated_data_profile():
            self._settings = QSettings(str(data_root() / "settings.ini"), QSettings.Format.IniFormat)
        else:
            # Keep the established native profile for existing installations.
            self._settings = QSettings("liteplayer", "LitePlayer")

        self._appearance = ThemeManager(self)
        from ui.appearance.settings import load_appearance, AppearanceSettingsController
        from ui.appearance.surfaces import LegacyAppearanceAdapter
        self._appearance.set_state(load_appearance(self._settings))
        self._appearance_settings = AppearanceSettingsController(self._appearance, self._settings, self)
        from ui.appearance.background import BackgroundController
        self._appearance_settings.background = BackgroundController(self._appearance, self._settings, self)
        self.destroyed.connect(self._appearance_settings.background.shutdown)
        self._appearance_surfaces = LegacyAppearanceAdapter(self)
        self._cache = StreamCache()
        # Production playback resolves URLs without downloading media bytes.
        from services.playback_preparation import PlaybackPreparation, FORMAT_PROFILE
        from services.streamer import resolve_playable_stream
        preparation = PlaybackPreparation(resolve_playable_stream, parent=self)
        self._streamer = Streamer(self._cache, self, preparation=preparation)
        
        # Create EqualizerManager BEFORE the engine so we can pass the SAME
        # instance into AudioEngine. That way the engine wires it to the REAL
        # VLC playback DSP while UI dialog drives the same state store.
        self._eq_manager = EqualizerManager()
        self._engine = AudioEngine(self, equalizer_controller=self._eq_manager)
        self._engine.set_backend_policy(self._settings.value('audio_backend_policy', None))
        from services.streamer import renew_playback_source
        self._engine.configure_remote(preparation.pool, renew_playback_source, preparation.invalidate_native_source)
        preparation.profile = self._engine.backend + "|" + FORMAT_PROFILE
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.timeout.connect(self._prefetch_next)
        self._history_refresh_timer = QTimer(self)
        self._history_refresh_timer.setSingleShot(True)
        self._history_refresh_timer.timeout.connect(self._load_history_from_db)
        self._cached_retry_timer = QTimer(self)
        self._cached_retry_timer.setSingleShot(True)
        self._cached_retry_timer.timeout.connect(self._retry_prepared_source)
        self._cached_retry_context = None
        self._remote_recovery: _RemoteRecovery | None = None
        self._recovery_clock = time.monotonic
        self._recovery_episode_times = deque(maxlen=_RECOVERY_CIRCUIT_MAX_EPISODES)
        self._recovery_episode_number = 0
        self._recovery_failed_fingerprints = deque(maxlen=_RECOVERY_FAILED_URL_LIMIT)
        self._suppress_stats_request_id: int | None = None
        self._remote_recovery_events = deque(maxlen=64)
        self._recovery_seek_timer = QTimer(self)
        self._recovery_seek_timer.setSingleShot(True)
        self._recovery_seek_timer.timeout.connect(self._recovery_seek_ready)
        self._recovery_deadline_timer = QTimer(self)
        self._recovery_deadline_timer.setSingleShot(True)
        self._recovery_deadline_timer.timeout.connect(self._recovery_timeout)
        
        self._playlist = PlaylistManager(self)
        self._queue_undo: tuple[dict, int, str] | None = None
        self._search_results = SearchResultsWidget(self)
        self._db = db_manager if db_manager is not None else DatabaseManager()
        from services.playback_orchestration import PlaybackOrchestrator
        self._orchestration = PlaybackOrchestrator(self._streamer, self._db.db_path)
        self._orchestration.transport_requested.connect(self._on_orchestrated_transport)
        self._orchestration.failover_pending.connect(self._on_orchestration_pending)
        self._orchestration.failed.connect(self._on_orchestration_failed)
        try:
            self._library_store = LibraryStore(self._db.db_path, lock_timeout=0.25)
        except (ValueError, sqlite3.Error) as exc:
            logger.warning('Local index unavailable: %s', exc)
            self._library_store = None
        self._library_service = LibraryService(self._library_store, self)
        self._library_service.scanner.extensions = backend_extensions(self._engine.backend)
        self._local_search_query = ""
        self._local_search_results = []
        
        # Initialize recommendations engine
        self._play_stats = PlayStatsStore(self._db.db_path, lock_timeout=0.25)
        self._play_stats.backfill_from_history()  # Seed from existing data
        self._recommendation_engine = RecommendationEngine(self._play_stats)
        self._recommendations = RecommendationService(self._recommendation_engine, parent=self)
        self._recommendation_seed = None
        self._recommendations.state_changed.connect(self._on_recommendation_state)
        self._recommendations.recommendations_ready.connect(self._on_recommendations_ready)
        self._recommendations.recommendations_failed.connect(lambda tag, error: self._append_log(f"Ошибка рекомендаций ({tag}): {error}"))
        
        self._discord_rpc = DiscordRPC(self)
        self._user_playlist_manager = UserPlaylistManager(self._db, self)
        self._user_playlist_manager.storage_failed.connect(self._on_playlist_storage_failed)
        self._user_playlist_manager.track_added.connect(self._on_saved_playlist_track_added)
        
        # Initialize LyricsManager with Genius token from config
        self._lyrics_manager = LyricsManager(self)
        self._load_genius_token()

        # Initialize EqualizerWidget (will be created on demand)
        self._eq_dialog = None

        # Initialize global media keys (keyboard play/pause/next/prev even when the
        # window is hidden to the tray). Uses WM_APPCOMMAND + RegisterHotKey on Windows.
        self._global_hotkeys: Optional[GlobalHotkeys] = None
        self._mpris = None
        try:
            self._global_hotkeys = GlobalHotkeys(
                play_pause=self._command_toggle,
                next_track=self._command_next,
                prev_track=self._command_previous,
                play=self._command_play,
                pause=self._command_pause,
                stop=self._command_stop,
                parent=self,
            )
        except Exception as exc:
            logger.debug("[MainWindow] GlobalHotkeys disabled (non-fatal): %s", exc)
            self._global_hotkeys = None
        self._seeking = False
        self._image_loader = None
        self._download_threads: list[QThread] = []
        self._is_muted = False
        self._from_queue = False
        self._shuffle = False
        self._repeat_mode = REPEAT_OFF
        self._album_art_source = QPixmap()
        self._current_track_info = None
        self._playing_queue_key = None
        self._vlc_timer = None
        self._current_now_cover_url: str = ""  # Race-condition guard for Now Playing + Now Card cover art

        # Crossfade settings
        self._crossfade_enabled = False
        self._crossfade_duration = 3.0
        self._crossfade_timer = None
        self._fading_out = False

        # Fullscreen ambient mode
        self._fullscreen_mode = False
        self._ambient_widget = None
        self._ambient_timer = None

        # Lyrics data storage
        self._current_lyrics_data: dict = {}

        # Tray & notifications settings
        self._close_to_tray: bool = True  # Default: hide to tray instead of quitting
        self._last_notified_track_key: str = ""  # Avoid duplicate notifications for the same track

        # Playlist-related state
        self._current_playlist_page: Optional[PlaylistPage] = None
        self._current_playlist_id: Optional[int] = None
        self._navigation_history: list[_NavigationEntry] = []
        self._navigation_index = -1
        self._navigation_pending: tuple[int, _NavigationEntry] | None = None
        self._displayed_album_data: dict = {}
        self._displayed_artist_data: dict = {}
        self._album_origin: _NavigationEntry | None = None
        self._artist_origin: _NavigationEntry | None = None

        # Search integration
        self._search_categorizer = SearchCategorizer()

        # Album view state
        self._album_view: Optional[AlbumViewWidget] = None
        self._current_album_data: Optional[dict] = None
        self._album_view_widget_container: Optional[QWidget] = None
        self._album_view_widget_layout: Optional[QVBoxLayout] = None

        # Artist view state
        self._artist_view: Optional[ArtistViewWidget] = None
        self._current_artist_data: Optional[dict] = None
        self._artist_view_widget_container: Optional[QWidget] = None
        self._artist_view_widget_layout: Optional[QVBoxLayout] = None

        # Worker threads for background operations
        self._worker_threads: list[QThread] = []
        self._pending_detail_requests = {}
        self._shutdown_started = False
        self._shutdown_threads: list[QThread] = []
        self._shutdown_pools: list[QThreadPool] = []

        # Track current streamer resolve task to cancel it when switching tracks
        self._pending_playback = False
        self._pending_queue_key = None
        self._pending_request_metadata = None
        self._last_requested_query = ""
        self._terminal_playback_error = None
        self._playback_ended = False
        self._current_resolve_token: Optional[int] = None

        self._queue_is_playing = False
        self._detached_playing_key = None
        self._playing_queue_entry = None
        self._last_selected_queue_key = None
        self._temporary_profile = False
        self._track_notifications = True
        self._setup_ui()
        from ui.source_shift import SourceShiftViewModel
        self._source_shift = SourceShiftViewModel(self, preparation)
        from ui.gapless import GaplessViewModel
        self._gapless = GaplessViewModel(self)
        self._connect_signals()
        self._navigation_history = [self._capture_navigation_entry()]
        self._navigation_index = 0
        self._update_navigation_controls()
        self._load_settings()
        self._show_first_run_if_needed()
        self._load_genius_token()
        self._load_equalizer_settings()
        self._setup_system_tray()
        self._render_playback_presentation()
        QApplication.instance().installEventFilter(self)
        self._keyboard_filter_installed = True
        logger.info("Settings loaded; backend=%s", self._engine.backend)

    def _load_genius_token(self) -> None:
        """Load Genius API token from config."""
        try:
            config_path = user_config_path()
            if config_path.exists():
                with open(config_path, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                    genius_token = config.get("genius_token", "")
                    if genius_token:
                        self._lyrics_manager.set_genius_token(genius_token)
        except Exception as exc:
            logger.warning(f"[MainWindow] Failed to load Genius token: {exc}")

    def _load_equalizer_settings(self) -> None:
        """Load equalizer settings from config."""
        try:
            config_path = user_config_path()
            if config_path.exists():
                with open(config_path, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                    eq_config = config.get("equalizer", {})
                    if eq_config:
                        self._eq_manager.from_dict(dict(eq_config, gains=eq_config.get("gains", eq_config.get("bands", [0.0] * 10))))
        except Exception as exc:
            logger.warning(f"[MainWindow] Failed to load equalizer settings: {exc}")

    def _save_equalizer_settings(self) -> None:
        try:
            update_config_file(user_config_path(), {"equalizer": self._eq_manager.to_dict()})
        except Exception as exc:
            logger.warning("Cannot save equalizer settings: %s", exc)

    def _setup_ui(self) -> None:
        """Setup the main UI layout."""
        # Create sidebar
        self._sidebar = CanvasSurface(parent=self)
        self._sidebar.setObjectName("appearanceSidebar")
        self._sidebar.setProperty("sidebar", True)
        self._sidebar.setFixedWidth(84)

        sidebar_layout = QVBoxLayout(self._sidebar)
        sidebar_layout.setContentsMargins(10, 18, 10, 18)
        sidebar_layout.setSpacing(4)

        history_row = QHBoxLayout()
        history_row.setContentsMargins(0, 0, 0, 0)
        history_row.setSpacing(2)
        self._nav_back_button = NavigationButton("←", self._sidebar)
        self._nav_forward_button = NavigationButton("→", self._sidebar)
        for button, label in ((self._nav_back_button, "Назад (Alt+Left)"),
                              (self._nav_forward_button, "Вперёд (Alt+Right)")):
            button.setFixedWidth(30)
            button.setFixedHeight(28)
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.setEnabled(False)
            history_row.addWidget(button)
        self._nav_back_button.clicked.connect(self._navigate_back)
        self._nav_forward_button.clicked.connect(self._navigate_forward)
        sidebar_layout.addLayout(history_row)

        self._nav_dashboard = NavigationButton("🏠", asset="home")
        self._nav_dashboard.setProperty("navButton", True)
        self._nav_dashboard.setToolTip("Dashboard")
        self._nav_dashboard.setCheckable(True)
        self._nav_dashboard.setChecked(True)

        self._nav_favorites = NavigationButton("❤️", asset="favorite")
        self._nav_favorites.setProperty("navButton", True)
        self._nav_favorites.setToolTip("Favorites")
        self._nav_favorites.setCheckable(True)

        self._nav_history = NavigationButton("📜")
        self._nav_history.setProperty("navButton", True)
        self._nav_history.setToolTip("History")
        self._nav_history.setCheckable(True)

        self._nav_artist = NavigationButton("👤")
        self._nav_artist.setProperty("navButton", True)
        self._nav_artist.setToolTip("Artist")
        self._nav_artist.setCheckable(True)

        self._nav_playlists = NavigationButton("📁", asset="playlist")
        self._nav_playlists.setProperty("navButton", True)
        self._nav_playlists.setToolTip("Playlists")
        self._nav_playlists.setCheckable(True)

        self._nav_equalizer = NavigationButton("🎚️")
        self._nav_equalizer.setProperty("navButton", True)
        self._nav_equalizer.setToolTip("Equalizer")
        self._nav_equalizer.setCheckable(True)
        self._nav_equalizer.clicked.connect(self._show_equalizer_dialog)

        self._nav_lyrics = NavigationButton("📝", asset="lyrics")
        self._nav_lyrics.setProperty("navButton", True)
        self._nav_lyrics.setToolTip("Lyrics")
        self._nav_lyrics.setCheckable(True)

        self._nav_settings = NavigationButton("⚙️", asset="settings")
        self._nav_settings.setProperty("navButton", True)
        self._nav_settings.setToolTip("Settings")
        self._nav_settings.setCheckable(True)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons = [
            self._nav_dashboard,
            self._nav_favorites,
            self._nav_history,
            self._nav_artist,
            self._nav_playlists,
            self._nav_lyrics,
            self._nav_settings,
        ]
        for i, btn in enumerate(self._nav_buttons):
            self._nav_group.addButton(btn, i)

        self._nav_recommendations = NavigationButton("✨", self._sidebar)
        self._nav_recommendations.setProperty("navButton", True)
        self._nav_recommendations.setToolTip("Рекомендации")
        self._nav_recommendations.setAccessibleName("Рекомендации")
        self._nav_recommendations.setCheckable(True)
        self._nav_group.addButton(self._nav_recommendations)
        sidebar_layout.addWidget(self._nav_dashboard)
        sidebar_layout.addWidget(self._nav_recommendations)
        sidebar_layout.addWidget(self._nav_favorites)
        sidebar_layout.addWidget(self._nav_history)
        sidebar_layout.addWidget(self._nav_artist)
        sidebar_layout.addWidget(self._nav_playlists)
        sidebar_layout.addWidget(self._nav_lyrics)
        sidebar_layout.addWidget(self._nav_equalizer)
        sidebar_layout.addWidget(self._nav_settings)
        sidebar_layout.addStretch()

        # Create stacked widget for pages
        self._stacked_widget = QStackedWidget(parent=self)
        self._stacked_widget.currentChanged.connect(self._on_page_changed)

        self._dashboard_page = self._create_dashboard_page()
        self._stacked_widget.addWidget(self._dashboard_page)

        self._favorites_page = self._create_favorites_page()
        self._stacked_widget.addWidget(self._favorites_page)

        self._history_page = self._create_history_page()
        self._stacked_widget.addWidget(self._history_page)

        self._artist_page = self._create_artist_page()
        self._stacked_widget.addWidget(self._artist_page)

        self._playlists_page = self._create_playlists_page()
        self._stacked_widget.addWidget(self._playlists_page)

        self._album_view_page = self._create_album_view_page()
        self._stacked_widget.addWidget(self._album_view_page)

        self._artist_view_page = self._create_artist_view_page()
        self._stacked_widget.addWidget(self._artist_view_page)

        self._lyrics_page = self._create_lyrics_page()
        self._stacked_widget.addWidget(self._lyrics_page)

        self._settings_page = self._create_settings_page()
        self._stacked_widget.addWidget(self._settings_page)

        self._nav_pages = dict(zip(self._nav_buttons, (
            self._dashboard_page, self._favorites_page, self._history_page,
            self._artist_page, self._playlists_page, self._lyrics_page, self._settings_page,
        )))
        self._recommendations_page = RecommendationsWidget(self)
        self._recommendations_page.refresh_requested.connect(self._refresh_recommendations)
        self._recommendations_page.play_requested.connect(self._on_spotify_track_selected)
        self._recommendations_page.queue_requested.connect(self._add_search_track_to_queue)
        self._recommendations_page.next_requested.connect(self._play_search_track_next)
        self._stacked_widget.addWidget(self._recommendations_page)
        self._nav_pages[self._nav_recommendations] = self._recommendations_page
        for button, page in self._nav_pages.items():
            button.clicked.connect(lambda _checked=False, target=page: self._navigate_to_page(target))

        self._queue_model = QueueModel(self._playlist, self)
        self._recommendations_page.bind_playback(self)
        self._queue_model.shuffle = self._shuffle
        self._queue_page = QueueScreen(self._queue_model, self)
        self._connect_queue_view(self._queue_page.view)
        self._queue_page.clear_upcoming_requested.connect(self._on_clear_upcoming)
        self._queue_page.stop_clear_requested.connect(self._on_clear_queue)
        self._queue_page.save_as_playlist_requested.connect(self._save_queue_as_playlist)
        self._queue_page.undo_requested.connect(self._undo_queue_action)
        self._stacked_widget.addWidget(self._queue_page)
        self._nav_queue = NavigationButton("≡", self._sidebar, asset="queue")
        self._nav_queue.setProperty("navButton", True)
        self._nav_queue.setCheckable(True)
        self._nav_queue.setAccessibleName("Очередь")
        self._nav_queue.setToolTip("Очередь")
        self._nav_group.addButton(self._nav_queue)
        self._sidebar.layout().insertWidget(2, self._nav_queue)
        self._nav_pages[self._nav_queue] = self._queue_page
        self._nav_queue.clicked.connect(lambda: self._navigate_to_page(self._queue_page))
        self._library_page = LibraryView(self._library_service, self)
        self._library_page.play_requested.connect(self._on_spotify_track_selected)
        self._library_page.next_requested.connect(self._play_search_track_next)
        self._library_page.queue_requested.connect(self._add_search_track_to_queue)
        self._library_page.favorite_requested.connect(lambda data: self._toggle_favorite_from_queue(self._metadata_from_data(data)))
        self._library_page.album_requested.connect(self._open_local_album)
        self._library_page.artist_requested.connect(self._open_local_artist)
        self._library_service.search_ready.connect(self._on_local_search_ready)
        self._library_service.search_failed.connect(self._on_local_search_failed)
        self._library_service.updated.connect(self._on_library_updated)
        self._library_service.availability_ready.connect(self._on_local_availability_ready)
        self._playlist.playlist_changed.connect(self._schedule_queue_side_effects)
        self._stacked_widget.addWidget(self._library_page)
        self._library_button.clicked.connect(lambda: self._navigate_to_page(self._library_page))
        self._library_service.refresh()
        for hint in (self._welcome.findChild(StateBlock), self._favorites_empty,
                     self._history_empty, self._queue_page.empty_hint):
            hint.apply_theme(self._appearance.theme)
            self._appearance.themeChanged.connect(hint.apply_theme)
        # Both views display the same model; no widget-owned item arrays.
        self._queue_panel = self._create_queue_panel()

        # Create player bar
        self._player_bar = PlayerBar(parent=self)
        self._connect_player_bar_signals()
        for cover in (self._now_cover, self._player_bar._cover):
            cover.set_animations_enabled(self._appearance.state.animations_enabled)
            self._appearance.animationSettingsChanged.connect(cover.set_animations_enabled)

        # Main layout
        main_widget = QWidget(parent=self)
        main_widget.setObjectName("appearanceContentHost")
        main_layout = QHBoxLayout(main_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        main_layout.addWidget(self._sidebar)
        main_layout.addWidget(self._stacked_widget, 1)
        main_layout.addWidget(self._queue_panel)

        root_layout = QVBoxLayout()
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(main_widget, 1)
        root_layout.addWidget(self._player_bar)

        root = CanvasSurface(parent=self)
        root.setObjectName("appearanceShell")
        root.setLayout(root_layout)
        root.protected_widgets = (self._player_bar,)
        self.setCentralWidget(root)

        self._wordmark = Wordmark(self._sidebar)
        sidebar_layout.insertWidget(0, self._wordmark)
        self._shell_nav_buttons = [sidebar_layout.itemAt(i).widget()
                                   for i in range(sidebar_layout.count())
                                   if isinstance(sidebar_layout.itemAt(i).widget(), NavigationButton)]
        self._shell_nav_buttons.extend((self._nav_back_button, self._nav_forward_button))
        for button in self._shell_nav_buttons:
            button.setAccessibleName(button.accessibleName() or button.toolTip())
        self._appearance.themeChanged.connect(self._apply_shell_theme)
        self._apply_shell_theme(self._appearance.theme)
        self._back_shortcut = QShortcut(QKeySequence("Alt+Left"), self)
        self._forward_shortcut = QShortcut(QKeySequence("Alt+Right"), self)
        self._search_shortcuts = [QShortcut(QKeySequence(key), self)
                                  for key in ("Ctrl+F", "Ctrl+L")]
        for shortcut in self._search_shortcuts:
            shortcut.activated.connect(self._focus_main_search)
        self._back_shortcut.activated.connect(self._navigate_back)
        self._forward_shortcut.activated.connect(self._navigate_forward)
        self._appearance_settings.background.renderer.attach(self._stacked_widget, [
            self._dashboard_page, self._spotify_search, self._library_page,
            self._queue_page, self._recommendations_page, self._artist_view,
            self._album_view, self._lyrics_widget, self._appearance_settings_content,
        ])

    def _apply_shell_theme(self, theme) -> None:
        """Scoped presentation refresh; no navigation, model or playback operations."""
        root = self.centralWidget()
        stylesheet = build_shell_stylesheet(theme)
        if root.styleSheet() != stylesheet:
            root.setStyleSheet(stylesheet)
        material = CanvasMaterial.DARK if self._appearance.state.mode is ThemeMode.DARK else CanvasMaterial.LIGHT
        root.apply_theme(theme, material)
        self._sidebar.apply_theme(theme, material)
        self._wordmark.apply_theme(theme)
        for button in self._shell_nav_buttons:
            button.apply_theme(theme)

    def _connect_player_bar_signals(self) -> None:
        """Connect signals from player bar."""
        self._player_bar.play_clicked.connect(self._on_play_clicked)
        self._player_bar.pause_clicked.connect(self._on_pause_clicked)
        self._player_bar.cancel_clicked.connect(self._on_cancel_clicked)
        self._player_bar.retry_clicked.connect(self._on_retry_playback_clicked)
        self._player_bar.skip_clicked.connect(self._on_skip_failed_track_clicked)
        self._player_bar.next_clicked.connect(self._on_next_clicked)
        self._player_bar.prev_clicked.connect(self._on_prev_clicked)
        self._player_bar.seek_changed.connect(self._on_seek_changed)
        self._player_bar.volume_changed.connect(self._on_volume_changed)
        self._player_bar.mute_toggled.connect(self._toggle_mute)
        self._player_bar.favorite_toggled.connect(self._on_fav_clicked)
        self._player_bar.show_queue_requested.connect(self._show_current_in_queue)
        self._player_bar.open_artist_requested.connect(self._open_current_artist)
        self._player_bar.open_album_requested.connect(self._open_current_album)
        self._player_bar.shuffle_toggled.connect(self._on_shuffle_toggled)
        self._player_bar.repeat_clicked.connect(self._on_repeat_clicked)

    def _connect_signals(self) -> None:
        """Connect all signals."""
        self._streamer.resolved.connect(self._on_track_found)
        self._streamer.search_completed.connect(self._on_search_completed_with_categorization)
        self._streamer.search_failed.connect(self._on_search_failed)
        self._streamer.playback_failed.connect(self._on_resolve_failed)
        self._streamer.failed.connect(lambda q, error: self._append_log(f"Ошибка запроса: {error}"))
        self._streamer.log_message.connect(self._append_log)
        self._streamer.busy_changed.connect(self._on_busy)
        self._engine.log_message.connect(self._append_log)
        self._engine.error_occurred.connect(self._on_playback_error)
        self._engine.source_failed.connect(self._on_terminal_source_failure)
        self._engine.remote_stream_failed.connect(self._on_remote_stream_failed)
        self._engine.position_changed.connect(self._on_position)
        self._engine.duration_changed.connect(self._on_duration)
        self._engine.playback_state_changed.connect(self._on_state)
        self._engine.source_changed.connect(self._on_show_track_title)
        self._engine.backend_changed.connect(self._on_backend_changed)
        self._engine.capabilities_changed.connect(self._on_backend_capabilities)
        self._engine.playback_finished.connect(self._on_playback_finished)
        self._engine.source_started.connect(self._record_started_track)

        self._playlist.current_changed.connect(self._schedule_next_prefetch)
        self._playlist.current_changed.connect(self._on_playlist_current_changed)
        self._playlist.favorites_changed.connect(self._update_fav_button)
        self._playlist.current_changed.connect(self._schedule_queue_side_effects)

        self._search_results.track_selected.connect(self._on_track_selected)
        self._search_results.close_requested.connect(self._search_results.hide)

        self._lyrics_manager.lyrics_loaded.connect(self._on_lyrics_loaded)
        self._lyrics_manager.lyrics_failed.connect(self._on_lyrics_failed)

        # Setup search
        self._dashboard_search = QLineEdit()
        self._dashboard_search.setPlaceholderText("Search tracks, artists, albums...")
        self._dashboard_search.returnPressed.connect(self._on_search_triggered)

        self._completer_model = QStringListModel()
        self._completer = QCompleter(self._completer_model, self)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._dashboard_search.setCompleter(self._completer)
        self._dashboard_search.textChanged.connect(self._on_search_text_changed)

        dashboard_layout = self._dashboard_page.layout()
        dashboard_layout.insertWidget(0, self._dashboard_search)
        from ui.appearance.search import apply_search_input_theme
        self._appearance.themeChanged.connect(
            lambda theme: apply_search_input_theme(self._dashboard_search, theme))
        apply_search_input_theme(self._dashboard_search, self._appearance.theme)


        # Setup timer
        self._tick = QTimer(self)
        self._tick.setInterval(250)
        self._tick.timeout.connect(self._sync_time_label)
        self._tick.timeout.connect(self._update_discord_presence)
        self._tick.start()

        # Log engine backend state
        backend = self._eq_manager.backend()
        if backend is not None:
            self._append_log("Backend: VLC with REAL DSP equalizer (active)")
        else:
            self._append_log(
                "Backend: Qt/FFmpeg fallback — real DSP equalizer unavailable. "
                "Install: pip install python-vlc + system VLC."
            )

    @product_transition()
    def _load_settings(self) -> None:
        """Load application settings."""
        self._update_completer()
        self._refresh_favorites_ui()
        self._load_history_from_db()
        self._load_crossfade_settings()
        self._crossfade_cb.blockSignals(True)
        self._crossfade_cb.setChecked(self._crossfade_enabled)
        self._crossfade_cb.blockSignals(False)
        self._crossfade_duration_slider.blockSignals(True)
        self._crossfade_duration_slider.setValue(round(self._crossfade_duration))
        self._crossfade_duration_slider.blockSignals(False)
        self._crossfade_duration_value.setText(f"{self._crossfade_duration:g}s")

        def preference(key, default):
            # Read raw values: QSettings typed conversion can raise on corrupt fields.
            value = self._settings.value(key, default)
            if isinstance(default, bool):
                if isinstance(value, bool):
                    return value
                if isinstance(value, (str, int)) and str(value).strip().lower() in ("true", "false", "1", "0"):
                    return str(value).strip().lower() in ("true", "1")
                return default
            try:
                return int(value) if not isinstance(value, bool) else default
            except (ValueError, TypeError, OverflowError):
                logger.warning("Invalid preference %s; using default", key)
                return default

        # Load volume
        saved_volume = max(0, min(100, preference("volume", 80)))
        self._player_bar.set_volume(saved_volume)
        self._engine.set_volume(saved_volume / 100.0)
        self._is_muted = preference("muted", False)
        self._engine.set_muted(self._is_muted)
        self._player_bar.set_muted(self._is_muted)
        self._shuffle = preference("shuffle", False)
        mode = preference("repeat_mode", REPEAT_OFF)
        self._repeat_mode = mode if mode in (REPEAT_OFF, REPEAT_ALL, REPEAT_ONE) else REPEAT_OFF
        self._player_bar.set_shuffle(self._shuffle)
        self._player_bar.set_repeat(self._repeat_mode)

        # Load tray / close behaviour
        close_to_tray_val = preference("close_to_tray", True)
        self._close_to_tray = bool(close_to_tray_val)
        if hasattr(self, "_close_to_tray_cb"):
            self._close_to_tray_cb.setChecked(self._close_to_tray)
        self._track_notifications = preference("track_notifications", True)
        if hasattr(self, "_track_notify_cb"):
            with QSignalBlocker(self._track_notify_cb):
                self._track_notify_cb.setChecked(self._track_notifications)
        self._restore_queue_state()

    def _save_queue_state(self, *_args) -> None:
        import json
        fields = set(TrackMetadata.__dataclass_fields__)
        rows = []
        for track in self._playlist.items:
            projected = durable_track_data(vars(track))
            rows.append({key: value for key, value in projected.items() if key in fields})
        snapshot = {"version": 2, "index": self._playlist.current_index, "items": rows}
        snapshot["session"] = self._playlist.session_snapshot()
        self._settings.setValue("queue_state", json.dumps(snapshot, ensure_ascii=False))

    def _schedule_queue_side_effects(self, *_args):
        # Undo/revision authority is immediate even when presentation/save batch.
        self._update_queue_undo_controls()
        if getattr(self, '_shutdown_started', False):
            return
        timer = getattr(self, '_queue_side_effect_timer', None)
        if timer is None:
            timer = self._queue_side_effect_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_queue_side_effects)
        if not timer.isActive():
            timer.start(0)

    def _flush_queue_side_effects(self):
        # Queue mutations/revisions/model notifications remain synchronous.
        # One pending turn represents the latest state, not a queue of saves.
        self._save_queue_state()
        if not getattr(self, '_shutdown_started', False):
            self._check_local_queue_sources()
            self._update_queue_widget()
            self._schedule_next_prefetch()

    def _queue_recovery_notice(self, raw: str, message: str) -> None:
        logger.warning("Queue recovery: %s", message)
        if hasattr(self._settings, "setValue"):
            # One bounded diagnostic copy; never silently replace the only
            # surviving copy of a partly damaged session.
            self._settings.setValue("queue_recovery_snapshot", safe_recovery_snapshot(raw))
            if hasattr(self._settings, "sync"):
                self._settings.sync()
                if hasattr(self._settings, "status") and self._settings.status() != QSettings.Status.NoError:
                    logger.error("Could not persist damaged queue snapshot")
        if hasattr(self, "statusBar"):
            self.statusBar().showMessage(message, 12000)
        elif hasattr(self, "_append_log"):
            self._append_log(message)

    @product_transition()
    def _restore_queue_state(self) -> None:
        raw = ""
        try:
            recovery = self._settings.value('queue_recovery_snapshot', '')
            if isinstance(recovery, str) and recovery and hasattr(self._settings, 'setValue'):
                self._settings.setValue('queue_recovery_snapshot', safe_recovery_snapshot(recovery))
            raw = self._settings.value("queue_state", "")
            if not raw:
                return
            if not isinstance(raw, str):
                raise ValueError("Invalid queue snapshot type")
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("version") not in (1, 2):
                raise ValueError("Unsupported queue snapshot")
            rows, index = data["items"], data["index"]
            if not isinstance(rows, list) or type(index) is not int:
                raise ValueError("Invalid queue snapshot")
            tracks = []
            old_to_new = {}
            for old_index, row in enumerate(rows):
                try:
                    if not isinstance(row, dict):
                        raise ValueError("Invalid queue item")
                    if any(name in row and not isinstance(row[name], str) for name in
                           ('title', 'artist', 'cover_url', 'stream_url', 'video_id',
                            'webpage_url', 'track_id', 'album', 'artist_browse_id', 'album_browse_id')):
                        raise ValueError('Invalid original track fields')
                    # Both schemas pass the same allowlist; old transports are
                    # never promoted to stable authority during migration.
                    projected = durable_track_data(row)
                    projected['original_source_identity'] = decode_identity(projected['original_source_identity'])
                    projected['selected_source_identity'] = decode_identity(projected['selected_source_identity'])
                    if projected['persistent_source'] is not None:
                        projected['persistent_source'] = StablePersistentSource(**projected['persistent_source'])
                    fields = set(TrackMetadata.__dataclass_fields__)
                    track = TrackMetadata(**{key: value for key, value in projected.items() if key in fields})
                    if any(not isinstance(getattr(track, name), str) for name in
                           ("title", "artist", "cover_url", "stream_url", "video_id", "webpage_url",
                            "track_id", "album", "artist_browse_id", "album_browse_id")):
                        raise ValueError("Invalid track fields")
                    if not (track.video_id or track.stream_url or track.webpage_url or track.track_id):
                        raise ValueError("Missing track identity")
                    if type(track.duration_s) not in (int, float) or not math.isfinite(track.duration_s) or track.duration_s < 0:
                        raise ValueError("Invalid track duration")
                except (ValueError, TypeError, KeyError) as exc:
                    logger.warning("Skipping queue row %s: %s", old_index, exc)
                    continue
                old_to_new[old_index] = len(tracks)
                tracks.append(track)
            damaged = len(tracks) != len(rows)
            if (rows and not tracks) or (not rows and index != -1):
                raise ValueError("No recoverable queue items")
            if index < -1 or index >= len(rows):
                damaged = True
                index = 0 if tracks else -1
            elif index >= 0 and index not in old_to_new:
                damaged = True
                nearest = min(old_to_new, key=lambda old: (abs(old - index), old < index)) if old_to_new else None
                index = old_to_new[nearest] if nearest is not None else -1
            elif index >= 0:
                index = old_to_new[index]
            session = data.get("session")
            mapped_session = None
            if session is not None:
                try:
                    if not isinstance(session, dict):
                        raise ValueError("Invalid queue traversal")
                    order = session.get("order", [])
                    priority = session.get("priority", [])
                    if not isinstance(order, list) or not isinstance(priority, list):
                        raise ValueError("Invalid queue traversal")
                    if any(type(item) is not int for item in order + priority):
                        raise ValueError("Invalid queue traversal index")
                    if (len(set(order)) != len(order) or len(set(priority)) != len(priority)
                            or (order and set(order) != set(range(len(rows))))):
                        raise ValueError("Invalid queue traversal permutation")
                    mapped_order = [old_to_new[item] for item in order if item in old_to_new]
                    mapped_priority = [old_to_new[item] for item in priority if item in old_to_new]
                    old_cursor = session.get("cursor", -1)
                    if type(old_cursor) is not int or not -1 <= old_cursor < max(1, len(order)):
                        raise ValueError("Invalid queue cursor")
                    cursor = mapped_order.index(index) if index >= 0 and index in mapped_order else -1
                    mapped_session = dict(session, order=mapped_order, priority=mapped_priority, cursor=cursor)
                    for name in ("detached_next", "detached_previous"):
                        old_value = session.get(name)
                        if old_value is not None and type(old_value) is not int:
                            raise ValueError("Invalid detached queue reference")
                        mapped_session[name] = old_to_new.get(old_value)
                        if old_value is not None and old_value not in old_to_new:
                            damaged = True
                    if len(mapped_order) != len(order) or len(mapped_priority) != len(priority):
                        damaged = True
                except ValueError:
                    mapped_session = None
                    damaged = True
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Cannot restore queue: %s", exc)
            if isinstance(raw, str) and raw:
                self._queue_recovery_notice(raw, "Сохранённая очередь повреждена; копия сохранена для восстановления.")
            if hasattr(self._settings, 'setValue'):
                self._save_queue_state()
            return
        if damaged:
            self._queue_recovery_notice(raw, f"Очередь восстановлена частично: {len(tracks)} из {len(rows)} треков.")
        self._playlist.set_tracks(tracks)
        current = self._playlist.play_at_index(index)
        if index == -1:
            self._playlist.detach_selection()
        if mapped_session is not None and not self._playlist.restore_session(mapped_session):
            if not damaged:
                self._queue_recovery_notice(raw, "Очередь восстановлена, но порядок обхода повреждён.")
        if current is not None:
            self._on_show_track_title_from_metadata(current)
        # Commit conservative v1→v2 migration before returning to the event loop.
        self._save_queue_state()

    def _create_dashboard_page(self) -> QWidget:
        """Create the dashboard page with Spotify-style search."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Create Spotify-style search widget
        self._library_button = QPushButton("Библиотека", page)
        self._library_button.setAccessibleName("Открыть локальную библиотеку")
        layout.addWidget(self._library_button)
        self._welcome = QFrame(page)
        self._welcome.setObjectName("firstRunWelcome")
        welcome_layout = QVBoxLayout(self._welcome)
        welcome_text = StateBlock("Добро пожаловать в LitePlayer. Добавьте свою музыку или начните поиск в YouTube Music.", self._welcome)
        welcome_text.setWordWrap(True)
        welcome_layout.addWidget(welcome_text)
        welcome_actions = QHBoxLayout()
        for label, action in (
            ("Добавить папку", self._first_run_add_folder),
            ("Начать поиск", self._first_run_search),
            ("Открыть настройки", self._first_run_settings),
        ):
            button = QPushButton(label, self._welcome)
            button.setAccessibleName(label)
            button.clicked.connect(action)
            welcome_actions.addWidget(button)
        welcome_layout.addLayout(welcome_actions)
        layout.addWidget(self._welcome)
        self._spotify_search = SpotifySearchWidget(parent=page)
        self._spotify_search.queue_requested.connect(self._add_search_track_to_queue)
        self._spotify_search.next_requested.connect(self._play_search_track_next)
        self._spotify_search.track_selected.connect(self._on_spotify_track_selected)
        self._spotify_search.add_to_playlist_requested.connect(self._on_spotify_add_to_playlist)
        self._spotify_search.artist_play_requested.connect(self._on_spotify_artist_play)
        self._spotify_search.artist_selected.connect(self._on_spotify_artist_selected)  # NEW: connect artist navigation signal
        self._spotify_search.album_selected.connect(self._on_spotify_album_selected)  # NEW: connect album signal
        layout.addWidget(self._spotify_search)
        self._spotify_search.set_search_status("Введите название трека, альбома или исполнителя.")

        # Keep old elements for compatibility
        self._now_card = QFrame(parent=page)
        self._now_card.setProperty("nowPlayingCard", True)
        now_layout = QHBoxLayout(self._now_card)
        now_layout.setContentsMargins(24, 20, 24, 20)
        now_layout.setSpacing(28)
        now_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self._now_cover = AlbumArtLabel(radius=16, placeholder="♪", parent=self._now_card)
        self._now_cover.setFixedSize(220, 220)
        self._now_cover.setProperty("cover", True)

        now_text = QVBoxLayout()
        now_text.setSpacing(8)
        now_text.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        now_kicker = QLabel("NOW PLAYING", parent=self._now_card)
        now_kicker.setProperty("secondary", True)
        self._now_title = QLabel("Nothing playing", parent=self._now_card)
        self._now_title.setProperty("nowTitle", True)
        self._now_title.setWordWrap(True)
        self._now_artist = QLabel("Search a track to get started", parent=self._now_card)

        # TODO: Add recommendations section to dashboard
        # This would be integrated with the RecommendationService
        # For now, the engine is initialized and recording plays
        # Future enhancement: Add a "Recommended for you" section here
        self._now_artist.setProperty("nowArtist", True)
        self._now_artist.setWordWrap(True)
        now_text.addWidget(now_kicker)
        now_text.addWidget(self._now_title)
        now_text.addWidget(self._now_artist)

        now_layout.addWidget(self._now_cover)
        now_layout.addLayout(now_text, 1)

        # Keep old results list for compatibility
        self._dashboard_results = QListWidget(parent=page)
        self._dashboard_results.setProperty("songsList", True)
        self._dashboard_results.itemDoubleClicked.connect(self._on_dashboard_result_clicked)

        from ui.appearance.home import apply_home_theme
        self._appearance.themeChanged.connect(
            lambda theme: apply_home_theme(page, self._library_button, self._now_card, theme))
        apply_home_theme(page, self._library_button, self._now_card, self._appearance.theme)
        return page

    def _create_favorites_page(self) -> QWidget:
        """Create the favorites page."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(16)

        header = QLabel("Favorites", parent=page)
        header.setProperty("sectionHeader", True)
        layout.addWidget(header)
        self._favorites_empty = StateBlock("Здесь появятся треки, которые вы добавите в избранное. Ищите музыку и нажимайте ♥.", page)
        self._favorites_empty.setWordWrap(True)
        layout.addWidget(self._favorites_empty)

        self._favorites_widget = QListWidget(parent=page)
        self._favorites_widget.setProperty("songsList", True)
        self._favorites_widget.itemDoubleClicked.connect(self._on_favorite_clicked)
        layout.addWidget(self._favorites_widget)

        return page

    def _show_first_run_if_needed(self) -> None:
        raw = self._settings.value("onboarding/completed", False)
        self._welcome.setVisible(str(raw).strip().lower() not in ("true", "1"))

    def _complete_first_run(self) -> None:
        from PyQt6.QtCore import QSettings as QtSettings
        self._welcome.hide()
        self._settings.setValue("onboarding/completed", True)
        self._settings.sync()
        if self._settings.status() != QtSettings.Status.NoError:
            self.statusBar().showMessage("Не удалось сохранить отметку первого запуска; подсказка может появиться снова.", 8000)

    def _first_run_add_folder(self) -> None:
        self._navigate_to_page(self._library_page)
        if self._library_page._choose_folder():
            self._complete_first_run()

    def _first_run_search(self) -> None:
        self._complete_first_run()
        self._focus_main_search()

    def _first_run_settings(self) -> None:
        self._complete_first_run()
        self._navigate_to_page(self._settings_page)
        self._appearance_panel.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _create_history_page(self) -> QWidget:
        """Create the history page."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(16)

        header = QLabel("History", parent=page)
        header.setProperty("sectionHeader", True)
        layout.addWidget(header)
        self._history_empty = StateBlock("История появится после первого подтверждённого воспроизведения.", page)
        self._history_empty.setWordWrap(True)
        layout.addWidget(self._history_empty)

        self._history_widget = QListWidget(parent=page)
        self._history_widget.setProperty("songsList", True)
        self._history_widget.itemClicked.connect(self._on_history_clicked)
        layout.addWidget(self._history_widget)

        return page

    def _create_artist_page(self) -> QWidget:
        """Create the artist page (placeholder for artist navigation)."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._artist_profile = self._create_artist_profile_view()
        self._artist_profile.setWindowFlags(Qt.WindowType.Widget)
        self._artist_profile.setFixedSize(600, 500)
        layout.addWidget(self._artist_profile)

        return page

    def _create_artist_profile_view(self) -> QWidget:
        """Create artist profile view widget."""
        # This would be a separate widget in a full refactor
        # For now, create a simple placeholder
        widget = QWidget(parent=self)
        widget.setProperty("artistProfileView", True)
        layout = QVBoxLayout(widget)
        layout.addWidget(QLabel("Artist profile view", parent=widget))
        return widget

    def _create_artist_view_page(self) -> QWidget:
        """Create the artist detail view page."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Create artist view widget container
        self._artist_view_container = QWidget(parent=page)
        self._artist_view_layout = QVBoxLayout(self._artist_view_container)
        self._artist_view_layout.setContentsMargins(0, 0, 0, 0)
        self._artist_view_layout.setSpacing(0)

        # Add back button
        back_btn = QPushButton("← Back", parent=self._artist_view_container)
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setFixedHeight(40)
        back_btn.setStyleSheet("""
            QPushButton {
                background-color: transparent;
                color: #ffffff;
                font-size: 14px;
                font-weight: 600;
                border: none;
                padding: 0 16px;
                text-align: left;
            }
            QPushButton:hover { color: #22c55e; }
        """)
        back_btn.clicked.connect(self._on_artist_back)
        from ui.appearance.context import apply_context_theme
        self._appearance.themeChanged.connect(lambda theme: apply_context_theme(back_btn, theme, 'appearanceArtistBack'))
        apply_context_theme(back_btn, self._appearance.theme, 'appearanceArtistBack')
        self._artist_view_layout.addWidget(back_btn)

        # Container for artist view widget
        self._artist_view_widget_container = QWidget(parent=self._artist_view_container)
        self._artist_view_widget_layout = QVBoxLayout(self._artist_view_widget_container)
        self._artist_view_widget_layout.setContentsMargins(0, 0, 0, 0)
        self._artist_view_widget_layout.setSpacing(0)
        self._artist_view_layout.addWidget(self._artist_view_widget_container, 1)

        layout.addWidget(self._artist_view_container)

        return page

    def _create_album_view_page(self) -> QWidget:
        """Create the album view page."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Create album view widget container
        self._album_view_container = QWidget(parent=page)
        self._album_view_layout = QVBoxLayout(self._album_view_container)
        self._album_view_layout.setContentsMargins(0, 0, 0, 0)
        self._album_view_layout.setSpacing(0)

        # Add back button
        back_btn = QPushButton("← Back", parent=self._album_view_container)
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setFixedHeight(40)
        back_btn.setStyleSheet("""
            QPushButton {
                background-color: transparent;
                color: #ffffff;
                font-size: 14px;
                font-weight: 600;
                border: none;
                padding: 0 16px;
                text-align: left;
            }
            QPushButton:hover { color: #22c55e; }
        """)
        back_btn.clicked.connect(self._on_album_back)
        from ui.appearance.context import apply_context_theme
        self._appearance.themeChanged.connect(lambda theme: apply_context_theme(back_btn, theme, 'appearanceAlbumBack'))
        apply_context_theme(back_btn, self._appearance.theme, 'appearanceAlbumBack')
        self._album_view_layout.addWidget(back_btn)

        # Container for album view widget
        self._album_view_widget_container = QWidget(parent=self._album_view_container)
        self._album_view_widget_layout = QVBoxLayout(self._album_view_widget_container)
        self._album_view_widget_layout.setContentsMargins(0, 0, 0, 0)
        self._album_view_widget_layout.setSpacing(0)
        self._album_view_layout.addWidget(self._album_view_widget_container, 1)

        layout.addWidget(self._album_view_container)

        return page

    def _create_playlists_page(self) -> QWidget:
        """Create the playlists page."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Create playlist list widget
        self._playlist_list_widget = PlaylistListWidget(self._user_playlist_manager, parent=page)
        self._playlist_list_widget.playlist_selected.connect(self._on_playlist_selected)
        self._playlist_list_widget.create_playlist_requested.connect(self._on_create_playlist)
        layout.addWidget(self._playlist_list_widget)

        return page

    def _create_lyrics_page(self) -> QWidget:
        """Create the lyrics page with Spotify-style widget."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Create the new Spotify-style lyrics widget
        self._lyrics_widget = LyricsWidget(parent=page)
        self._lyrics_widget.line_clicked.connect(self._on_lyrics_line_clicked)
        layout.addWidget(self._lyrics_widget)

        return page

    def _create_settings_page(self) -> QWidget:
        """Create the settings page."""
        page = QWidget(parent=self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(16)

        settings_label = QLabel("Settings", parent=page)
        settings_label.setProperty("sectionHeader", True)
        layout.addWidget(settings_label)
        from ui.appearance.controls import AppearanceSettingsPanel
        self._appearance_panel = AppearanceSettingsPanel(self._appearance, self._appearance_settings, page)
        layout.addWidget(self._appearance_panel)
        self._appearance_settings_content = page

        backend_row = QHBoxLayout()
        backend_row.addWidget(QLabel('Аудиодвижок', parent=page))
        self._audio_backend_combo = QComboBox(parent=page)
        for label, value in [('Автоматически', 'auto'), ('Совместимый (VLC/Qt)', 'legacy'),
                             ('Native для локального AAC', 'native')]:
            self._audio_backend_combo.addItem(label, value)
        from audio.backend_policy import policy
        configured = self._settings.value('audio_backend_policy', None)
        self._audio_backend_combo.setCurrentIndex(max(0, self._audio_backend_combo.findData(policy(configured))))
        self._audio_backend_combo.setToolTip('Применяется со следующего трека.')
        if 'LITEPLAYER_AUDIO_BACKEND' in os.environ:
            self._audio_backend_combo.setEnabled(False)
            self._audio_backend_combo.setToolTip('Выбор задан конфигурацией запуска.')
        self._audio_backend_combo.currentIndexChanged.connect(self._on_audio_backend_policy_changed)
        backend_row.addWidget(self._audio_backend_combo, 1)
        layout.addLayout(backend_row)

        self._gapless_cb = QCheckBox('Непрерывное воспроизведение', parent=page)
        self._gapless_cb.setChecked(self._settings.value('gapless_enabled', True, type=bool))
        self._gapless_cb.setToolTip('Для совместимых треков Native. Если подготовка не успеет, следующий трек запустится обычным способом.')
        self._gapless_cb.toggled.connect(lambda enabled: self._gapless.set_enabled(enabled))
        layout.addWidget(self._gapless_cb)

        self._discord_rpc_cb = QCheckBox("Enable Discord Rich Presence", parent=page)
        self._discord_rpc_cb.setChecked(self._discord_rpc.is_enabled())
        self._discord_rpc_cb.toggled.connect(self._on_discord_rpc_toggled)
        layout.addWidget(self._discord_rpc_cb)

        # Tray / window behaviour
        tray_header = QLabel("System Tray", parent=page)
        tray_header.setProperty("sectionHeader", True)
        layout.addWidget(tray_header)

        self._close_to_tray_cb = QCheckBox("Close window to system tray (instead of quitting)", parent=page)
        self._close_to_tray_cb.setChecked(self._close_to_tray)
        self._close_to_tray_cb.toggled.connect(self._on_close_to_tray_toggled)
        layout.addWidget(self._close_to_tray_cb)

        self._track_notify_cb = QCheckBox("Show tray notification on track change", parent=page)
        self._track_notify_cb.setChecked(True)
        self._track_notify_cb.setToolTip("Уведомления доступны, когда работает системный трей.")
        self._track_notify_cb.toggled.connect(self._on_track_notifications_toggled)
        layout.addWidget(self._track_notify_cb)

        # Crossfade settings
        crossfade_header = QLabel("Crossfade", parent=page)
        crossfade_header.setProperty("sectionHeader", True)
        layout.addWidget(crossfade_header)

        self._crossfade_cb = QCheckBox("Плавные переходы (fade-out / fade-in)", parent=page)
        self._crossfade_cb.setChecked(self._crossfade_enabled)
        self._crossfade_cb.toggled.connect(self._on_crossfade_toggled)
        layout.addWidget(self._crossfade_cb)

        crossfade_duration_layout = QHBoxLayout()
        crossfade_duration_label = QLabel("Duration (seconds):", parent=page)
        crossfade_duration_label.setProperty("secondary", True)
        crossfade_duration_layout.addWidget(crossfade_duration_label)

        self._crossfade_duration_slider = QSlider(Qt.Orientation.Horizontal, parent=page)
        self._crossfade_duration_slider.setProperty("volume", True)
        self._crossfade_duration_slider.setRange(1, 5)
        self._crossfade_duration_slider.setValue(int(self._crossfade_duration))
        self._crossfade_duration_slider.valueChanged.connect(self._on_crossfade_duration_changed)
        crossfade_duration_layout.addWidget(self._crossfade_duration_slider)

        self._crossfade_duration_value = QLabel(f"{int(self._crossfade_duration)}s", parent=page)
        self._crossfade_duration_value.setProperty("secondary", True)
        self._crossfade_duration_value.setFixedWidth(40)
        crossfade_duration_layout.addWidget(self._crossfade_duration_value)

        crossfade_duration_layout.addStretch()
        layout.addLayout(crossfade_duration_layout)

        vlc_status = "VLC equalizer: " + ("enabled" if self._eq_manager.backend() is not None else "not available (using fallback)")
        vlc_label = QLabel(vlc_status, parent=page)
        vlc_label.setProperty("secondary", True)
        layout.addWidget(vlc_label)

        reset_button = QPushButton("Восстановить настройки по умолчанию", page)
        reset_button.setAccessibleName("Восстановить настройки по умолчанию")
        reset_button.setToolTip("Сбросить оформление, громкость, режимы воспроизведения, уведомления, трей, Discord и плавные переходы; ваши треки и плейлисты сохранятся.")
        reset_button.clicked.connect(self._confirm_reset_preferences)
        layout.addWidget(reset_button)

        about_button = QPushButton("О LitePlayer и диагностика…", page)
        about_button.setAccessibleName("О LitePlayer и диагностика")
        about_button.clicked.connect(self._show_about_dialog)
        layout.addWidget(about_button)

        info_label = QLabel(
            "LitePlayer\n\n"
            "Поиск в YouTube Music; локальная библиотека и воспроизведение доступны отдельно.\n"
            "Для удалённых треков требуется сеть.\n\n"
            "Горячие клавиши:\n"
            "Space — воспроизведение/пауза (вне полей и кнопок)\n"
            "Enter — открыть или воспроизвести выделенное\n"
            "Ctrl+F / Ctrl+L — поиск\n"
            "Alt+Left / Alt+Right — назад / вперёд\n"
            "Delete — удалить выделенное в очереди или плейлисте\n"
            "Alt+Up / Alt+Down — переместить строку\n"
            "Menu / Shift+F10 — контекстное меню",
            parent=page
        )
        info_label.setProperty("secondary", True)
        layout.addWidget(info_label)
        layout.addStretch()

        scroll = QScrollArea(self)
        scroll.setObjectName("appearanceSettingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self._apply_styles()
        return scroll

    def _confirm_reset_preferences(self) -> None:
        reply = QMessageBox.question(
            self, "Восстановить настройки",
            "Вернуть настройки оформления и воспроизведения по умолчанию? "
            "Избранное, история, плейлисты, библиотека и очередь сохранятся.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._reset_preferences()

    def _reset_preferences(self) -> bool:
        """Reset only the explicit preference allowlist; preserve content and session keys."""
        from PyQt6.QtCore import QSettings as QtSettings
        from ui.appearance.settings import KEYS
        from ui.appearance.state import AppearanceState

        defaults = {"volume": 80, "muted": False, "shuffle": False,
                    "repeat_mode": REPEAT_OFF, "close_to_tray": True,
                    "track_notifications": True}
        touched = (*defaults, *KEYS.values())
        previous = {key: (self._settings.contains(key), self._settings.value(key)) for key in touched}

        def restore_settings() -> None:
            for key, (existed, value) in previous.items():
                if existed:
                    self._settings.setValue(key, value)
                else:
                    self._settings.remove(key)
            self._settings.sync()

        try:
            for key, value in defaults.items():
                self._settings.setValue(key, value)
            for key in KEYS.values():
                self._settings.remove(key)
            self._settings.sync()
            if self._settings.status() != QtSettings.Status.NoError:
                raise OSError("QSettings sync failed")
            # The JSON writer preserves unrelated keys, including Genius credentials
            # and equalizer settings. It refuses damaged JSON and writes atomically.
            update_config_file(user_config_path(), {
                "crossfade": {"enabled": False, "duration": 3.0},
                "discord_rpc_enabled": False,
            })
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            restore_settings()
            logger.warning("Cannot reset preferences: %s", exc)
            self.statusBar().showMessage("Не удалось сохранить сброс настроек; прежние значения сохранены.", 8000)
            return False

        self._appearance.set_state(AppearanceState())
        self._appearance_panel.sync_controls()
        with QSignalBlocker(self._player_bar.volume_slider):
            self._player_bar.set_volume(80)
        self._engine.set_volume(0.8)
        self._is_muted = False
        self._engine.set_muted(False)
        self._player_bar.set_muted(False)
        self._on_shuffle_toggled(False)
        self._repeat_mode = REPEAT_OFF
        self._player_bar.set_repeat(REPEAT_OFF)
        self._update_queue_widget()
        self._close_to_tray = True
        self._track_notifications = True
        with QSignalBlocker(self._close_to_tray_cb):
            self._close_to_tray_cb.setChecked(True)
        with QSignalBlocker(self._track_notify_cb):
            self._track_notify_cb.setChecked(True)
        self._stop_crossfade_timer()
        self._crossfade_enabled = False
        self._crossfade_duration = 3.0
        with QSignalBlocker(self._crossfade_cb):
            self._crossfade_cb.setChecked(False)
        with QSignalBlocker(self._crossfade_duration_slider):
            self._crossfade_duration_slider.setValue(3)
        self._crossfade_duration_value.setText("3s")
        self._discord_rpc.set_enabled(False)
        with QSignalBlocker(self._discord_rpc_cb):
            self._discord_rpc_cb.setChecked(False)
        self.statusBar().showMessage("Настройки восстановлены по умолчанию. Ваши данные сохранены.", 6000)
        return True

    def _diagnostics_text(self) -> str:
        """Allowlisted local facts only: never inspect track URLs, config or logs."""
        from PyQt6.QtCore import QT_VERSION_STR, PYQT_VERSION_STR
        from utils.paths import data_root, logs_dir
        try:
            version = importlib.metadata.version("liteplayer")
        except importlib.metadata.PackageNotFoundError:
            version = "development"
        return "\n".join((
            f"LitePlayer {version}",
            f"OS: {platform.system()} {platform.release()}",
            f"Python: {platform.python_version()}",
            f"Qt: {QT_VERSION_STR}; PyQt: {PYQT_VERSION_STR}",
            f"Audio backend: {self._engine.backend}",
            f"Database schema: {DatabaseManager.SCHEMA_VERSION}",
            f"MPRIS active: {'yes' if self._mpris is not None else 'no'}",
            f"Temporary profile: {'yes' if self._temporary_profile else 'no'}",
            f"Data folder: {data_root()}",
            f"Settings file: {self._settings.fileName()}",
            f"Logs folder: {logs_dir()}",
        ))

    def _create_about_dialog(self) -> QDialog:
        from utils.paths import data_root, logs_dir
        dialog = QDialog(self)
        dialog.setWindowTitle("О LitePlayer")
        dialog.setMinimumWidth(480)
        layout = QVBoxLayout(dialog)
        info = QLabel(self._diagnostics_text(), dialog)
        info.setObjectName("aboutDiagnostics")
        info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.setWordWrap(True)
        layout.addWidget(info)
        help_label = QLabel("Поиск: YouTube Music. Локальные файлы работают без сети; удалённым трекам требуется соединение.", dialog)
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        if self._temporary_profile:
            notice = StateBlock("Временный профиль: изменения удалятся после выхода и не перенесутся в основной профиль автоматически.", dialog)
            notice.setWordWrap(True)
            layout.addWidget(notice)
        status = StateBlock(parent=dialog)
        status.setWordWrap(True)
        layout.addWidget(status)
        actions = QHBoxLayout()
        copy_button = QPushButton("Копировать диагностику", dialog)
        copy_button.clicked.connect(lambda: QApplication.clipboard().setText(info.text()))
        actions.addWidget(copy_button)

        def open_folder(path: Path) -> None:
            if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                status.setText("Не удалось открыть папку. Путь указан выше.")

        for label, path in (("Открыть профиль", data_root()), ("Открыть логи", logs_dir())):
            button = QPushButton(label, dialog)
            button.clicked.connect(lambda _checked=False, folder=path: open_folder(folder))
            actions.addWidget(button)
        close_button = QPushButton("Закрыть", dialog)
        close_button.clicked.connect(dialog.accept)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        return dialog

    def _show_about_dialog(self) -> None:
        dialog = self._create_about_dialog()
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def set_temporary_profile(self) -> None:
        """Keep recovery mode visible even after transient status messages expire."""
        self._temporary_profile = True
        self.setWindowTitle("LitePlayer — временный профиль")
        indicator = QLabel("Временный профиль · данные удалятся при выходе", self)
        indicator.setAccessibleName("Временный профиль: изменения не сохранятся после выхода")
        self.statusBar().addPermanentWidget(indicator)
        self._temporary_profile_indicator = indicator

    def _create_queue_panel(self) -> QFrame:
        """Create the queue panel."""
        panel = QFrame(parent=self)
        panel.setProperty("queuePanel", True)
        panel.setFixedWidth(300)

        queue_layout = QVBoxLayout(panel)
        queue_layout.setContentsMargins(14, 14, 14, 14)
        queue_layout.setSpacing(8)

        queue_header = QHBoxLayout()
        queue_title = QLabel("Queue", parent=panel)
        queue_title.setProperty("sectionHeader", True)
        clear_queue_btn = QPushButton("Далее ×", parent=panel)
        clear_queue_btn.setProperty("smallButton", True)
        clear_queue_btn.setAccessibleName("Очистить предстоящие треки")
        clear_queue_btn.setToolTip("Очистить далее, сохранив текущий трек")
        clear_queue_btn.clicked.connect(self._on_clear_upcoming)
        self._queue_undo_btn = QPushButton("Отменить", parent=panel)
        self._queue_undo_btn.setProperty("smallButton", True)
        self._queue_undo_btn.setAccessibleName("Отменить последнее удаление из очереди")
        self._queue_undo_btn.setToolTip("Вернуть очередь после последнего удаления или замены")
        self._queue_undo_btn.setEnabled(False)
        self._queue_undo_btn.clicked.connect(self._undo_queue_action)
        queue_header.addWidget(queue_title)
        queue_header.addStretch()
        queue_header.addWidget(clear_queue_btn)
        queue_header.addWidget(self._queue_undo_btn)
        queue_layout.addLayout(queue_header)

        self._queue_panel_empty = StateBlock("Очередь пуста. Добавьте трек из поиска или библиотеки.", panel)
        self._queue_panel_empty.setWordWrap(True)
        self._queue_panel_empty.apply_theme(self._appearance.theme)
        self._appearance.themeChanged.connect(self._queue_panel_empty.apply_theme)
        queue_layout.addWidget(self._queue_panel_empty)
        self._queue_model.modelReset.connect(self._update_queue_panel_empty)
        self._queue_model.rowsInserted.connect(self._update_queue_panel_empty)
        self._queue_model.rowsRemoved.connect(self._update_queue_panel_empty)

        self._queue_widget = QueueView(self._queue_model, panel)
        self._queue_widget.setProperty("queueList", True)
        self._connect_queue_view(self._queue_widget)
        queue_layout.addWidget(self._queue_widget)

        self._log_toggle = QPushButton("Debug log")
        self._log_toggle.setProperty("smallButton", True)
        self._log_toggle.setCheckable(True)
        self._log_toggle.setChecked(False)
        self._log_toggle.toggled.connect(self._on_log_toggled)
        queue_layout.addWidget(self._log_toggle)

        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumBlockCount(100)
        self._log.setMaximumHeight(130)
        self._log.setProperty("log", True)
        self._log.hide()
        queue_layout.addWidget(self._log)

        self._update_queue_panel_empty()

        return panel

    def _update_queue_panel_empty(self, *_args) -> None:
        self._queue_panel_empty.setVisible(self._queue_model.rowCount() == 0)

    def _apply_styles(self) -> None:
        """Apply stylesheet to the window."""
        from ui.appearance.surfaces import window_stylesheet, theme_palette
        # Keep the established global geometry stylesheet stable. Replacing it
        # invalidates Qt's ancestor style caches for every migrated consumer.
        # Only the remaining legacy pages need the mode-dependent fallback.
        base = get_default_stylesheet()
        if self.styleSheet() != base:
            self.setStyleSheet(base)
        style = window_stylesheet(self._appearance.state.mode)
        for name in ('_appearance_settings_content', '_favorites_page', '_history_page', '_artist_page'):
            page = getattr(self, name, None)
            if page is not None and page.styleSheet() != style:
                page.setStyleSheet(style)
        from ui.appearance import AppearanceState, resolve_theme
        palette = theme_palette(resolve_theme(AppearanceState(self._appearance.state.mode)))
        if self.palette() != palette:
            self.setPalette(palette)

    def _setup_system_tray(self) -> None:
        """Setup system tray icon with context menu and Previous/PlayPause/Next controls."""
        self._tray_icon = QSystemTrayIcon(parent=self)

        # Set icon - use standard media icon if no custom icon available
        icon = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay)
        self._tray_icon.setIcon(icon)
        self._tray_icon.setToolTip("LitePlayer")

        # Create context menu
        tray_menu = QMenu(self)

        # Show/Hide action
        self._show_hide_action = tray_menu.addAction("Show / Hide")
        self._show_hide_action.triggered.connect(self._toggle_window_visibility)

        tray_menu.addSeparator()

        # Playback controls — FULL set: Previous / Play-Pause / Next
        self._prev_track_action = tray_menu.addAction("⏮ Previous Track")
        self._prev_track_action.triggered.connect(self._on_prev_clicked)

        self._play_pause_action = tray_menu.addAction("▶ Play")
        self._play_pause_action.triggered.connect(self._command_toggle)

        self._next_track_action = tray_menu.addAction("⏭ Next Track")
        self._next_track_action.triggered.connect(self._on_next_clicked)

        # Separator
        tray_menu.addSeparator()

        # Exit action
        exit_action = tray_menu.addAction("Quit LitePlayer")
        exit_action.triggered.connect(self._quit_application)

        self._tray_icon.setContextMenu(tray_menu)

        # Connect activation (click) handler
        self._tray_icon.activated.connect(self._on_tray_icon_activated)

        # Show tray icon only when supported
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_icon.show()

    def _on_tray_icon_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """Handle tray icon activation (clicks)."""
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            # Left click - toggle window visibility
            if self.isVisible():
                self.hide()
                self._show_hide_action.setText("Показать")
            else:
                self.showNormal()
                self.raise_()
                self.activateWindow()
                self._show_hide_action.setText("Скрыть")

    def _toggle_window_visibility(self) -> None:
        """Toggle window visibility from tray menu."""
        if self.isVisible():
            self.hide()
            self._show_hide_action.setText("Показать")
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()
            self._show_hide_action.setText("Скрыть")

    def _update_tray_play_pause_state(self, is_playing: bool) -> None:
        """Update tray menu play/pause action text based on playback state."""
        self._play_pause_action.setText("Pause" if is_playing else "Play")

    def _quit_application(self) -> None:
        """Quit application completely."""
        self._tray_icon.hide()
        self._cleanup_and_quit()

    # Event handlers
    def _navigation_page_name(self, page: QWidget) -> str:
        pages = (
            ("dashboard", self._dashboard_page), ("library", self._library_page),
            ("favorites", self._favorites_page), ("history", self._history_page),
            ("playlists", self._playlists_page), ("album", self._album_view_page),
            ("artist", self._artist_view_page), ("recommendations", self._recommendations_page),
            ("queue", self._queue_page), ("settings", self._settings_page),
            ("lyrics", self._lyrics_page), ("artist_home", self._artist_page),
        )
        if page is self._current_playlist_page and page is not None:
            return "playlist"
        return next((name for name, widget in pages if page is widget), "dashboard")

    def _navigation_view(self, page: str):
        if page == "dashboard":
            return getattr(self._spotify_search, "_scroll_area", None)
        if page == "album":
            return getattr(self._album_view, "content_scroll", None)
        if page == "artist":
            return getattr(self._artist_view, "content_scroll", None)
        if page == "playlist" and self._current_playlist_page is not None:
            return self._current_playlist_page._tracks_list
        if page == "playlists":
            return getattr(self._playlist_list_widget, "_scroll_area", None)
        if page == "queue":
            return self._queue_page.view
        if page == "library":
            return (self._library_page.table, self._library_page.album_list,
                    self._library_page.artist_list, self._library_page.folder_list)[self._library_page.tabs.currentIndex()]
        if page == "favorites":
            return self._favorites_widget
        if page == "history":
            return self._history_widget
        widget = {"recommendations": self._recommendations_page,
                  "settings": self._settings_page, "lyrics": self._lyrics_page}.get(page)
        return widget.findChild(QScrollArea) if widget is not None else None

    def _capture_navigation_entry(self) -> _NavigationEntry:
        page = self._navigation_page_name(self._stacked_widget.currentWidget())
        data: dict = {}
        entity = ""
        tab = ""
        if page == "artist":
            data = self._displayed_artist_data
            entity = str(data.get("local_artist") or data.get("browse_id") or data.get("name") or "")
        elif page == "album":
            data = self._displayed_album_data
            local_key = data.get("local_album_key")
            entity = ("local:" + "\x1f".join(local_key) if local_key else
                      str(data.get("browse_id") or data.get("title") or ""))
        elif page == "playlist":
            entity = str(self._current_playlist_page._playlist.id)
        elif page == "dashboard":
            data = {"query": self._dashboard_search.text()}
            tab = self._spotify_search._current_tab
        elif page == "library":
            data = {"filter": self._library_page.filter.text()}
            tab = str(self._library_page.tabs.currentIndex())
        payload = tuple((key, value) for key, value in data.items()
                        if key in {"query", "filter", "local_artist", "local_album_key",
                                   "browse_id", "artist_browse_id", "name", "title", "artist", "cover_url", "year"}
                        and isinstance(value, (str, tuple)))
        view = self._navigation_view(page)
        bar = view.verticalScrollBar() if view is not None else None
        index = view.currentIndex() if view is not None and hasattr(view, "currentIndex") else None
        return _NavigationEntry(page, entity, payload, bar.value() if bar else 0, tab,
                                index.row() if index is not None and index.isValid() else -1)

    def _update_navigation_controls(self) -> None:
        if not hasattr(self, "_nav_back_button"):
            return
        pending = self._navigation_pending is not None
        self._nav_back_button.setEnabled(not pending and self._navigation_index > 0)
        self._nav_forward_button.setEnabled(
            not pending and 0 <= self._navigation_index < len(self._navigation_history) - 1)

    def _record_navigation(self, origin: _NavigationEntry, destination: _NavigationEntry) -> None:
        if self._navigation_index < 0:
            self._navigation_history = [origin]
            self._navigation_index = 0
        self._navigation_history[self._navigation_index] = origin
        if (origin.page, origin.entity) == (destination.page, destination.entity):
            self._update_navigation_controls()
            return
        del self._navigation_history[self._navigation_index + 1:]
        self._navigation_history.append(destination)
        if len(self._navigation_history) > 64:
            del self._navigation_history[:len(self._navigation_history) - 64]
        self._navigation_index = len(self._navigation_history) - 1
        self._update_navigation_controls()

    def _restore_navigation_context(self, entry: _NavigationEntry) -> None:
        payload = dict(entry.payload)
        expected_index = self._navigation_index
        if entry.page == "dashboard":
            if self._dashboard_search.text() != payload.get("query", ""):
                self._dashboard_search.setText(payload.get("query", ""))
            if entry.tab and self._spotify_search._current_tab != entry.tab:
                self._spotify_search._on_tab_clicked(entry.tab)
        elif entry.page == "library":
            if self._library_page.filter.text() != payload.get("filter", ""):
                self._library_page.filter.setText(payload.get("filter", ""))
            if entry.tab:
                self._library_page.tabs.setCurrentIndex(int(entry.tab))

        def restore():
            if (self._navigation_index != expected_index
                    or self._navigation_index >= len(self._navigation_history)
                    or self._navigation_history[self._navigation_index] != entry):
                return
            view = self._navigation_view(entry.page)
            if view is None:
                return
            if entry.selection >= 0 and hasattr(view, "model"):
                model = view.model()
                if model is not None and entry.selection < model.rowCount():
                    view.setCurrentIndex(model.index(entry.selection, 0))
            view.verticalScrollBar().setValue(entry.scroll)

        QTimer.singleShot(0, restore)
        if entry.scroll:
            QTimer.singleShot(40, restore)

    def _finish_navigation_restore(self, index: int, entry: _NavigationEntry, page: QWidget) -> None:
        self._navigation_pending = None
        self._navigate_to_page(page, record=False)
        self._navigation_index = index
        self._update_navigation_controls()
        self._restore_navigation_context(entry)

    def _restore_navigation_entry(self, index: int, entry: _NavigationEntry) -> None:
        page = entry.page
        payload = dict(entry.payload)
        if page == "artist":
            displayed = self._displayed_artist_data
            displayed_id = str(displayed.get("local_artist") or displayed.get("browse_id") or displayed.get("name") or "")
            if self._artist_view is not None and displayed_id == entry.entity:
                self._finish_navigation_restore(index, entry, self._artist_view_page)
                return
            self._navigation_pending = (index, entry)
            self._update_navigation_controls()
            if payload.get("local_artist"):
                name = str(payload["local_artist"])
                if self._library_page.artists.get(name):
                    self._open_local_artist(name)
                else:
                    self._navigation_pending = None
                    self._update_navigation_controls()
                    self.statusBar().showMessage("Исполнитель больше недоступен", 5000)
            elif payload.get("browse_id"):
                self._on_spotify_artist_selected(str(payload["browse_id"]), payload)
            else:
                self._navigation_pending = None
                self._update_navigation_controls()
            return
        if page == "album":
            displayed = self._displayed_album_data
            local_key = displayed.get("local_album_key")
            displayed_id = ("local:" + "\x1f".join(local_key) if local_key else
                            str(displayed.get("browse_id") or displayed.get("title") or ""))
            if self._album_view is not None and displayed_id == entry.entity:
                self._finish_navigation_restore(index, entry, self._album_view_page)
                return
            self._navigation_pending = (index, entry)
            self._update_navigation_controls()
            if payload.get("local_album_key"):
                key = tuple(payload["local_album_key"])
                tracks = self._library_page.albums.get(key, [])
                if tracks and len(tracks) <= 200:
                    self._open_local_album(key)
                else:
                    self._navigation_pending = None
                    self._update_navigation_controls()
                    self.statusBar().showMessage("Альбом больше недоступен", 5000)
            elif payload.get("browse_id"):
                self._on_spotify_album_selected(payload)
            else:
                self._navigation_pending = None
                self._update_navigation_controls()
            return
        if page == "playlist":
            playlist = self._user_playlist_manager.get_playlist(int(entry.entity))
            if playlist is None:
                self.statusBar().showMessage("Плейлист больше недоступен", 5000)
                return
            self._show_playlist_page(playlist, record=False)
            self._finish_navigation_restore(index, entry, self._current_playlist_page)
            return
        widget = {"dashboard": self._dashboard_page, "library": self._library_page,
                  "favorites": self._favorites_page, "history": self._history_page,
                  "playlists": self._playlists_page, "album": self._album_view_page,
                  "artist": self._artist_view_page, "recommendations": self._recommendations_page,
                  "queue": self._queue_page, "settings": self._settings_page,
                  "lyrics": self._lyrics_page, "artist_home": self._artist_page}[page]
        self._finish_navigation_restore(index, entry, widget)

    def _step_navigation(self, direction: int) -> None:
        if self._navigation_pending is not None:
            return
        index = self._navigation_index + direction
        if not 0 <= index < len(self._navigation_history):
            return
        current = self._capture_navigation_entry()
        if (current.page, current.entity) == (
                self._navigation_history[self._navigation_index].page,
                self._navigation_history[self._navigation_index].entity):
            self._navigation_history[self._navigation_index] = current
        self._restore_navigation_entry(index, self._navigation_history[index])

    def _navigate_back(self) -> None:
        self._step_navigation(-1)

    def _navigate_forward(self) -> None:
        self._step_navigation(1)

    def _navigate_to_page(self, page: QWidget, *, record: bool = True,
                          origin: _NavigationEntry | None = None) -> None:
        if not hasattr(self, "_navigation_index"):
            self._album_generation = getattr(self, "_album_generation", 0) + 1
            self._artist_generation = getattr(self, "_artist_generation", 0) + 1
            self._stacked_widget.setCurrentWidget(page)
            return
        previous = origin or self._capture_navigation_entry()
        if record:
            self._navigation_pending = None
        self._album_generation = getattr(self, "_album_generation", 0) + 1
        self._artist_generation = getattr(self, "_artist_generation", 0) + 1
        self._stacked_widget.setCurrentWidget(page)
        if record:
            self._record_navigation(previous, self._capture_navigation_entry())
        if page is getattr(self, "_recommendations_page", None) and record:
            self._refresh_recommendations()

    def _on_page_changed(self, index: int) -> None:
        page = self._stacked_widget.widget(index)
        for button, target in getattr(self, "_nav_pages", {}).items():
            button.setChecked(page is target or (
                target is self._playlists_page and page is self._current_playlist_page))
        self._update_navigation_controls()

    def _on_backend_capabilities(self) -> None:
        bar = getattr(self, "_player_bar", None)
        slider = getattr(bar, "progress_slider", None)
        if slider is not None:
            slider.setEnabled(self._engine.backend != "native" or self._engine.can_seek_current())

    def _on_backend_changed(self, backend: str) -> None:
        self._on_backend_capabilities()
        bar = getattr(self, "_player_bar", None)
        if bar is not None:
            for control in (getattr(bar, "_volume", None), getattr(bar, "_mute_btn", None)):
                if control is not None:
                    control.setEnabled(True)
                    control.setToolTip("")
        transport_backend = ("vlc" if getattr(self._engine, "_use_vlc", False) else "qt") if backend == "native" else backend
        preparation = getattr(getattr(self, "_streamer", None), "preparation", None)
        if preparation is not None:
            from services.playback_preparation import FORMAT_PROFILE
            preparation.profile = transport_backend + "|" + FORMAT_PROFILE
        if hasattr(self, '_library_service'):
            self._library_service.scanner.extensions = backend_extensions(transport_backend)
            if hasattr(self, '_library_page'):
                self._library_page.update_formats()
        if getattr(self, "_eq_dialog", None) is not None:
            self._eq_dialog.set_dsp_available(backend == "vlc" and self._eq_manager.vlc_dsp_available())

    def _on_audio_backend_policy_changed(self, _index: int) -> None:
        value = self._audio_backend_combo.currentData()
        self._settings.setValue('audio_backend_policy', value)
        self._engine.set_backend_policy(value)

    @product_transition()
    def _on_shuffle_toggled(self, enabled: bool) -> None:
        self._clear_queue_undo()
        self._shuffle = bool(enabled)
        self._playlist.reset_shuffle()
        self._player_bar.set_shuffle(self._shuffle)
        self._settings.setValue("shuffle", self._shuffle)
        self._schedule_next_prefetch()
        self._update_queue_widget()
        self._save_queue_state()

    @product_transition()
    def _on_repeat_clicked(self) -> None:
        self._repeat_mode = (self._repeat_mode + 1) % 3
        self._player_bar.set_repeat(self._repeat_mode)
        self._settings.setValue("repeat_mode", self._repeat_mode)
        self._schedule_next_prefetch()
        self._update_queue_widget()

    def _on_log_toggled(self, visible: bool) -> None:
        self._log.setVisible(visible)
        self._log_toggle.setText("Hide debug log" if visible else "Debug log")

    def _show_equalizer_dialog(self) -> None:
        """Show the equalizer dialog with the new EqualizerWidget."""
        if not hasattr(self, '_eq_dialog') or self._eq_dialog is None:
            self._eq_dialog = EqualizerWidget(self._eq_manager, parent=self)
        self._eq_dialog.set_dsp_available(self._eq_manager.vlc_dsp_available())
        self._eq_dialog.show()
        self._eq_dialog.raise_()
        self._eq_dialog.activateWindow()

    def _update_vlc_position(self) -> None:
        """Legacy shim. Position polling is now handled inside AudioEngine.

        Kept as an empty method so any leftover references don't AttributeError.
        """
        return

    def _on_spotify_track_selected(self, track_data: dict) -> None:
        """Handle track selection from Spotify search widget."""
        self._play_track_from_data(track_data)

    def _on_spotify_add_to_playlist(self, track_data: dict) -> None:
        """Handle add to playlist from Spotify search widget."""
        playlists = self._user_playlist_manager.get_all_playlists()

        if not playlists:
            # No playlists exist, offer to create one
            reply = QInputDialog.getText(
                self,
                "Create Playlist",
                "No playlists exist. Create a new playlist:",
            )
            if reply[0] and reply[1]:
                name = reply[0].strip()
                if name:
                    playlist_id = self._user_playlist_manager.create_playlist(name)
                    if playlist_id:
                        self._add_track_data_to_playlist(playlist_id, track_data)
            return

        # Create menu with existing playlists
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: 1px solid #3a3a3a;
            }
            QMenu::item {
                padding: 8px 20px;
            }
            QMenu::item:selected {
                background-color: #3ddc84;
                color: #141414;
            }
        """)

        # Add option to create new playlist
        create_action = menu.addAction("+ Create New Playlist")
        create_action.triggered.connect(lambda: self._create_playlist_and_add_track_data(track_data))

        menu.addSeparator()

        # Add existing playlists
        for playlist in playlists:
            action = menu.addAction(playlist.name)
            action.triggered.connect(lambda checked, p=playlist: self._add_track_data_to_playlist(p.id, track_data))

        try:
            menu.exec(QCursor.pos())
        finally:
            menu.deleteLater()

    def _create_playlist_and_add_track_data(self, track_data: dict) -> None:
        """Create a new playlist and add track data to it."""
        name, ok = QInputDialog.getText(
            self,
            "Create Playlist",
            "Enter playlist name:"
        )
        if ok and name.strip():
            playlist_id = self._user_playlist_manager.create_playlist(name.strip())
            if playlist_id:
                self._add_track_data_to_playlist(playlist_id, track_data)

    def _add_track_data_to_playlist(self, playlist_id: int, track_data: dict) -> None:
        """Add track data to a specific playlist."""
        success = self._user_playlist_manager.add_track_to_playlist(playlist_id, track_data)
        if success:
            self._append_log(f"Added '{track_data.get('title', 'Unknown')}' to playlist")
            # Refresh playlist widget if it's visible
            if hasattr(self, '_playlist_list_widget'):
                self._playlist_list_widget.refresh()
        else:
            self._append_log("Не удалось добавить трек: он уже есть или запись недоступна")

    def _on_spotify_album_selected(self, album_data: dict) -> None:
        """Handle album selection from Spotify search widget."""
        if album_data.get("local_album_key"):
            self._open_local_album(tuple(album_data["local_album_key"]))
            return
        browse_id = (album_data.get("browse_id") or album_data.get("browseId") or
                     album_data.get("audioPlaylistId") or album_data.get("video_id") or
                     album_data.get("videoId") or "")
        pending = self._navigation_pending
        restoring = pending is not None and pending[1].page == "album" and pending[1].entity == str(browse_id)
        if not restoring:
            self._navigation_pending = None
            self._album_origin = self._capture_navigation_entry()
        self._album_generation = getattr(self, '_album_generation', 0) + 1
        generation = self._album_generation
        self._pending_detail_requests.pop("album", None)
        # Store current album data
        self._current_album_data = album_data

        # Get the browse_id with multiple fallback options
        if not browse_id:
            self._append_log("Failed to load album: No valid ID found")
            self._set_search_status("Не удалось открыть альбом: отсутствует идентификатор.")
            return

        if any(getattr(worker, "_detail_kind", None) == "album" for worker in self._worker_threads):
            self._pending_detail_requests["album"] = (generation, dict(album_data))
            return

        self._set_search_status("Загрузка альбома…", loading=True)
        # Fetch album tracks using yt-dlp
        self._append_log(f"Loading album: {album_data.get('title', 'Unknown')} (ID: {browse_id})")

        # Use background thread to fetch album info
        from PyQt6.QtCore import pyqtSlot

        class AlbumFetchWorker(QThread):
            result_ready = pyqtSignal(dict)

            def __init__(self, album_url_or_id: str):
                super().__init__()
                self.album_url_or_id = album_url_or_id

            def run(self):
                try:
                    album_info = fetch_album_tracks(self.album_url_or_id)
                    self.result_ready.emit(album_info)
                except Exception as e:
                    logger.error(f"Failed to fetch album: {e}")
                    self.result_ready.emit({})

        worker = AlbumFetchWorker(browse_id)
        worker._detail_kind = "album"
        worker.result_ready.connect(lambda result, token=generation: self._accept_album_result(token, result))
        self._worker_threads.append(worker)
        worker.finished.connect(lambda finished_worker=worker: self._cleanup_worker(finished_worker))
        worker.start()

    def _accept_album_result(self, generation: int, result: dict) -> None:
        if getattr(self, '_shutdown_started', False) or generation != self._album_generation:
            return
        self._on_album_fetch_completed(result)

    @pyqtSlot(dict)
    def _on_album_fetch_completed(self, album_info: dict) -> None:
        """Handle completion of album fetch."""
        if getattr(self, "_shutdown_started", False):
            return
        if not album_info or album_info.get('title') == 'Error':
            self._append_log("Failed to load album: " + str((album_info or {}).get("error", "")))
            self._set_search_status("Не удалось загрузить альбом. Повторите попытку.")
            if self._navigation_pending is not None and self._navigation_pending[1].page == "album":
                self._navigation_pending = None
                self._update_navigation_controls()
            return
        self._set_search_status("")

        # Create AlbumInfo object
        album_info_obj = AlbumInfo(
            title=album_info['title'],
            artist=album_info['artist'],
            cover_url=album_info['cover_url'],
            year=album_info['year'],
            track_count=album_info['track_count'],
            tracks=album_info['tracks'],
        )

        # Clear previous album view if exists
        if self._album_view:
            self._album_view.deleteLater()

        # Create album view widget
        self._album_view = AlbumViewWidget()
        self._album_view.set_album(album_info_obj)
        self._album_view.bind_appearance(self)

        # Connect signals
        self._album_view.play_all_requested.connect(self._on_album_play_all)
        self._album_view.play_next_requested.connect(self._play_album_next)
        self._album_view.track_next_requested.connect(self._play_search_track_next)
        self._album_view.add_all_requested.connect(self._on_album_add_all)
        self._album_view.track_selected.connect(self._on_spotify_track_selected)
        self._album_view.add_track_requested.connect(self._add_search_track_to_queue)
        self._album_view.back_requested.connect(self._on_album_back)
        self._album_view.artist_requested.connect(self._on_album_artist_requested)

        # Add to container
        # Clear previous widget from container
        while self._album_view_widget_layout.count():
            item = self._album_view_widget_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self._album_view_widget_layout.addWidget(self._album_view)
        self._appearance_settings.background.renderer.add_canvases([self._album_view])

        # Switch to album view page
        self._displayed_album_data = dict(self._current_album_data or {},
                                          title=album_info["title"], artist=album_info["artist"])
        if album_info.get("artist_browse_id"):
            self._displayed_album_data["artist_browse_id"] = album_info["artist_browse_id"]
        artist_name = self._displayed_album_data["artist"]
        can_open_artist = bool(self._displayed_album_data.get("artist_browse_id") or
                               (self._displayed_album_data.get("local_album_key") and
                                artist_name in self._library_page.artists))
        self._album_view.set_artist_navigable(can_open_artist)
        pending = self._navigation_pending
        entry = self._capture_navigation_entry() if self._stacked_widget.currentWidget() is self._album_view_page else None
        displayed_id = ("local:" + "\x1f".join(self._displayed_album_data["local_album_key"])
                        if self._displayed_album_data.get("local_album_key") else
                        str(self._displayed_album_data.get("browse_id") or self._displayed_album_data.get("title") or ""))
        if pending is not None and pending[1].page == "album" and pending[1].entity == displayed_id:
            self._finish_navigation_restore(pending[0], pending[1], self._album_view_page)
        else:
            self._navigate_to_page(self._album_view_page, origin=self._album_origin or entry)
        self._album_origin = None

        self._append_log(f"Loaded album: {album_info['title']} with {album_info['track_count']} tracks")

    def _on_album_play_all(self, tracks: list) -> None:
        if tracks:
            self._play_all_tracks(tracks)

    def _on_album_add_all(self, tracks: list) -> None:
        """Handle add all from album view."""
        if not tracks:
            return

        for data in tracks:
            self._add_search_track_to_queue(data)

    def _on_album_back(self) -> None:
        """Handle back button from album view."""
        if not hasattr(self, "_navigation_index"):
            self._album_generation = getattr(self, "_album_generation", 0) + 1
            getattr(self, "_pending_detail_requests", {}).pop("album", None)
            self._stacked_widget.setCurrentIndex(self._stacked_widget.indexOf(self._dashboard_page))
            return
        if self._navigation_index > 0:
            self._navigate_back()
        else:
            self._navigate_to_page(self._dashboard_page)

    def _on_album_artist_requested(self) -> None:
        data = self._displayed_album_data
        name = str(data.get("artist") or "")
        if data.get("local_album_key") and name in self._library_page.artists:
            self._open_local_artist(name)
        elif data.get("artist_browse_id"):
            self._on_spotify_artist_selected(str(data["artist_browse_id"]),
                                             {"browse_id": str(data["artist_browse_id"]), "name": name})

    def _on_spotify_artist_play(self, artist_name: str) -> None:
        """Handle artist play request from Spotify search."""
        # Search for artist and play top tracks
        self._streamer.search_artist(artist_name)

    def _on_spotify_artist_selected(self, artist_id: str, artist_data: dict) -> None:
        """Handle artist selection from Spotify search for navigation."""
        pending = self._navigation_pending
        restoring = pending is not None and pending[1].page == "artist" and pending[1].entity == str(artist_id)
        if not restoring:
            self._navigation_pending = None
            self._artist_origin = self._capture_navigation_entry()
        self._artist_generation = getattr(self, '_artist_generation', 0) + 1
        generation = self._artist_generation
        self._pending_detail_requests.pop("artist", None)
        if any(getattr(worker, "_detail_kind", None) == "artist" for worker in self._worker_threads):
            self._pending_detail_requests["artist"] = (generation, (artist_id, dict(artist_data)))
            return
        # Store current artist data
        self._current_artist_data = artist_data

        self._set_search_status("Загрузка артиста…", loading=True)
        # Fetch artist details (top tracks and albums)
        self._append_log(f"Loading artist: {artist_data.get('name', 'Unknown')}")

        # Use background thread to fetch artist info
        from PyQt6.QtCore import pyqtSlot

        class ArtistFetchWorker(QThread):
            result_ready = pyqtSignal(dict)

            def __init__(self, artist_id: str, artist_data: dict):
                super().__init__()
                self.artist_id = artist_id
                self.artist_data = artist_data

            def run(self):
                try:
                    artist_info = fetch_artist_details(self.artist_id)
                    self.result_ready.emit(artist_info)
                except Exception as e:
                    logger.error(f"Failed to fetch artist: {e}")
                    self.result_ready.emit({})

        worker = ArtistFetchWorker(artist_id, artist_data)
        worker._detail_kind = "artist"
        worker.result_ready.connect(lambda result, token=generation: self._accept_artist_result(token, result))
        self._worker_threads.append(worker)
        worker.finished.connect(lambda finished_worker=worker: self._cleanup_worker(finished_worker))
        worker.start()

    def _accept_artist_result(self, generation: int, result: dict) -> None:
        if getattr(self, '_shutdown_started', False) or generation != self._artist_generation:
            return
        self._on_artist_fetch_completed(result)

    @pyqtSlot(dict)
    def _on_artist_fetch_completed(self, artist_info: dict) -> None:
        """Handle completion of artist fetch."""
        if getattr(self, "_shutdown_started", False):
            return
        if not artist_info or (artist_info.get('name') == 'Unknown Artist' and not artist_info.get('local')):
            self._append_log("Failed to load artist")
            self._set_search_status("Не удалось загрузить артиста. Повторите попытку.")
            if self._navigation_pending is not None and self._navigation_pending[1].page == "artist":
                self._navigation_pending = None
                self._update_navigation_controls()
            return
        self._set_search_status("")

        # Clear previous artist view if exists
        if self._artist_view:
            self._artist_view.deleteLater()

        # Create artist view widget
        self._artist_view = ArtistViewWidget(
            artist_data=artist_info,
            top_tracks=artist_info.get('top_tracks', []),
            albums=artist_info.get('albums', []),
        )
        self._artist_view.bind_appearance(self)

        # Connect signals
        self._artist_view.play_song.connect(self._on_spotify_track_selected)
        self._artist_view.add_song.connect(self._add_search_track_to_queue)
        self._artist_view.next_song.connect(self._play_search_track_next)
        # FIX: ``open_album`` is ``pyqtSignal(str, dict)`` while
        # ``_on_spotify_album_selected`` takes a single ``album_data`` dict.
        # PyQt silently truncates the argument list to match the slot, so a
        # direct connect delivered the *browse-id string* as ``album_data``
        # and the first ``album_data.get(...)`` raised AttributeError —
        # clicking an album on the artist page did nothing. Adapt explicitly.
        self._artist_view.open_album.connect(
            lambda _browse_id, album_data: self._on_spotify_album_selected(album_data)
        )

        # Add to container
        # Clear previous widget from container
        while self._artist_view_widget_layout.count():
            item = self._artist_view_widget_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self._artist_view_widget_layout.addWidget(self._artist_view)
        self._appearance_settings.background.renderer.add_canvases([self._artist_view])

        # Switch to artist view page
        self._displayed_artist_data = dict(self._current_artist_data or {},
                                           name=artist_info["name"])
        pending = self._navigation_pending
        displayed_id = str(self._displayed_artist_data.get("local_artist") or
                           self._displayed_artist_data.get("browse_id") or
                           self._displayed_artist_data.get("name") or "")
        if pending is not None and pending[1].page == "artist" and pending[1].entity == displayed_id:
            self._finish_navigation_restore(pending[0], pending[1], self._artist_view_page)
        else:
            self._navigate_to_page(self._artist_view_page, origin=self._artist_origin)
        self._artist_origin = None

        self._append_log(f"Loaded artist: {artist_info['name']}")

    def _on_artist_back(self) -> None:
        """Handle back button from artist view."""
        if not hasattr(self, "_navigation_index"):
            self._artist_generation = getattr(self, "_artist_generation", 0) + 1
            getattr(self, "_pending_detail_requests", {}).pop("artist", None)
            self._stacked_widget.setCurrentIndex(self._stacked_widget.indexOf(self._dashboard_page))
            return
        if self._navigation_index > 0:
            self._navigate_back()
        else:
            self._navigate_to_page(self._dashboard_page)

    def _cleanup_worker(self, worker: QThread) -> None:
        """Clean up a worker thread after it finishes."""
        if worker in self._worker_threads:
            self._worker_threads.remove(worker)
        kind = getattr(worker, "_detail_kind", None)
        pending = self._pending_detail_requests.pop(kind, None)
        worker.deleteLater()
        if pending is None or self._shutdown_started:
            return
        generation, data = pending
        if kind == "album" and generation == self._album_generation:
            self._on_spotify_album_selected(data)
        elif kind == "artist" and generation == self._artist_generation:
            self._on_spotify_artist_selected(*data)

    def _on_search_triggered(self) -> None:
        text = " ".join(self._dashboard_search.text().split())
        if not text:
            self._on_search_text_changed("")
            return
        if text.startswith(("http://", "https://")):
            self._from_queue = False
            self._request_playback(text)
        else:
            try:
                self._db.add_search_query(text)
            except (sqlite3.Error, OSError) as exc:
                self._storage_notice("Сохранить поисковый запрос", exc)
            self._update_completer()
            self._active_search_query = text
            self._set_search_status("Поиск…", loading=True)
            self._streamer.search(text)

    def _set_search_status(self, message: str, *, loading: bool = False) -> None:
        self._search_loading = loading
        self._dashboard_search.setProperty("busy", loading)
        if hasattr(self, "_spotify_search"):
            self._spotify_search.set_search_status(message)

    def _on_search_failed(self, query: str, error: str) -> None:
        if query != getattr(self, "_active_search_query", ""):
            return
        self._set_search_status("Не удалось выполнить поиск. Проверьте подключение и повторите запрос.")

    def _on_local_search_ready(self, query: str, tracks: list) -> None:
        if getattr(self, "_shutdown_started", False) or query != self._local_search_query:
            return
        self._local_search_results = tracks
        results = dict(self._spotify_search._search_raw_results)
        results.pop("Local", None)
        if tracks:
            results = dict(Local=tracks, **results)
        self._spotify_search.set_search_results(results, self._spotify_search._top_artist)
        if tracks and self._spotify_search._search_status.text().startswith("Ничего не найдено"):
            self._set_search_status("Удалённых результатов нет; показана локальная библиотека.")

    def _on_local_search_failed(self, query: str, error: str) -> None:
        if not getattr(self, '_shutdown_started', False) and query == self._local_search_query:
            self._set_search_status('Не удалось выполнить локальный поиск. Повторите попытку.',
                                    loading=getattr(self, '_search_loading', False))

    def _on_library_updated(self, snapshot: dict) -> None:
        self._check_local_queue_sources()
        self._render_playback_presentation()
        if not getattr(self, "_shutdown_started", False) and self._local_search_query:
            self._library_service.search(self._local_search_query)

    def _check_local_queue_sources(self) -> None:
        keys = [self._playlist._track_key(track) for track in self._playlist.items]
        paths = tuple(key[6:] for key in keys if key.startswith('local:'))
        if paths:
            self._library_service.check_sources(paths)
        else:
            self._queue_model.unavailable_keys = set()
            self._queue_model.refresh_status()

    def _on_local_availability_ready(self, missing) -> None:
        if not getattr(self, "_shutdown_started", False):
            self._queue_model.unavailable_keys = missing
            self._queue_model.refresh_status()

    def _open_local_album(self, key) -> None:
        tracks = self._library_page.albums.get(tuple(key), [])
        if not tracks:
            return
        # Existing album rows are widgets; large tagless albums stay in the virtualized library view.
        if len(tracks) > 200:
            self._library_page.filter.clear()
            self._library_page.model.set_rows(tracks)
            self._library_page.tabs.setCurrentIndex(0)
            self._navigate_to_page(self._library_page)
            return
        pending = self._navigation_pending
        restoring = pending is not None and pending[1].page == "album" and pending[1].entity == "local:" + "\x1f".join(key)
        if not restoring:
            self._navigation_pending = None
            self._album_origin = self._capture_navigation_entry()
        self._current_album_data = {"local_album_key": tuple(key), "title": key[1], "artist": key[0]}
        self._album_generation = getattr(self, '_album_generation', 0) + 1
        self._artist_generation = getattr(self, '_artist_generation', 0) + 1
        self._on_album_fetch_completed(dict(title=key[1], artist=key[0],
            cover_url=tracks[0].get("cover_url", ""), year=tracks[0].get("year", ""),
            track_count=len(tracks), tracks=tracks))

    def _open_local_artist(self, name: str) -> None:
        tracks = self._library_page.artists.get(name, [])
        if not tracks:
            return
        pending = self._navigation_pending
        restoring = pending is not None and pending[1].page == "artist" and pending[1].entity == name
        if not restoring:
            self._navigation_pending = None
            self._artist_origin = self._capture_navigation_entry()
        self._current_artist_data = {"local_artist": name, "name": name}
        self._album_generation = getattr(self, '_album_generation', 0) + 1
        self._artist_generation = getattr(self, '_artist_generation', 0) + 1
        albums = [dict(title=key[1], artist=key[0], local_album_key=key,
                       cover_url=values[0].get("cover_url", ""))
                  for key, values in self._library_page.albums.items()
                  if any(track["artist"] == name for track in values)]
        self._on_artist_fetch_completed(dict(name=name, local=True, top_tracks=tracks[:50], albums=albums[:50]))

    def _on_search_text_changed(self, text: str) -> None:
        text = " ".join(text.split())
        if hasattr(self, "_library_service"):
            self._local_search_query = text
            self._local_search_results = []
            self._library_service.search(text)
        if text != getattr(self, "_active_search_query", "") or not text:
            self._streamer.cancel_search()
            self._active_search_query = ""
            self._album_generation = getattr(self, "_album_generation", 0) + 1
            self._artist_generation = getattr(self, "_artist_generation", 0) + 1
            if hasattr(self, "_dashboard_results"):
                self._dashboard_results.clear()
            if hasattr(self, "_spotify_search"):
                self._spotify_search.set_search_results({})
            self._set_search_status("Нажмите Enter для поиска." if text else "Введите название трека, альбома или исполнителя.")
        try:
            suggestions = (self._db.get_search_suggestions("")[:50] if not text else []) if len(text) < 2 else self._db.get_search_suggestions(text)
        except (sqlite3.Error, OSError) as exc:
            self._storage_notice("Прочитать подсказки поиска", exc)
            suggestions = []
        self._completer_model.setStringList(suggestions)

    def _update_completer(self) -> None:
        try:
            suggestions = self._db.get_search_suggestions("")
        except (sqlite3.Error, OSError) as exc:
            self._storage_notice("Прочитать подсказки поиска", exc)
            suggestions = []
        self._completer_model.setStringList(suggestions[:50])

    def _on_search_completed_with_categorization(self, tracks: list) -> None:
        """Handle search completion with categorization for Spotify widget."""
        query = getattr(self, "_active_search_query", "")
        no_results = (f"Ничего не найдено по запросу «{query}». Попробуйте изменить запрос."
                      if query else "Ничего не найдено.")
        self._set_search_status("" if tracks else "Удалённых результатов нет; показана локальная библиотека." if getattr(self, "_local_search_results", None) else no_results)
        # Categorize results
        categorized = self._search_categorizer.categorize_ytmusic_results(tracks)
        top_artist = self._search_categorizer.get_top_artist()

        # Convert to Spotify format
        spotify_results = convert_to_spotify_format(categorized)
        if getattr(self, "_local_search_results", None):
            spotify_results = dict(Local=self._local_search_results, **spotify_results)

        # Update Spotify widget
        if hasattr(self, '_spotify_search'):
            self._spotify_search.set_search_results(spotify_results, top_artist)

        # Also update old results for compatibility
        self._on_search_completed(tracks)

    def _on_search_completed(self, results: list) -> None:
        """Old dashboard widget handler.

        ``results`` may now be a MIXED list (YTMusicTrack + YTMusicArtist +
        YTMusicAlbum) because ``extract_ytmusic_search`` returns everything so
        the Spotify widget can populate every tab.  The legacy dashboard only
        plays songs, so we filter to YTMusicTrack here.
        """
        self._dashboard_results.clear()
        from core.cache import YTMusicTrack
        for track in results:
            if not isinstance(track, YTMusicTrack):
                continue
            track_artists = ", ".join(track.artists) if hasattr(track, "artists") else getattr(track, "extractor", "")
            clean_title, clean_artist = beautify_cached_display_name(
                track.title, track_artists, raw_path_or_url=""
            )
            duration = track.duration if track.duration else ""
            try:
                is_fav = self._db.is_favorite(track.video_id)
            except (sqlite3.Error, OSError) as exc:
                self._storage_notice("Прочитать избранное", exc)
                is_fav = False

            # Don't show "Unknown artist" if we have actual artist data
            display_artist = clean_artist if clean_artist and clean_artist != "Unknown artist" else (track_artists if track_artists else "")

            track_widget = TrackItemWidget(
                title=clean_title,
                artist=display_artist,
                album="",
                duration=duration,
                thumbnail=track.thumbnail,
                is_favorite=is_fav,
            )
            track_widget.play_clicked.connect(lambda t=track: self._on_track_selected(t))
            track_widget.fav_clicked.connect(lambda t=track, w=track_widget: self._toggle_favorite_from_search(t, w))
            track_widget.add_to_playlist_requested.connect(lambda t=track: self._on_add_to_playlist(t))

            item = QListWidgetItem()
            item.setSizeHint(track_widget.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, track)
            self._dashboard_results.addItem(item)
            self._dashboard_results.setItemWidget(item, track_widget)

    def _stream_query(self, metadata: TrackMetadata | StreamInfo) -> str:
        source = getattr(metadata, "url", "") or getattr(metadata, "stream_url", "")
        local_source = self._local_source(source)
        if local_source is not None:
            if metadata.video_id and not local_source.is_file():
                return metadata.webpage_url or f'https://www.youtube.com/watch?v={metadata.video_id}'
            return source
        if metadata.webpage_url:
            return metadata.webpage_url
        if metadata.video_id:
            return f"https://www.youtube.com/watch?v={metadata.video_id}"
        identity = getattr(metadata, 'track_id', '')
        return source or getattr(metadata, "query", "") or (identity[6:] if identity.startswith('query:') else '')

    @staticmethod
    def _local_source(source: str) -> Path | None:
        if not source:
            return None
        if source.startswith("file:"):
            parsed = urlparse(source)
            if parsed.netloc not in ("", "localhost"):
                raise ValueError("Удалённые file:// источники не поддерживаются")
            return Path(unquote(parsed.path))
        if source.startswith(("http://", "https://", "ytsearch")):
            return None
        path = Path(source).expanduser()
        if path.is_absolute() or path.is_file() or path.suffix.lower() in (
            ".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".opus", ".wma"):
            return path
        return None

    @product_transition()
    def _prepare_track_change(self, *, reuse_recommendation_context: bool = False, preserve_orchestration: bool = False) -> None:
        shift = getattr(self, '_source_shift', None)
        if shift is not None:
            shift.reset()
        self._cancel_remote_recovery()
        if not preserve_orchestration:
            self._reset_remote_recovery_session()
            self._cancel_orchestration()
        if hasattr(self, "_recommendations"):
            self._recommendations.invalidate()
        if hasattr(self, "_recommendations_page") and not reuse_recommendation_context:
            self._recommendation_seed = None
            self._recommendations_page.set_context(None)
        self._streamer.cancel_current_resolve()
        self._stop_crossfade_timer()
        if hasattr(self, "_lyrics_widget"):
            self._lyrics_widget.clear()
            self._lyrics_widget.show_loading()
        if hasattr(self, "_lyrics_manager"):
            self._lyrics_manager.clear()
        self._cover_generation = getattr(self, "_cover_generation", 0) + 1
        if hasattr(self, '_player_bar'):
            self._player_bar._cover_generation = getattr(self._player_bar, '_cover_generation', 0) + 1
            self._player_bar._current_cover_url = ''
        self._current_lyrics_data = {}
        self._current_now_cover_url = ""
        if hasattr(self, '_album_art_source'):
            self._load_bottom_cover('')

    @product_transition(TransitionOwner.PLAY)
    def _request_playback(self, query: str, *, from_queue: bool = False, force: bool = False, _retry: bool = False, _source_metadata=None) -> None:
        if getattr(self, "_shutdown_started", False):
            return
        self._clear_queue_undo()
        if not query or not query.strip():
            self._cancel_orchestration()
            self._streamer.cancel_current_resolve()
            self._stop_crossfade_timer()
            self._pending_playback = False
            self._from_queue = False
            self._append_log("Невозможно воспроизвести трек: отсутствует источник")
            return
        from core.playback_trace import request_id, event
        self._play_request_id = request_id()
        if not _retry:
            self._suppress_stats_request_id = None
        event("PLAY_REQUEST", self._play_request_id, query)
        if not _retry:
            self._prepared_retry_used = False
        if hasattr(self, "_cached_retry_timer"):
            self._cached_retry_timer.stop()
            self._cached_retry_context = None
        reuse_context = False
        if from_queue and hasattr(self, "_recommendations_page"):
            selected = self._playlist.get_current()
            reuse_context = selected is not None and self._playlist._track_key(selected) == self._recommendations_page.context
        self._prepare_track_change(reuse_recommendation_context=reuse_context, preserve_orchestration=_retry)
        self._pending_playback = True
        self._last_requested_query = query
        self._terminal_playback_error = None
        self._playback_ended = False
        self._player_bar.clear_error()
        self._from_queue = from_queue
        current = self._playlist.get_current() if from_queue else None
        self._pending_request_metadata = current or _source_metadata
        self._pending_queue_key = self._playlist._track_key(current) if current else None
        self._render_playback_presentation()
        self._update_queue_widget()
        controller = getattr(self, "_orchestration", None)
        if controller is not None and controller.request(self._play_request_id, query, current or _source_metadata, force=force, retry=_retry):
            return
        self._request_transport_playback(query, force=force)

    def _request_transport_playback(self, query: str, *, force: bool = False) -> None:
        current = self._playlist.get_current() if self._from_queue else None
        try:
            local = self._local_source(query)
        except ValueError as exc:
            self._on_resolve_failed(query, str(exc))
            return
        if local is not None:
            if not local.is_file():
                self._on_resolve_failed(query, "Локальный файл не найден")
                return
            info = StreamInfo(
                query=str(local), url=str(local.resolve()),
                title=current.title if current else local.stem,
                extractor=current.artist if current else "",
                video_id=current.video_id if current else "",
                track_id=current.track_id if current else "",
                thumbnail=current.cover_url if current else "",
                duration_s=current.duration_s if current else 0.0,
            )
            self._on_track_found(info)
            return
        if self._crossfade_enabled:
            self._start_crossfade_fade_out()
        if getattr(self._streamer, "preparation", None) is not None:
            self._streamer.resolve(query, force=force, attempt=self._play_request_id)
        else:
            self._streamer.resolve(query, force=force)

    def _cancel_orchestration(self) -> None:
        controller = getattr(self, "_orchestration", None)
        if controller is not None:
            controller.cancel()

    def _pause_orchestration(self) -> None:
        controller = getattr(self, "_orchestration", None)
        if controller is not None:
            if self._pending_playback:
                controller.cancel()
            else:
                controller.block_failover()

    def _on_orchestrated_transport(self, generation, query, local_info, force) -> None:
        if generation != getattr(self, "_play_request_id", None) or not self._pending_playback or getattr(self, "_shutdown_started", False):
            return
        if not force:
            self._prepared_retry_used = False  # Existing fresh retry belongs to each selected source.
        if local_info is not None:
            self._on_track_found(local_info)
        else:
            self._request_transport_playback(query, force=force)

    def _on_orchestration_pending(self, generation) -> None:
        if generation != getattr(self, "_play_request_id", None) or getattr(self, "_shutdown_started", False):
            return
        controller = getattr(self, "_orchestration", None)
        if controller is not None and controller.has_accepted:
            index = self._accepted_queue_index()
            if index is None or index != self._playlist.current_index:
                controller.cancel()
                return
            self._from_queue = True
            self._pending_queue_key = self._playing_queue_key
        self._pending_playback = True
        self._player_bar.clear_error()
        self._render_playback_presentation()

    def _on_orchestration_failed(self, generation, error) -> None:
        if (generation == getattr(self, "_play_request_id", None) and self._pending_playback
                and not getattr(self, "_shutdown_started", False)):
            self._finalize_resolve_failed("", error)

    def _play_queue_item(self, metadata: TrackMetadata | None) -> None:
        if metadata is not None:
            self._request_playback(self._stream_query(metadata), from_queue=True)

    def _adjacent_index(self, direction: int, *, automatic: bool = False) -> int | None:
        return self._playlist.adjacent_index(direction, shuffle=self._shuffle,
                                            repeat=self._repeat_mode, automatic=automatic)

    @product_transition(TransitionOwner.NEXT)
    def play_next_track(self, *, automatic: bool = False) -> bool:
        if not automatic:
            self._cancel_remote_recovery()
            self._terminal_playback_error = None
        index = self._adjacent_index(1, automatic=automatic)
        if index is None:
            self._render_playback_presentation()
            return False
        if (automatic and self._repeat_mode == REPEAT_ONE and self._engine.has_source()
                and index == self._playlist.current_index
                and not getattr(self, "_detached_playing_key", None)):
            self._stop_crossfade_timer()
            self._restart_current_source()
            return True
        self._play_queue_item(self._playlist.play_at_index(index))
        return True

    def _restart_current_source(self) -> None:
        info = getattr(self, "_current_track_info", None)
        if isinstance(info, StreamInfo) and info.transient_url and self._engine.backend == 'native':
            self._streamer.invalidate_prepared(info.query, info.url)
            self._play_queue_item(self._playlist.get_current())
            return
        if (not isinstance(info, StreamInfo) or not info.transient_url
                or self._streamer.can_restart_prepared(info)):
            self._engine.restart()
        else:
            self._play_queue_item(self._playlist.get_current())

    @product_transition(TransitionOwner.PLAY)
    def play_prev_track(self) -> None:
        self._cancel_remote_recovery()
        self._terminal_playback_error = None
        index = self._adjacent_index(-1)
        if index is not None:
            self._play_queue_item(self._playlist.play_at_index(index))
        else:
            self._render_playback_presentation()

    @product_transition()
    def _on_track_found(self, info: object) -> None:
        if getattr(self, "_shutdown_started", False) or not self._pending_playback:
            return
        assert isinstance(info, StreamInfo)
        if (getattr(self, "_remote_recovery", None) is not None
                and self._remote_recovery.state == "refreshing"):
            self._accept_recovered_source(info)
            return

        if self._from_queue:
            current = self._playlist.get_current()
            if current is None or self._playlist._track_key(current) != self._pending_queue_key:
                logger.info("Dropped result for queue entry that was removed/replaced")
                self._pending_playback = False
                self._cancel_orchestration()
                self._stop_crossfade_timer()
                return
        self._pending_playback = False
        self._pending_queue_key = None
        logger.debug("Track resolved: %s", info.title)
        from core.playback_trace import event
        event("SOURCE_RESOLVED", getattr(self, "_play_request_id", 0), info.cache_key)

        from dataclasses import replace
        info = replace(info, play_request_id=getattr(self, "_play_request_id", info.play_request_id))
        # Create TrackMetadata with full information
        title = info.title
        artist = info.extractor
        cover_url = info.thumbnail
        # Keep signed URLs in volatile StreamInfo only. Queue/history retain
        # the stable provider source and re-resolve it after restart.
        stream_url = (info.webpage_url or info.query) if info.transient_url else info.url
        video_id = info.video_id

        # Enrich metadata from cache if video_id is available
        if video_id and not info.transient_url:
            cached_metadata = _get_track_metadata(video_id)
            if cached_metadata:
                title = cached_metadata.get("title", title)
                artist = cached_metadata.get("artist", artist)
                cover_url = cached_metadata.get("thumbnail", cover_url)

        controller = getattr(self, "_orchestration", None)
        incoming_context = (controller.payload.get("source_context")
                            if controller is not None and controller.generation == getattr(self, "_play_request_id", None)
                            else None)
        if getattr(getattr(incoming_context, "identity", None), "provider_id", None) != info.video_id:
            incoming_context = None
        navigation_metadata = current if self._from_queue else self._pending_request_metadata
        if isinstance(navigation_metadata, TrackMetadata):
            artist_browse_id = navigation_metadata.artist_browse_id
            album_browse_id = navigation_metadata.album_browse_id
            navigation_album = navigation_metadata.album
        elif isinstance(navigation_metadata, dict):
            artist_browse_id = str(navigation_metadata.get("artist_browse_id") or "")
            album_browse_id = str(navigation_metadata.get("album_browse_id") or "")
            navigation_album = navigation_metadata.get("album") or ""
            if isinstance(navigation_album, dict):
                navigation_album = navigation_album.get("name") or navigation_album.get("title") or ""
        else:
            artist_browse_id = album_browse_id = ""
            navigation_album = ""
        metadata = TrackMetadata(
            title=title,
            artist=artist,
            cover_url=cover_url,
            stream_url=stream_url,
            video_id=video_id,
            duration_s=info.duration_s,
            webpage_url=info.webpage_url,
            track_id=(current.track_id if self._from_queue and current else info.track_id),
            album=current.album if self._from_queue and current else str(navigation_album),
            source_context=current.source_context if self._from_queue and current else incoming_context or info.source_context,
            artist_browse_id=artist_browse_id,
            album_browse_id=album_browse_id,
            canonical_id=current.canonical_id if self._from_queue and current else None,
            original_source_identity=(current.original_source_identity if self._from_queue and current
                                      else getattr(incoming_context or info.source_context, 'identity', None)),
            selected_source_identity=getattr(getattr(info, 'remote_source', None), 'identity', None),
        )

        controller = getattr(self, "_orchestration", None)
        if controller is not None and controller.is_canonical(getattr(self, "_play_request_id", None)):
            track = controller.plan.track
            logical = current if self._from_queue and current is not None else self._metadata_from_data(dict(
                controller.payload, title=controller.payload.get("title") or track.title,
                artist=controller.payload.get("artist") or ", ".join(track.artists),
                album=controller.payload.get("album") or track.album or "",
                stream_url=controller.original_query))
            metadata = replace(logical, title=logical.title or track.title,
                               artist=logical.artist or ", ".join(track.artists),
                               cover_url=logical.cover_url or info.thumbnail,
                               duration_s=logical.duration_s or info.duration_s,
                               album=logical.album or track.album or "",
                               artist_browse_id=logical.artist_browse_id or artist_browse_id,
                               album_browse_id=logical.album_browse_id or album_browse_id,
                               canonical_id=track.canonical_id,
                               selected_source_identity=controller.current_identity)
            info = replace(info, title=metadata.title, extractor=metadata.artist, thumbnail=metadata.cover_url)
        if self._from_queue:
            self._playlist.replace_current(metadata)
            self._from_queue = False
        else:
            new_idx = self._playlist.add_track(metadata)
            self._playlist.play_at_index(new_idx)

        previous_info = getattr(self, "_current_track_info", None)
        previous_key = self._playing_queue_key
        previous_entry = getattr(self, "_playing_queue_entry", None)
        previous_detached = getattr(self, "_detached_playing_key", None)
        self._current_track_info = info
        self._playing_queue_key = self._playlist._track_key(metadata)
        self._detached_playing_key = None
        self._playing_queue_entry = metadata

        # Keep resolver identity available for consumers and diagnostics.
        self._engine.set_resolve_token(info.resolve_token)

        # ALWAYS stop any crossfade timer/fade state BEFORE a new track.
        # If crossfade fade-out was still running from the previous track,
        # its timer would continue driving volume to 0 on the NEW track.
        self._stop_crossfade_timer()

        previous_generation = self._engine.source_generation()
        if controller is not None and controller.is_canonical(getattr(self, "_play_request_id", None)):
            controller.has_accepted = True  # Queue accepted before possible synchronous startup error.
        self._engine.play_stream(info, fade_in=self._crossfade_enabled)
        if self._engine.source_generation() == previous_generation:
            self._current_track_info = previous_info
            self._playing_queue_key = previous_key
            self._playing_queue_entry = previous_entry
            self._detached_playing_key = previous_detached
            self._finalize_resolve_failed(info.query, "Источник не принят аудиодвижком")
            return
        if controller is not None:
            controller.accepted(getattr(self, "_play_request_id", None), self._engine.source_generation())
        if self._crossfade_enabled:
            self._start_crossfade_fade_in()
        self._render_playback_presentation()

        # --- Pop tray-balloon notification when window is hidden ------------
        # (run via singleShot so the notification is shown *after* the
        #  player-bar metadata updates.)
        clean_t, clean_a, _ = clean_track_metadata(title, artist)
        QTimer.singleShot(
            350,
            lambda: self._notify_track_change(clean_t, clean_a),
        )

        self._append_log(f"Воспроизведение: {title}")
        self._on_show_track_title_from_metadata(metadata)
        
        # Fetch lyrics for the new track
        self._fetch_lyrics_for_current_track()

        self._update_fav_button()

    def _on_track_selected(self, track: YTMusicTrack) -> None:
        # Clear lyrics immediately when selecting a new track
        if hasattr(self, "_lyrics_widget"):
            self._lyrics_widget.show_loading()
        self._current_lyrics_data = {}
        
        url = f"https://www.youtube.com/watch?v={track.video_id}"
        self._from_queue = False
        self._request_playback(url, _source_metadata=track)
        self._append_log(f"Загрузка: {track.title}")

    def _on_prev_clicked(self) -> None:
        self.play_prev_track()

    def _on_next_clicked(self) -> None:
        self.play_next_track()

    def _render_playback_presentation(self) -> None:
        """Project existing request, recovery and engine owners onto PlayerBar."""
        if not hasattr(self, "_player_bar"):
            return
        error = getattr(self, "_terminal_playback_error", None)
        recovery = getattr(self, "_remote_recovery", None)
        if error is not None and error["request_id"] == getattr(self, "_play_request_id", None):
            state = "ERROR"
            message = error["message"]
        elif recovery is not None and recovery.state in ("refreshing", "starting", "seeking"):
            state, message = "RECOVERING", ""
        elif self._pending_playback:
            state, message = "RESOLVING", ""
        elif self._engine.has_source():
            transport = self._engine.state
            if getattr(self, "_playback_ended", False):
                state = "ENDED"
            elif transport == STATE_PLAYING:
                state = "PLAYING"
            elif transport == STATE_PAUSED:
                state = "PAUSED"
            elif transport == STATE_BUFFERING:
                confirmed = getattr(self, "_recorded_play_generation", None) == self._engine.source_generation()
                state = "BUFFERING" if confirmed else "STARTING"
            else:
                state = "IDLE"
            message = ""
        else:
            state, message = "IDLE", ""
        can_skip = state == "ERROR" and len(self._playlist.items) > 1
        enabled = state != "IDLE" or self._playlist.get_current() is not None
        if hasattr(self._player_bar, "set_presentation"):
            self._player_bar.set_presentation(state, message=message, can_skip=can_skip,
                                               primary_enabled=enabled)
        elif hasattr(self._player_bar, "set_playing"):
            # Minimal playback fixtures still use the historical bar protocol.
            self._player_bar.set_playing(state == "PLAYING")
        if hasattr(self._player_bar, "set_current_navigation"):
            current = self._playerbar_track()
            local = bool(current and self._playlist._track_key(current).startswith("local:"))
            artist = bool(current and (current.artist_browse_id or
                                       (local and current.artist in self._library_page.artists)))
            album = bool(current and (current.album_browse_id or
                                      (local and (current.artist, current.album) in self._library_page.albums)))
            self._player_bar.set_current_navigation(
                current is not None, artist=artist, album=album,
                source=self._accepted_source_label(current) if current else "")
        if getattr(self, "_mpris", None) is not None:
            self._mpris.refresh()

    @product_transition()
    def _cancel_pending_playback(self) -> None:
        if not self._pending_playback:
            return
        from core.playback_trace import request_id
        self._play_request_id = request_id()
        self._cancel_orchestration()
        self._streamer.cancel_current_resolve()
        self._stop_crossfade_timer()
        self._cached_retry_timer.stop()
        self._cached_retry_context = None
        self._pending_playback = False
        self._from_queue = False
        self._pending_queue_key = None
        self._pending_request_metadata = None
        accepted = self._accepted_queue_index()
        if accepted is not None:
            self._playlist.play_at_index(accepted)
        elif self._playerbar_track() is not None:
            self._playlist.detach_selection()
        self._render_playback_presentation()
        self._update_queue_widget()

    def _on_cancel_clicked(self) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state in ("refreshing", "starting", "seeking"):
            self._clear_playback_source()
        elif self._pending_playback:
            self._cancel_pending_playback()
        elif self._player_bar.playback_state == "STARTING":
            self._clear_playback_source()

    @product_transition()
    def _on_retry_playback_clicked(self) -> None:
        failure = getattr(self, "_terminal_playback_error", None)
        if failure is None or failure["request_id"] != getattr(self, "_play_request_id", None):
            return
        query = failure["query"]
        entry = failure["queue_entry"]
        self._terminal_playback_error = None
        if entry is not None:
            index = next((i for i, item in enumerate(self._playlist.items) if item is entry), None)
            if index is not None:
                self._playlist.play_at_index(index)
                self._request_playback(query, from_queue=True, force=True)
                return
        self._request_playback(query, force=True, _source_metadata=entry)

    @product_transition()
    def _on_skip_failed_track_clicked(self) -> None:
        failure = getattr(self, "_terminal_playback_error", None)
        if failure is None or failure["request_id"] != getattr(self, "_play_request_id", None):
            return
        entry = failure["queue_entry"]
        if entry is not None:
            index = next((i for i, item in enumerate(self._playlist.items) if item is entry), None)
            if index is not None:
                self._playlist.mark_failed(index)
        self._terminal_playback_error = None
        self.play_next_track()
        self._render_playback_presentation()

    def _command_play(self) -> None:
        """Explicit Play is idempotent and never turns a playing track off."""
        if self._pending_playback or getattr(self, "_shutdown_started", False):
            return
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state in ("refreshing", "starting", "seeking"):
            return
        if getattr(self, "_terminal_playback_error", None) is not None:
            self._on_retry_playback_clicked()
        elif self._engine.has_source():
            if self._engine.state == STATE_PAUSED:
                self._stop_crossfade_timer()
                self._engine.play()
            elif self._engine.state == STATE_STOPPED:
                self._stop_crossfade_timer()
                self._restart_current_source()
        else:
            current = self._playlist.get_current()
            if current is not None:
                self._play_queue_item(current)

    def _command_pause(self) -> None:
        """Explicit Pause cannot resume a paused source or select a new row."""
        if (self._pending_playback or self._engine.state in (STATE_PLAYING, STATE_BUFFERING)):
            self._on_pause_clicked()

    def _command_toggle(self) -> None:
        if self._playerbar_track() is not None:
            if self._engine.state in (STATE_PLAYING, STATE_BUFFERING):
                self._on_pause_clicked()
            elif self._engine.state == STATE_PAUSED:
                self._stop_crossfade_timer()
                self._engine.play()
            elif not self._pending_playback:
                self._stop_crossfade_timer()
                self._restart_current_source()
            return
        if (self._playlist.get_current() is not None or self._pending_playback
                or self._terminal_playback_error is not None):
            self._on_play_clicked()

    @product_transition(terminal=True)
    def _command_stop(self) -> None:
        had_pending = self._pending_playback
        if self._pending_playback:
            self._cancel_pending_playback()
        self._cancel_remote_recovery()
        if had_pending or self._engine.has_source() or self._playing_queue_entry is not None:
            self._clear_playback_source()
        else:
            self._terminal_playback_error = None
            self._render_playback_presentation()

    def _command_next(self) -> None:
        self._on_next_clicked()

    def _command_previous(self) -> None:
        self._on_prev_clicked()

    def _on_play_clicked(self) -> None:
        """Single source of truth: dispatch everything to AudioEngine.

        The engine itself decides which backend (VLC or Qt) to use and applies
        any DSP equalizer changes in real time.
        """
        if self._pending_playback:
            return
        if getattr(self, "_terminal_playback_error", None) is not None:
            self._on_retry_playback_clicked()
            return
        current = self._playlist.get_current()
        if current is not None and (not self._engine.has_source() or
                self._playlist._track_key(current) != self._playing_queue_key):
            self._play_queue_item(current)
        elif self._engine.has_source():
            self._stop_crossfade_timer()
            if self._engine.state == STATE_STOPPED:
                self._restart_current_source()
            else:
                self._engine.toggle()
        else:
            self._on_search_triggered()

    @product_transition()
    def _on_pause_clicked(self) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state == "recovered":
            self._reset_recovery_stability(recovery)
        else:
            self._cancel_remote_recovery()
        self._pause_orchestration()
        if self._pending_playback:
            self._streamer.cancel_current_resolve()
            self._pending_playback = False
            self._from_queue = False
            index = next((i for i, track in enumerate(self._playlist.items)
                          if self._playlist._track_key(track) == self._playing_queue_key), None)
            if index is not None:
                self._playlist.play_at_index(index)
        self._stop_crossfade_timer()
        self._engine.pause()
        self._render_playback_presentation()

    @product_transition()
    def _remove_queue_item(self, idx: int) -> None:
        if not 0 <= idx < len(self._playlist.items):
            return
        snapshot = self._playlist.undo_snapshot()
        removed = self._playlist.items[idx]
        key = self._playlist._track_key(removed)
        selected = idx == self._playlist.current_index
        accepted_entry = getattr(self, "_playing_queue_entry", None)
        if (removed is accepted_entry or (accepted_entry is None and selected and key == self._playing_queue_key)):
            self._cancel_orchestration()
            self._detached_playing_key = key
        if selected and self._pending_playback:
            self._cancel_orchestration()
            self._streamer.cancel_current_resolve()
            self._stop_crossfade_timer()
            self._pending_playback = False
            self._from_queue = False
            self._pending_queue_key = None
        self._playlist.remove_at(idx)
        self._offer_queue_undo(snapshot, "Трек удалён из очереди")
        if selected and self._playing_queue_key and key != self._playing_queue_key:
            actual = next((i for i, item in enumerate(self._playlist.items)
                           if self._playlist._track_key(item) == self._playing_queue_key), None)
            if actual is not None:
                self._playlist.play_at_index(actual)
                self._on_show_track_title_from_metadata(self._playlist.get_current())
                self._fetch_lyrics_for_current_track()
        self._update_queue_widget()

    @product_transition()
    def _on_clear_upcoming(self) -> None:
        if not (self._playlist.traversal(shuffle=self._shuffle)["upcoming"]
                or self._playlist._failed_indices):
            return
        snapshot = self._playlist.undo_snapshot()
        self._playlist.clear_upcoming(shuffle=self._shuffle)
        self._offer_queue_undo(snapshot, "Предстоящие треки удалены")
        self._update_queue_widget()

    def _clear_queue_undo(self) -> None:
        if getattr(self, "_queue_undo", None) is not None:
            self._queue_undo = None
            self._update_queue_undo_controls()

    def _update_queue_undo_controls(self) -> None:
        undo = getattr(self, "_queue_undo", None)
        if undo is not None and undo[1] != self._playlist.mutation_revision:
            self._queue_undo = undo = None
        enabled = undo is not None
        if hasattr(self, "_queue_page"):
            self._queue_page.buttons["Отменить"].setEnabled(enabled)
        if hasattr(self, "_queue_undo_btn"):
            self._queue_undo_btn.setEnabled(enabled)

    def _offer_queue_undo(self, snapshot: dict, message: str) -> None:
        self._queue_undo = (snapshot, self._playlist.mutation_revision, message)
        self._update_queue_undo_controls()
        if hasattr(self, "statusBar"):
            self.statusBar().showMessage(f"{message}. Нажмите «Отменить» в очереди.", 10000)

    @product_transition()
    def _undo_queue_action(self) -> None:
        undo = getattr(self, "_queue_undo", None)
        if undo is None or undo[1] != self._playlist.mutation_revision:
            self._clear_queue_undo()
            return
        snapshot, _revision, message = undo
        self._queue_undo = None
        if self._pending_playback:
            self._cancel_pending_playback()
        accepted = self._playing_queue_entry if self._engine.has_source() else None
        self._playlist.restore_undo_snapshot(snapshot, accepted_entry=accepted)
        if accepted is not None:
            attached = any(item is accepted for item in self._playlist.items)
            self._detached_playing_key = None if attached else self._playing_queue_key
        self._update_queue_undo_controls()
        self._update_queue_widget()
        self.statusBar().showMessage(f"Отменено: {message.lower()}.", 5000)
        logger.info("Queue undo restored action=%s rows=%s", message, len(self._playlist.items))

    def _connect_queue_view(self, view) -> None:
        view.play_requested.connect(self._play_queue_row)
        view.next_requested.connect(self._queue_row_next)
        view.remove_requested.connect(self._remove_queue_item)
        view.favorite_requested.connect(self._queue_row_favorite)
        view.playlist_requested.connect(self._queue_row_playlist)

    @product_transition()
    def _play_queue_row(self, index: int) -> None:
        metadata = self._playlist.play_at_index(index)
        if metadata is not None:
            self._play_queue_item(metadata)

    def _queue_row_favorite(self, index: int) -> None:
        if 0 <= index < len(self._playlist.items):
            self._toggle_favorite_from_queue(self._playlist.items[index])

    def _queue_row_playlist(self, index: int) -> None:
        if 0 <= index < len(self._playlist.items):
            self._on_add_queue_to_playlist(self._playlist.items[index])

    @product_transition()
    def _queue_row_next(self, index: int) -> None:
        if 0 <= index < len(self._playlist.items):
            self._playlist.insert_next(self._playlist.items[index])

    @product_transition()
    def _clear_playback_source(self) -> None:
        self._terminal_playback_error = None
        self._playback_ended = False
        self._cancel_orchestration()
        self._streamer.cancel_current_resolve()
        self._stop_crossfade_timer()
        self._current_track_info = None
        self._playing_queue_key = None
        self._detached_playing_key = None
        self._playing_queue_entry = None
        self._pending_playback = False
        self._from_queue = False
        self._engine.clear_source()
        self._prepare_track_change()
        self._lyrics_widget.clear()
        self._player_bar.set_track_info("Нет трека", "")
        self._now_title.setText("Нет трека")
        self._now_artist.setText("")
        self._render_playback_presentation()

    @product_transition()
    def _on_clear_queue(self) -> None:
        snapshot = self._playlist.undo_snapshot() if self._playlist.items else None
        self._clear_playback_source()
        self._playlist.clear()
        if snapshot is not None:
            self._offer_queue_undo(snapshot, "Очередь очищена")

    def _on_dashboard_result_clicked(self, item: QListWidgetItem) -> None:
        """Handle dashboard result click with proper type routing."""
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return

        # Handle different types properly
        if isinstance(data, YTMusicTrack):
            # Songs/videos - play them
            self._on_track_selected(data)
        elif isinstance(data, YTMusicAlbum):
            # Albums - open album view
            album_data = {
                "browse_id": data.browse_id,
                "title": data.title,
                "artist": ", ".join(data.artists) if hasattr(data, "artists") else "",
                "cover_url": data.thumbnail,
                "year": data.year,
                "type": data.type,
            }
            self._on_spotify_album_selected(album_data)
        elif isinstance(data, YTMusicArtist):
            # Artists - open artist view
            artist_data = {
                "browse_id": data.browse_id,
                "name": data.name,
                "cover_url": data.thumbnail,
                "thumbnails": [{"url": data.thumbnail}] if data.thumbnail else [],
            }
            self._on_spotify_artist_selected(data.browse_id, artist_data)
        else:
            # Fallback for dict data
            if isinstance(data, dict):
                item_type = data.get("type", data.get("resultType", "")).lower()
                if item_type in {"album", "playlist"}:
                    self._on_spotify_album_selected(data)
                elif item_type == "artist":
                    artist_id = data.get("browse_id", data.get("id", ""))
                    self._on_spotify_artist_selected(artist_id, data)
                else:
                    # Treat as song
                    if data.get("video_id"):
                        url = f"https://www.youtube.com/watch?v={data['video_id']}"
                        self._from_queue = False
                        self._request_playback(url, _source_metadata=data)

    def _toggle_favorite_from_search(self, track: YTMusicTrack, widget: TrackItemWidget | None = None) -> None:
        is_fav = self._safe_toggle_favorite({
            "video_id": track.video_id,
            "title": track.title,
            "artist": ", ".join(track.artists),
            "thumbnail": track.thumbnail,
            "duration": 0,
        })
        if is_fav is None:
            return
        self._append_log(f"{'Added to' if is_fav else 'Removed from'} favorites: {track.title}")
        if widget is not None:
            widget.set_favorite(is_fav)
        self._update_fav_button()
        self._refresh_favorites_ui()

    def _on_favorite_clicked(self, item: QListWidgetItem) -> None:
        favorite = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(favorite, StreamInfo):
            self._on_favorite_play_clicked_with_info(favorite)
        elif isinstance(favorite, dict):
            self._play_track_from_data(favorite)

    def _on_history_clicked(self, item: QListWidgetItem) -> None:
        entry = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(entry, dict):
            self._on_history_play_clicked(entry)

    @product_transition()
    def _on_seek_changed(self, position: int) -> None:
        """Seek — dispatch to AudioEngine; no direct VLC access here."""
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state in ("refreshing", "starting", "seeking"):
            recovery.position_ms = max(0, position)
            if recovery.state == "seeking":
                recovery.state = "starting"
                self._try_recovery_seek(recovery.recovery_id)
            return
        if recovery is not None and recovery.state == "recovered":
            self._reset_recovery_stability(recovery)
        if self._engine.has_source() and not self._pending_playback:
            self._engine.seek_ms(position)

    def _on_position(self, pos: int) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state in ("starting", "seeking"):
            self._advance_remote_recovery(recovery)
        if recovery is not None and recovery.state == "recovered":
            self._advance_recovery_stability(recovery)
        controller = getattr(self, "_orchestration", None)
        if controller is not None and controller.is_canonical(getattr(self, "_play_request_id", None)):
            controller.progress(self._engine.source_generation(), pos)
        self._lyrics_position_ms = pos
        if not self._pending_playback and self._current_lyrics_data.get("type") == "synced":
            self._update_lyrics_sync()
        if not self._seeking and not self._player_bar.progress_slider.isSliderDown():
            self._player_bar.progress_slider.setValue(pos)

    def _on_duration(self, dur: int) -> None:
        self._player_bar.progress_slider.setRange(0, dur)
        if getattr(self, "_mpris", None) is not None:
            self._mpris.refresh()

    def _on_state(self, state: int) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state == "recovered" and state != STATE_PLAYING:
            self._reset_recovery_stability(recovery)
        if state == STATE_PAUSED:
            self._pause_orchestration()
        if (state == STATE_STOPPED and getattr(self._engine, "_transport_stopped", False)
                and not getattr(self._engine, "_active_failure_pending", False)):
            self._terminal_playback_error = None
            self._playback_ended = False
            self._cancel_remote_recovery()
            self._cancel_orchestration()
            if self._pending_playback:
                self._streamer.cancel_current_resolve()
                self._pending_playback = False
        is_playing = state == STATE_PLAYING
        self._queue_is_playing = is_playing
        self._update_tray_play_pause_state(is_playing)
        if is_playing:
            self._playback_ended = False
            self._record_started_track()
            recovery = getattr(self, "_remote_recovery", None)
            if recovery is not None and recovery.state == "starting":
                self._recovery_seek_timer.start(0)
        self._render_playback_presentation()
        self._update_queue_widget()

    def _record_started_track(self, generation: int | None = None) -> None:
        current_generation = self._engine.source_generation()
        if generation is None:
            generation = current_generation
        if generation != current_generation:
            return
        if generation == getattr(self, "_recorded_play_generation", None):
            return
        metadata = self._playlist.get_current()
        if metadata is None or self._playlist._track_key(metadata) != self._playing_queue_key:
            return
        self._recorded_play_generation = generation
        self._prefetch_generation = generation
        self._schedule_next_prefetch()
        if (getattr(self, "_suppress_stats_request_id", None) is not None
                and self._suppress_stats_request_id == getattr(self, "_play_request_id", None)):
            return
        if hasattr(self, "_recommendations"):
            self._recommendations.invalidate()
        data = {"query": self._stream_query(metadata), "video_id": metadata.video_id,
                "track_id": self._playlist._track_key(metadata), "stream_url": metadata.stream_url,
                "title": metadata.title, "artist": metadata.artist, "thumbnail": metadata.cover_url,
                "duration": int(metadata.duration_s)}
        data['canonical_id'] = metadata.canonical_id
        data.update(original_source_identity=metadata.original_source_identity,
                    selected_source_identity=metadata.selected_source_identity,
                    metadata_authority=metadata.metadata_authority,
                    persistent_source=metadata.persistent_source)
        data = durable_track_data(data)
        try:
            self._db.add_to_history(data)
            # Persist at confirmed start; defer the measured QWidget rebuild.
            timer = getattr(self, "_history_refresh_timer", None)
            if timer is not None:
                timer.start(250)
            else:
                self._load_history_from_db()
        except Exception as exc:
            logger.warning("Cannot persist playback history: %s", exc)
        self._record_play_for_recommendations(data)
        if hasattr(self, "_recommendations_page"):
            self._recommendation_seed = data
            self._recommendations_page.set_context(data)
            if self._stacked_widget.currentWidget() is self._recommendations_page:
                self._refresh_recommendations()

    def _on_show_track_title_from_metadata(self, metadata: TrackMetadata) -> None:
        """Display track info directly from TrackMetadata without fallback to file paths."""
        title = metadata.title
        artist = metadata.artist
        cover_url = metadata.cover_url

        # Build a track_data dict so PlayerBar's universal parser can fill in
        # blanks when title/artist are empty (e.g. only video_id was known).
        track_data = {
            "title": title,
            "artist": artist,
            "thumbnail": cover_url,
            "video_id": metadata.video_id,
            "track_id": self._playlist._track_key(metadata),
            "stream_url": metadata.stream_url,
            "artists": [artist] if artist else [],
        }

        # Pass track_data so parse_track_display_info can rescue empty fields
        self._player_bar.set_track_info(title, artist, track_data)

        # Always fall back to universal parser for side cards so labels are
        # never empty / stuck on "Loading..." / placeholder text.
        from ui.widgets import parse_track_display_info
        dt, da, _ = parse_track_display_info(track_data, title_hint=title, artist_hint=artist)
        self._now_title.setText(dt)
        self._now_artist.setText(da)
        self._now_title.setVisible(True)
        self._now_artist.setVisible(True)

        self._load_bottom_cover(cover_url)

    def _on_show_track_title(self, info) -> None:
        # Legacy method for backward compatibility
        if isinstance(info, str):
            title_text = info
            artist_text = ""
            raw_url = ""
            video_id = ""
        elif hasattr(info, "title"):
            title_attr = getattr(info, "title")
            title_text = title_attr() if callable(title_attr) else title_attr
            artist_text = getattr(info, "extractor", "") or ""
            raw_url = getattr(info, "url", "") or ""
            video_id = getattr(info, "video_id", "") or ""
        else:
            title_text = str(info)
            artist_text = ""
            raw_url = ""
            video_id = ""

        current = self._playlist.get_current()
        if current and not artist_text:
            artist_text = current.artist or ""
        if current and not raw_url:
            raw_url = current.stream_url or ""
        if current and not video_id:
            video_id = current.video_id or ""

        # Try to get metadata from cache for cached tracks
        if video_id:
            cached_metadata = _get_track_metadata(video_id)
            if cached_metadata:
                title_text = cached_metadata.get("title", title_text)
                artist_text = cached_metadata.get("artist", artist_text)

        clean_title, clean_artist = beautify_cached_display_name(
            title_text, artist_text, raw_path_or_url=raw_url
        )

        # Only show "Unknown artist" if we truly don't have any artist information
        display_artist = clean_artist if clean_artist and clean_artist != "Unknown artist" else (artist_text if artist_text else "Unknown artist")

        # Assemble a track_data dict so PlayerBar's universal parser can
        # resolve alternative key names (artists/subtitle/...) when our
        # cleaned title/artist still look empty.
        track_data = {
            "title": clean_title,
            "artist": display_artist,
            "video_id": video_id,
            "artists": [display_artist] if display_artist else [],
            "thumbnail": "",
        }
        thumb = ""
        if video_id:
            cached_metadata = _get_track_metadata(video_id)
            if cached_metadata:
                thumb = cached_metadata.get("thumbnail", "")
        if not thumb and hasattr(info, "thumbnail") and info.thumbnail:
            thumb = info.thumbnail
        elif current and hasattr(current, "thumbnail"):
            thumb = current.thumbnail
        if thumb:
            track_data["thumbnail"] = thumb
            self._load_bottom_cover(thumb)

        self._player_bar.set_track_info(clean_title, display_artist, track_data)

        from ui.widgets import parse_track_display_info
        dt, da, _ = parse_track_display_info(track_data, title_hint=clean_title, artist_hint=display_artist)
        self._now_title.setText(dt)
        self._now_artist.setText(da)
        self._now_title.setVisible(True)
        self._now_artist.setVisible(True)

        thumb = ""
        # Try to get thumbnail from cache metadata first
        if video_id:
            cached_metadata = _get_track_metadata(video_id)
            if cached_metadata:
                thumb = cached_metadata.get("thumbnail", "")
        if not thumb and hasattr(info, "thumbnail") and info.thumbnail:
            thumb = info.thumbnail
        elif current and hasattr(current, "thumbnail"):
            thumb = current.thumbnail
        if thumb:
            self._load_bottom_cover(thumb)

    def _load_bottom_cover(self, url: str) -> None:
        """Load cover art with strict race-condition protection.

        Sets ``self._current_now_cover_url`` BEFORE firing the async loader so
        any stale reply from an earlier (cancelled) request can be identified
        and discarded inside ``_update_album_art``.
        """
        self._cover_generation = getattr(self, "_cover_generation", 0) + 1
        generation = self._cover_generation
        if not url:
            self._current_now_cover_url = ""
            self._album_art_source = QPixmap()
            self._update_album_art(QPixmap(), "")
            return

        # Mark the URL we actually intend to display *this second*. Any reply
        # that arrives later for a different URL must be thrown away.
        self._current_now_cover_url = url

        _stop_download_threads(self, 1000)
        self._image_loader = ImageLoader(url)
        self._image_loader.loaded.connect(
            lambda pixmap, src=url, token=generation: self._accept_cover_result(token, pixmap, src)
        )
        _start_download_thread(self, self._image_loader)

    def _accept_cover_result(self, generation, pixmap, source_url):
        if generation == getattr(self, '_cover_generation', 0) and not getattr(self, '_shutdown_started', False):
            self._update_album_art(pixmap, source_url)

    def _update_album_art(self, pixmap: QPixmap, source_url: str = "") -> None:
        """Update Now Playing + Now Card + bottom-bar covers.

        Has a strict ``_current_now_cover_url`` guard: if the pixmap we just
        loaded does not match the *currently expected* track cover URL, we
        silently drop it. This fixes the classic race where clicking quickly
        through three tracks would sometimes leave the cover of track #1
        painted while track #3 is playing.
        """
        if getattr(self, "_shutdown_started", False):
            return
        # ---- Race condition guard ------------------------------------------------
        if source_url and source_url != self._current_now_cover_url:
            # Stale reply from an earlier loader – drop it, never touch the UI.
            return

        if pixmap is None or pixmap.isNull():
            self._album_art_source = QPixmap()
            if self._player_bar._cover.width() > 0 and self._player_bar._cover.height() > 0:
                self._player_bar._cover.clear_art()
            if self._now_cover.width() > 0 and self._now_cover.height() > 0:
                self._now_cover.clear_art()
            return

        self._album_art_source = QPixmap(pixmap)

        # PlayerBar cover (left bottom corner, 56x56 rounded) — uses its own
        # _current_cover_url guard inside set_cover(); we pass the URL.
        if self._player_bar._cover.width() > 0 and self._player_bar._cover.height() > 0:
            self._player_bar.set_cover(self._album_art_source, source_url)

        # Now Playing big card cover
        if self._now_cover.width() > 0 and self._now_cover.height() > 0:
            self._now_cover.set_source(self._album_art_source)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.width() <= 0 or self.height() <= 0:
            return
        if not self._album_art_source.isNull():
            self._update_album_art(self._album_art_source)

    def _schedule_next_prefetch(self, *_args) -> None:
        timer = getattr(self, "_prefetch_timer", None)
        if timer is not None and not getattr(self, "_shutdown_started", False):
            timer.start(250)

    def _prefetch_next(self) -> None:
        if (getattr(self, "_shutdown_started", False) or self._pending_playback
                or not self._engine.has_source()
                or getattr(self, "_prefetch_generation", None) is None
                or getattr(self, "_prefetch_generation", None) != self._engine.source_generation()):
            return
        index = self._playlist.peek_next_index(shuffle=self._shuffle, repeat=self._repeat_mode)
        query = self._stream_query(self._playlist.items[index]) if index is not None else ""
        if query and self._local_source(query) is not None:
            query = ""
        self._streamer.prefetch(query)

    def _recovery_event(self, name: str, recovery: _RemoteRecovery, **fields) -> None:
        record = dict(event=name, recovery_id=recovery.recovery_id,
                      backend=recovery.backend, monotonic_ns=time.monotonic_ns(),
                      episode=recovery.episode_number,
                      request_id=recovery.request_id, generation=recovery.engine_generation,
                      logical_track_key=hashlib.sha256(
                          str(recovery.playing_key).encode()).hexdigest()[:16],
                      provider=recovery.provider, source_identity=recovery.source_identity,
                      failed_url=recovery.failed_fingerprint, position_ms=recovery.position_ms,
                      attempt=0 if recovery.state == "circuit_open" else 1,
                      elapsed_ms=round((time.monotonic() - recovery.detected_at) * 1000, 1),
                      **fields)
        self._remote_recovery_events.append(record)
        logger.info("Remote recovery %s backend=%s id=%s episode=%s generation=%s logical_track_key=%s monotonic_ns=%s", name,
                    recovery.backend, recovery.recovery_id, recovery.episode_number,
                    recovery.engine_generation, record["logical_track_key"], record["monotonic_ns"])

    def _reset_remote_recovery_session(self) -> None:
        timestamps = getattr(self, "_recovery_episode_times", None)
        if timestamps is not None:
            timestamps.clear()
        self._recovery_episode_number = 0
        fingerprints = getattr(self, "_recovery_failed_fingerprints", None)
        if fingerprints is not None:
            fingerprints.clear()

    @staticmethod
    def _reset_recovery_stability(recovery: _RemoteRecovery) -> None:
        recovery.stable_progress_ms = 0
        recovery.stable_last_position_ms = 0
        recovery.stable_last_observed_at = 0.0

    def _advance_recovery_stability(self, recovery: _RemoteRecovery) -> None:
        if recovery is not getattr(self, "_remote_recovery", None):
            return
        if (recovery.request_id != getattr(self, "_play_request_id", None)
                or recovery.replacement_generation != self._engine.source_generation()
                or recovery.playing_key != getattr(self, "_playing_queue_key", None)):
            self._cancel_remote_recovery()
            return
        if (self._pending_playback or self._engine.state != STATE_PLAYING
                or not self._engine.is_playing()
                or getattr(self._engine, "_pending_seek_ms", None) is not None
                or getattr(self._engine, "_seek_guard_until", 0.0)):
            self._reset_recovery_stability(recovery)
            return
        native = self._engine.confirmed_position()
        if native[2] != recovery.replacement_generation or native[1] <= recovery.stable_last_observed_at:
            return
        previous_position = recovery.stable_last_position_ms
        previous_observed = recovery.stable_last_observed_at
        if native[0] == previous_position:
            return  # VLC can report the same native position on several polls.
        recovery.stable_last_position_ms, recovery.stable_last_observed_at = native[0], native[1]
        if previous_observed <= 0:
            return
        elapsed_s = native[1] - previous_observed
        progress_ms = native[0] - previous_position
        if (elapsed_s <= 0 or elapsed_s > 5.0 or progress_ms <= 0
                or progress_ms > max(500, int(elapsed_s * 1500) + 500)):
            self._reset_recovery_stability(recovery)
            recovery.stable_last_position_ms, recovery.stable_last_observed_at = native[0], native[1]
            return
        recovery.stable_progress_ms += progress_ms
        if recovery.stable_progress_ms >= _RECOVERY_REARM_PROGRESS_MS:
            self._recovery_event("RECOVERY_REARMED", recovery,
                                 stable_confirmed_ms=recovery.stable_progress_ms,
                                 replacement_generation=recovery.replacement_generation)
            self._remote_recovery = None

    def _cancel_remote_recovery(self) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is None:
            return
        self._recovery_seek_timer.stop()
        self._recovery_deadline_timer.stop()
        if recovery.state in ("refreshing", "starting", "seeking"):
            self._recovery_event("RECOVERY_CANCELLED", recovery)
        self._remote_recovery = None
        if recovery.state == "refreshing":
            self._streamer.cancel_current_resolve()
            self._pending_playback = False
        self._render_playback_presentation()

    def _on_remote_stream_failed(self, generation: int, reason: str) -> None:
        if getattr(self, "_shutdown_started", False) or generation != self._engine.source_generation():
            return
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None:
            if generation == recovery.replacement_generation:
                failed = getattr(self, "_current_track_info", None)
                if isinstance(failed, StreamInfo):
                    self._streamer.invalidate_prepared(failed.query, failed.url)
                    fingerprint = hashlib.sha256(failed.url.encode()).hexdigest()[:16]
                    if fingerprint not in self._recovery_failed_fingerprints:
                        self._recovery_failed_fingerprints.append(fingerprint)
                self._recovery_failed(recovery, "Повторный сбой удалённого источника",
                                      reason_code="second_failure_same_episode")
            return  # A prior generation must never start a second recovery.
        info = getattr(self, "_current_track_info", None)
        if (self._pending_playback or not isinstance(info, StreamInfo)
                or not info.transient_url or not info.url.startswith(("https://", "http://"))):
            return
        native = getattr(self._engine, "confirmed_position", lambda: (0, 0.0, -1))()
        if native[2] != generation or (native[0] <= 0 and reason != "stall"):
            return
        now = self._recovery_clock()
        while self._recovery_episode_times and now - self._recovery_episode_times[0] >= _RECOVERY_CIRCUIT_WINDOW_S:
            self._recovery_episode_times.popleft()
        self._recovery_episode_number += 1
        from core.playback_trace import request_id
        identity = getattr(getattr(info, "source_context", None), "identity", None)
        from audio.transport_diagnostics import backend_identity, source_fingerprint
        recovery = _RemoteRecovery(
            recovery_id=request_id(), episode_number=self._recovery_episode_number,
            request_id=getattr(self, "_play_request_id", 0),
            engine_generation=generation, query=info.query,
            queue_entry=getattr(self, "_playing_queue_entry", None),
            playing_key=getattr(self, "_playing_queue_key", None),
            position_ms=native[0], observed_at=native[1],
            detected_at=time.monotonic(),
            provider=str(getattr(getattr(identity, "provider", None), "value", "unknown")),
            source_identity=hashlib.sha256(
                (info.video_id or info.track_id or info.query).encode()).hexdigest()[:16],
            failed_fingerprint=hashlib.sha256(info.url.encode()).hexdigest()[:16],
            backend=backend_identity(self._engine.backend),
        )
        self._remote_recovery = recovery
        self._suppress_stats_request_id = recovery.request_id
        diagnostic = getattr(self._engine, "transport_diagnostics", lambda: {})()
        if diagnostic.get("generation") != generation:
            diagnostic = source_fingerprint(info.url)
        diagnostic = {key: value for key, value in diagnostic.items() if key not in {"backend", "generation"}}
        self._recovery_event("REMOTE_FAILURE", recovery, reason=reason, **diagnostic)
        self._streamer.invalidate_prepared(info.query, info.url)
        if recovery.failed_fingerprint not in self._recovery_failed_fingerprints:
            self._recovery_failed_fingerprints.append(recovery.failed_fingerprint)
        if len(self._recovery_episode_times) >= _RECOVERY_CIRCUIT_MAX_EPISODES:
            recovery.state = "circuit_open"
            self._recovery_event("RECOVERY_CIRCUIT_OPEN", recovery,
                                 recent_episodes=len(self._recovery_episode_times),
                                 window_s=_RECOVERY_CIRCUIT_WINDOW_S)
            self._recovery_failed(recovery, "Превышен предел автоматических восстановлений",
                                  reason_code="circuit_open")
            return
        self._recovery_episode_times.append(now)
        self._pending_playback = True
        self._recovery_event("RECOVERY_START", recovery)
        self._render_playback_presentation()
        recovery.resolve_started_ns = time.monotonic_ns()
        self._recovery_event("RECOVERY_RESOLVE_START", recovery)
        self._streamer.resolve(info.query, force=True, attempt=recovery.recovery_id)

    @product_transition()
    def _accept_recovered_source(self, info: StreamInfo) -> None:
        recovery = self._remote_recovery
        if recovery is None or recovery.state != "refreshing":
            return
        if info.play_request_id and info.play_request_id != recovery.recovery_id:
            return  # A late result from another episode cannot cancel this one.
        if (recovery.request_id != getattr(self, "_play_request_id", None)
                or recovery.engine_generation != self._engine.source_generation()
                or recovery.playing_key != getattr(self, "_playing_queue_key", None)
                or info.query != recovery.query):
            self._cancel_remote_recovery()
            return
        if (recovery.queue_entry is not None
                and not any(item is recovery.queue_entry for item in self._playlist.items)
                and getattr(self, "_detached_playing_key", None) != recovery.playing_key):
            self._cancel_remote_recovery()
            return
        fingerprint = hashlib.sha256(info.url.encode()).hexdigest()[:16]
        if fingerprint in self._recovery_failed_fingerprints:
            self._recovery_failed(recovery, "Провайдер повторно вернул отказавший URL",
                                  reason_code="same_failed_url")
            return
        old = self._current_track_info
        info = replace(info, title=old.title, extractor=old.extractor,
                       thumbnail=old.thumbnail, track_id=old.track_id,
                       source_context=old.source_context)
        self._recovery_event("RECOVERY_RESOLVE_OK", recovery, replacement=fingerprint,
                             resolve_delivery_ms=(time.monotonic_ns() - recovery.resolve_started_ns) / 1e6)
        recovery.state = "starting"
        recovery.replacement_generation = self._engine.source_generation() + 1
        self._current_track_info = info
        self._pending_playback = False
        self._engine.set_resolve_token(info.resolve_token)
        self._engine.play_stream(info, fade_in=False)
        if self._engine.source_generation() != recovery.replacement_generation:
            self._recovery_failed(recovery, "Новый источник не принят движком")
            return
        controller = getattr(self, "_orchestration", None)
        if controller is not None:
            controller.accepted(recovery.request_id, recovery.replacement_generation)
        self._recovery_event("RECOVERY_SOURCE_ACCEPTED", recovery)
        self._recovery_deadline_timer.start(8000)
        self._render_playback_presentation()

    def _recovery_seek_ready(self) -> None:
        recovery = self._remote_recovery
        if recovery is not None:
            self._try_recovery_seek(recovery.recovery_id)

    @product_transition()
    def _try_recovery_seek(self, recovery_id: int) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if (recovery is None or recovery.recovery_id != recovery_id or recovery.state != "starting"
                or recovery.replacement_generation != self._engine.source_generation()
                or not self._engine.is_playing()):
            return
        ready = getattr(self._engine, "can_seek_current", lambda: True)()
        if not ready:
            return  # Next backend position/state notification retries without polling.
        recovery.state = "seeking"
        recovery.seek_issued_at = time.monotonic()
        self._recovery_event("RECOVERY_SEEK", recovery)
        self._engine.seek_ms(recovery.position_ms, immediate=True)

    def _advance_remote_recovery(self, recovery: _RemoteRecovery) -> None:
        if recovery.replacement_generation != self._engine.source_generation():
            return
        if recovery.state == "starting":
            self._try_recovery_seek(recovery.recovery_id)
            return
        native = getattr(self._engine, "confirmed_position", lambda: (0, 0.0, -1))()
        if (native[2] == recovery.replacement_generation
                and native[1] > recovery.seek_issued_at
                and native[0] >= recovery.position_ms + 50
                and native[0] - recovery.position_ms <= 1500
                and self._engine.is_playing()):
            recovery.state = "recovered"
            recovery.stable_progress_ms = 0
            recovery.stable_last_position_ms = native[0]
            recovery.stable_last_observed_at = native[1]
            self._recovery_deadline_timer.stop()
            self._recovery_event("RECOVERY_CONFIRMED", recovery, confirmed_position_ms=native[0])
            self._recovery_event("RECOVERY_SUCCESS", recovery, confirmed_position_ms=native[0])
            self._player_bar.clear_error()
            self._render_playback_presentation()

    def _recovery_timeout(self) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state in ("starting", "seeking"):
            self._recovery_failed(recovery, "Не удалось подтвердить продолжение воспроизведения",
                                  reason_code="resume_unconfirmed")

    def _recovery_failed(self, recovery: _RemoteRecovery, message: str,
                         *, reason_code: str = "backend_failed") -> None:
        if recovery is not getattr(self, "_remote_recovery", None):
            return
        self._recovery_event("RECOVERY_FAILED", recovery, reason=reason_code)
        self._recovery_seek_timer.stop()
        self._recovery_deadline_timer.stop()
        self._remote_recovery = None
        self._pending_playback = False
        controller = getattr(self, "_orchestration", None)
        if (controller is not None and self._accepted_queue_index() is not None
                and controller.active_failure(
                recovery.request_id, recovery.query, self._engine.source_generation())):
            return
        self._set_terminal_playback_error(message, query=recovery.query, backend=True)

    def _retry_prepared_source(self) -> None:
        context = self._cached_retry_context
        self._cached_retry_context = None
        if context is None or getattr(self, "_shutdown_started", False) or self._pending_playback:
            return
        generation, info, index, entry = context
        if (generation != self._engine.source_generation()
                or index != self._playlist.current_index
                or self._playlist.get_current() is not entry):
            return
        self._request_playback(info.query, from_queue=True, force=True, _retry=True)

    def _on_terminal_source_failure(self, generation: int, message: str) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and generation == recovery.replacement_generation:
            self._recovery_failed(recovery, "backend_error")
            return
        if (getattr(self, "_shutdown_started", False) or self._pending_playback
                or generation != self._engine.source_generation()):
            return
        self._on_playback_error(message, terminal=True)

    def _set_terminal_playback_error(self, detail: str, *, query: str = "",
                                     backend: bool = False, pending: bool = False) -> None:
        source = query or getattr(self, "_last_requested_query", "")
        if backend:
            info = getattr(self, "_current_track_info", None)
            source = query or getattr(info, "query", "") or source
        entry = (getattr(self, "_pending_request_metadata", None) if pending
                 else getattr(self, "_playing_queue_entry", None))
        category, user_message = _playback_failure_message(detail, backend=backend)
        title = str(getattr(entry, "title", "") or "").strip()
        if title:
            short_category = {
                "NETWORK": "Проблема с сетью",
                "SOURCE_UNAVAILABLE": "Источник недоступен",
                "LOCAL_FILE_MISSING": "Файл не найден",
                "PLAYBACK": "Ошибка воспроизведения",
                "UNKNOWN": "Не удалось воспроизвести",
            }[category]
            user_message = f"{title[:18]}{'…' if len(title) > 18 else ''}\n{short_category}"
        self._terminal_playback_error = {
            "request_id": getattr(self, "_play_request_id", None),
            "category": category, "message": user_message,
            "query": source, "queue_entry": entry,
        }
        safe_detail = re.sub(r"https?://\S+", "[url]", str(detail or ""))[:160]
        fingerprint = hashlib.sha256(source.encode()).hexdigest()[:12] if source else "none"
        logger.warning("Playback failure class=%s request=%s source=%s backend=%s recovery=%s detail=%s",
                       category, getattr(self, "_play_request_id", None), fingerprint,
                       getattr(self._engine, "backend", "unknown"),
                       getattr(getattr(self, "_remote_recovery", None), "state", "none"), safe_detail)
        self._append_log(user_message)
        self._render_playback_presentation()

    def _on_playback_error(self, message: str, *, terminal: bool = False) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state in ("starting", "seeking"):
            self._recovery_failed(recovery, "backend_error")
            return
        info = getattr(self, "_current_track_info", None)
        # VLC fallback reports an informational error while Qt continues. Retry
        # only a terminal engine source failure, never that handoff notification.
        terminal = terminal or getattr(self._engine, "_source_error_reported", False)
        fallback = "передан Qt" in message or "VLC не смог" in message or "VLC backend unavailable" in message
        if fallback:
            self._append_log("Переключение аудиобэкенда на Qt")
            return
        if not terminal:
            logger.warning("Nonterminal playback notification: %s",
                           re.sub(r"https?://\S+", "[url]", str(message))[:160])
            return
        if self._pending_playback:
            # An outgoing source may fail while a newer selection is resolving.
            # It cannot publish an error over the newer user intent.
            logger.info("Ignored outgoing-source error during newer playback request")
            return
        if (terminal and not fallback and not self._pending_playback
                and not getattr(self, "_shutdown_started", False)
                and isinstance(info, StreamInfo) and info.transient_url
                and (self._engine.backend != "native" or
                     (self._engine.backend_identity is None and
                      getattr(self._engine._native, 'error_code', None) == 'RemoteAuthorizationExpired'))
                and info.resolution_cache_hit and not getattr(self, "_prepared_retry_used", False)
                and hasattr(self, "_cached_retry_timer")):
            index = self._accepted_queue_index()
            if index is not None and index == self._playlist.current_index:
                self._prepared_retry_used = True
                self._streamer.invalidate_prepared(info.query)
                self._cached_retry_context = (self._engine.source_generation(), info, index,
                                              self._playlist.get_current())
                self._cached_retry_timer.start(0)
                return
        controller = getattr(self, "_orchestration", None)
        if (terminal and not fallback and not self._pending_playback
                and controller is not None and isinstance(info, StreamInfo)
                and self._engine.backend != "native"
                and controller.terminal_failure(getattr(self, "_play_request_id", None), info.query, self._engine.source_generation())):
            return
        self._set_terminal_playback_error(message, backend=True)

    def _on_resolve_failed(self, query: str, error: str) -> None:
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state == "refreshing" and query == recovery.query:
            self._recovery_failed(recovery, "fresh_resolve_failed", reason_code="resolve_failed")
            return
        if not self._pending_playback:
            return
        controller = getattr(self, "_orchestration", None)
        if controller is not None and controller.terminal_failure(getattr(self, "_play_request_id", None), query):
            return
        self._finalize_resolve_failed(query, error)

    @product_transition()
    def _finalize_resolve_failed(self, query: str, error: str) -> None:
        self._set_terminal_playback_error(error, query=query, pending=True)
        if self._pending_playback and self._from_queue and self._playlist._explicit_selection:
            self._playlist.mark_failed(self._playlist.current_index)
        self._stop_crossfade_timer()
        self._pending_playback = False
        self._from_queue = False
        playing = getattr(self, "_playing_queue_key", None)
        if playing:
            index = self._accepted_queue_index()
            if index is not None:
                current = self._playlist.play_at_index(index)
                self._on_show_track_title_from_metadata(current)
                self._fetch_lyrics_for_current_track()
            else:
                # A replaced Play All queue may no longer contain the old
                # source. Stop it rather than associating its EOF with a new row.
                if playing != getattr(self, "_detached_playing_key", None):
                    self._engine.clear_source()
                    self._current_track_info = None
                    self._playing_queue_key = None
                else:
                    self._playlist.detach_selection()
        self._render_playback_presentation()
        self._update_queue_widget()

    def _on_busy(self, busy: bool) -> None:
        # Search/profile work shares this global activity signal. It must not
        # overwrite the title of the currently sounding track.
        self._dashboard_search.setProperty("busy", getattr(self, "_search_loading", False))

    @product_transition(TransitionOwner.COMPLETION)
    def _on_playback_finished(self) -> None:
        """EOF from the outgoing source cannot supersede a pending manual choice."""
        recovery = getattr(self, "_remote_recovery", None)
        if recovery is not None and recovery.state in ("refreshing", "starting", "seeking"):
            return
        if not self._pending_playback:
            if not self.play_next_track(automatic=True):
                self._playback_ended = True
                self._render_playback_presentation()

    def _accepted_queue_index(self):
        key = getattr(self, "_playing_queue_key", None)
        if not key or key == getattr(self, "_detached_playing_key", None):
            return None
        entry = getattr(self, "_playing_queue_entry", None)
        for index, track in enumerate(self._playlist.items):
            if track is entry:
                return index
        current = self._playlist.current_index
        if current >= 0 and self._playlist._track_key(self._playlist.items[current]) == key:
            return current
        return next((i for i, track in enumerate(self._playlist.items) if self._playlist._track_key(track) == key), None)

    def _update_queue_widget(self) -> None:
        self._update_queue_undo_controls()
        if getattr(self, "_mpris", None) is not None:
            self._mpris.refresh()
        if hasattr(self, "_queue_model"):
            key = getattr(self, "_playing_queue_key", None)
            accepted = bool(key and self._engine.has_source())
            self._queue_model.set_playback(key=key,
                pending=self._pending_queue_key if self._pending_playback else None,
                playing=getattr(self, "_queue_is_playing", False), accepted=accepted,
                accepted_index=self._accepted_queue_index(), shuffle=self._shuffle)
            info = getattr(self, "_current_track_info", None)
            if accepted and info:
                detached = self._accepted_queue_index() is None
                state = "Играет" if self._queue_is_playing else "Пауза / завершён"
                self._queue_page.current_label.setText(f"{state}{' вне очереди' if detached else ''}: {info.title}")
            else:
                self._queue_page.current_label.setText("Нет принятого аудиоисточника — выберите трек")
            return
    @product_transition()
    def _on_queue_play_clicked(self, metadata: TrackMetadata, index: int | None = None) -> None:
        if index is not None:
            self._playlist.play_at_index(index)
        self._play_queue_item(metadata)

    def _on_add_queue_to_playlist(self, metadata: TrackMetadata) -> None:
        """Handle add to playlist request from queue items."""
        playlists = self._user_playlist_manager.get_all_playlists()
        
        if not playlists:
            # No playlists exist, offer to create one
            reply = QInputDialog.getText(
                self,
                "Create Playlist",
                "No playlists exist. Create a new playlist:",
            )
            if reply[0] and reply[1]:
                name = reply[0].strip()
                if name:
                    playlist_id = self._user_playlist_manager.create_playlist(name)
                    if playlist_id:
                        self._add_metadata_to_playlist(playlist_id, metadata)
            return

        # Create menu with existing playlists
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: 1px solid #3a3a3a;
            }
            QMenu::item {
                padding: 8px 20px;
            }
            QMenu::item:selected {
                background-color: #3ddc84;
                color: #141414;
            }
        """)

        # Add option to create new playlist
        create_action = menu.addAction("+ Create New Playlist")
        create_action.triggered.connect(lambda: self._create_playlist_and_add_metadata(metadata))

        menu.addSeparator()

        # Add existing playlists
        for playlist in playlists:
            action = menu.addAction(playlist.name)
            action.triggered.connect(lambda checked, p=playlist: self._add_metadata_to_playlist(p.id, metadata))

        try:
            menu.exec(QCursor.pos())
        finally:
            menu.deleteLater()

    def _create_playlist_and_add_metadata(self, metadata: TrackMetadata) -> None:
        """Create a new playlist and add the metadata to it."""
        name, ok = QInputDialog.getText(
            self,
            "Create Playlist",
            "Enter playlist name:"
        )
        if ok and name.strip():
            playlist_id = self._user_playlist_manager.create_playlist(name.strip())
            if playlist_id:
                self._add_metadata_to_playlist(playlist_id, metadata)

    def _add_track_to_playlist(self, playlist_id: int, track: YTMusicTrack) -> None:
        """Add a track to a specific playlist."""
        track_data = {
            "video_id": track.video_id,
            "title": track.title,
            "artist": ", ".join(track.artists) if track.artists else "",
            "thumbnail": track.thumbnail,
            "duration": 0,  # Duration will be set when played
            "stream_url": "",
            "track_id": "youtube:" + track.video_id,
        }
        
        success = self._user_playlist_manager.add_track_to_playlist(playlist_id, track_data)
        if success:
            self._append_log(f"Added '{track.title}' to playlist")
            # Refresh playlist widget if it's visible
            if hasattr(self, '_playlist_list_widget'):
                self._playlist_list_widget.refresh()
        else:
            self._append_log("Не удалось добавить трек: он уже есть или запись недоступна")

    def _add_metadata_to_playlist(self, playlist_id: int, metadata: TrackMetadata) -> None:
        """Add metadata to a specific playlist."""
        track_data = self._playlist_data_from_metadata(metadata)
        success = self._user_playlist_manager.add_track_to_playlist(playlist_id, track_data)
        if success:
            self._append_log(f"Added '{metadata.title}' to playlist")
            if hasattr(self, '_playlist_list_widget'):
                self._playlist_list_widget.refresh()
        else:
            self._append_log("Не удалось добавить трек: он уже есть или запись недоступна")

    def _playlist_data_from_metadata(self, metadata: TrackMetadata) -> dict:
        from utils.track_identity import playable_source
        source = playable_source({"track_id": metadata.track_id, "video_id": metadata.video_id,
                                  "stream_url": metadata.stream_url, "webpage_url": metadata.webpage_url})
        return {
            "video_id": metadata.video_id,
            "track_id": self._playlist._track_key(metadata),
            "title": metadata.title,
            "artist": metadata.artist,
            "thumbnail": metadata.cover_url,
            "duration": int(metadata.duration_s * 1000) if metadata.duration_s else 0,
            "stream_url": source,
            "canonical_id": metadata.canonical_id,
            "persistent_source": metadata.persistent_source,
        }

    def _save_queue_as_playlist(self) -> None:
        tracks = list(self._playlist.items)
        if not tracks:
            self.statusBar().showMessage("Очередь пуста — сохранять нечего.", 5000)
            return
        name, ok = QInputDialog.getText(self, "Создать плейлист", "Название плейлиста:")
        if not ok or not name.strip():
            return
        data = [self._playlist_data_from_metadata(track) for track in tracks]
        result = self._user_playlist_manager.create_playlist_with_tracks(name.strip(), data)
        if result is None:
            return
        playlist_id, saved = result
        skipped = len(tracks) - saved
        message = f"Плейлист сохранён: {saved} треков"
        if skipped:
            message += f"; повторы пропущены: {skipped}"
        self.statusBar().showMessage(message, 8000)
        logger.info("Queue saved playlist_id=%s rows=%s skipped=%s", playlist_id, saved, skipped)

    def _toggle_favorite_from_queue(self, metadata: TrackMetadata) -> None:
        # Use metadata directly from TrackMetadata
        is_fav = self._safe_toggle_favorite({
            "video_id": metadata.video_id,
            "track_id": self._playlist._track_key(metadata),
            "stream_url": metadata.stream_url,
            "title": metadata.title,
            "artist": metadata.artist,
            "thumbnail": metadata.cover_url,
            "duration": int(metadata.duration_s),
        })
        if is_fav is None:
            return
        self._append_log(f"{'Added to' if is_fav else 'Removed from'} favorites: {metadata.title}")
        self._update_queue_widget()
        self._update_fav_button()
        self._refresh_favorites_ui()

    def _on_playlist_selected(self, playlist_id: int) -> None:
        """Handle playlist selection from the playlist list."""
        from integrations.playlist_manager import Playlist

        playlist = self._user_playlist_manager.get_playlist(playlist_id)
        if playlist:
            self._show_playlist_page(playlist)

    def _on_create_playlist(self) -> None:
        """Handle create playlist request."""
        from PyQt6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(
            self,
            "Create Playlist",
            "Enter playlist name:"
        )
        if ok and name.strip():
            self._user_playlist_manager.create_playlist(name.strip())

    def _show_playlist_page(self, playlist, *, record: bool = True) -> None:
        """Show the page for a specific playlist."""
        from integrations.playlist_manager import Playlist

        if not isinstance(playlist, Playlist):
            return

        origin = self._capture_navigation_entry()
        # Keep the list page alive; only one detail widget is retained.
        if self._current_playlist_page is None or self._current_playlist_id != playlist.id:
            old = self._current_playlist_page
            if old is not None:
                self._stacked_widget.removeWidget(old)
                old.deleteLater()
            self._current_playlist_page = PlaylistPage(playlist, self._user_playlist_manager)
            self._current_playlist_page.play_all_requested.connect(self._on_playlist_play_all)
            self._current_playlist_page.shuffle_requested.connect(self._on_playlist_shuffle)
            self._current_playlist_page.add_all_to_queue_requested.connect(self._add_playlist_all_to_queue)
            self._current_playlist_page.play_next_requested.connect(self._play_album_next)
            self._current_playlist_page.track_selected.connect(self._on_playlist_track_selected)
            self._current_playlist_page.track_queue_requested.connect(self._add_search_track_to_queue)
            self._current_playlist_page.track_next_requested.connect(self._play_search_track_next)
            self._current_playlist_page.favorite_requested.connect(self._on_playlist_favorite_requested)
            self._current_playlist_page.add_to_playlist_requested.connect(self._on_spotify_add_to_playlist)
            self._current_playlist_page.back_requested.connect(self._on_playlist_back)
            self._stacked_widget.addWidget(self._current_playlist_page)
        self._current_playlist_id = playlist.id
        self._navigate_to_page(self._current_playlist_page, record=record, origin=origin)

    def _on_playlist_back(self) -> None:
        """Handle back button from playlist page."""
        if self._navigation_index > 0:
            self._navigate_back()
        else:
            self._navigate_to_page(self._playlists_page)

    def _on_playlist_play_all(self, tracks: list) -> None:
        if tracks:
            self._play_all_tracks(tracks)

    def _on_playlist_shuffle(self, tracks_data: list) -> None:
        """Handle shuffle from playlist."""
        self._on_playlist_play_all(tracks_data)  # Same logic, tracks are already shuffled

    def _on_playlist_track_selected(self, track_data: dict) -> None:
        """Handle track selection from playlist."""
        self._play_track_from_data(track_data)

    def _on_saved_playlist_track_added(self, playlist_id: int, _row_id: int) -> None:
        page = self._current_playlist_page
        if page is not None and self._current_playlist_id == playlist_id:
            page.refresh()

    @product_transition()
    def _add_playlist_all_to_queue(self, tracks: list[dict]) -> None:
        if tracks:
            self._playlist.append_batch([self._metadata_from_data(data) for data in tracks])

    def _on_add_to_playlist(self, track: YTMusicTrack) -> None:
        """Handle add to playlist request from context menu."""
        playlists = self._user_playlist_manager.get_all_playlists()
        
        if not playlists:
            # No playlists exist, offer to create one
            reply = QInputDialog.getText(
                self,
                "Create Playlist",
                "No playlists exist. Create a new playlist:",
            )
            if reply[0] and reply[1]:
                name = reply[0].strip()
                if name:
                    playlist_id = self._user_playlist_manager.create_playlist(name)
                    if playlist_id:
                        self._add_track_to_playlist(playlist_id, track)
            return

        # Create menu with existing playlists
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: 1px solid #3a3a3a;
            }
            QMenu::item {
                padding: 8px 20px;
            }
            QMenu::item:selected {
                background-color: #3ddc84;
                color: #141414;
            }
        """)

        # Add option to create new playlist
        create_action = menu.addAction("+ Create New Playlist")
        create_action.triggered.connect(lambda: self._create_playlist_and_add_track(track))

        menu.addSeparator()

        # Add existing playlists
        for playlist in playlists:
            action = menu.addAction(playlist.name)
            action.triggered.connect(lambda checked, p=playlist: self._add_track_to_playlist(p.id, track))

        try:
            menu.exec(QCursor.pos())
        finally:
            menu.deleteLater()

    def _create_playlist_and_add_track(self, track: YTMusicTrack) -> None:
        """Create a new playlist and add the track to it."""
        name, ok = QInputDialog.getText(
            self,
            "Create Playlist",
            "Enter playlist name:"
        )
        if ok and name.strip():
            playlist_id = self._user_playlist_manager.create_playlist(name.strip())
            if playlist_id:
                self._add_track_to_playlist(playlist_id, track)

    @staticmethod
    def _metadata_from_data(track_data: dict) -> TrackMetadata:
        video_id = track_data.get("video_id") or track_data.get("videoId") or ""
        from utils.track_identity import playable_source
        source = (track_data.get("url") or track_data.get("stream_url") or
                  track_data.get("webpage_url") or track_data.get("link") or "")
        source = source or playable_source(track_data)
        artist = track_data.get("artist") or track_data.get("artists") or ""
        if isinstance(artist, list):
            artist = ", ".join(a.get("name", "") if isinstance(a, dict) else str(a) for a in artist)
        title = track_data.get("title") or track_data.get("name") or ""
        if not source and not video_id:
            source = f"{artist} {title}".strip()
        duration = track_data.get("duration_seconds", track_data.get("duration_s", 0))
        if "duration_ms" in track_data:
            duration = (track_data.get("duration_ms") or 0) / 1000.0
        elif "duration" in track_data:
            # Saved playlists store duration in milliseconds; colon strings
            # from search explicitly carry minutes/seconds.
            raw = track_data.get("duration") or 0
            if isinstance(raw, str) and ":" in raw:
                duration = 0
                for part in raw.split(":"):
                    duration = duration * 60 + float(part)
            elif isinstance(raw, (int, float)):
                duration = raw / 1000.0
        album = track_data.get("album") or ""
        if isinstance(album, dict):
            album = album.get("name") or album.get("title") or ""
        return TrackMetadata(title, artist, track_data.get("thumbnail") or track_data.get("cover_url", ""),
                             source, str(video_id), float(duration),
                             track_data.get("webpage_url", ""), track_data.get("track_id", ""), str(album),
                             track_data.get("source_context"),
                             str(track_data.get("artist_browse_id") or ""),
                             str(track_data.get("album_browse_id") or ""),
                             queue_entry_id=track_data.get('queue_entry_id') or str(uuid4()),
                             canonical_id=track_data.get('canonical_id'),
                             original_source_identity=(decode_identity(track_data.get('original_source_identity'))
                                 if isinstance(track_data.get('original_source_identity'), dict) else
                                 track_data.get('original_source_identity') or
                                 getattr(track_data.get('source_context'), 'identity', None)),
                             selected_source_identity=(decode_identity(track_data.get('selected_source_identity'))
                                 if isinstance(track_data.get('selected_source_identity'), dict) else
                                 track_data.get('selected_source_identity')),
                             metadata_authority=track_data.get('metadata_authority', 'original_selection'),
                             persistent_source=(StablePersistentSource(**track_data['persistent_source'])
                                 if isinstance(track_data.get('persistent_source'), dict) else
                                 track_data.get('persistent_source')),
                             requires_resolution=track_data.get('requires_resolution', False))

    @product_transition()
    def _play_all_tracks(self, tracks: list) -> None:
        metadata = [self._metadata_from_data(track) for track in tracks]
        snapshot = self._playlist.undo_snapshot() if self._playlist.items else None
        self._playlist.set_tracks(metadata)
        self._play_queue_item(self._playlist.get_current())
        if snapshot is not None:
            self._offer_queue_undo(snapshot, "Очередь заменена")

    @product_transition()
    def _play_track_from_data(self, track_data: dict) -> None:
        metadata = self._metadata_from_data(track_data)
        if not self._stream_query(metadata):
            self._request_playback("")
            return
        index = self._playlist.add_track(metadata)
        self._playlist.play_at_index(index)
        self._play_queue_item(metadata)

    def _on_playlist_current_changed(self, index: int) -> None:
        metadata = self._playlist.get_current()
        key = self._playlist._track_key(metadata) if metadata else None
        if key != getattr(self, "_last_selected_queue_key", None) and hasattr(self, "_lyrics_widget"):
            # Reorder changes a numeric index without changing the selected track.
            detached = getattr(self, "_detached_playing_key", None)
            if not (key is None and detached and detached == getattr(self, "_playing_queue_key", None)):
                if key != getattr(self, "_playing_queue_key", None) and key != getattr(self, "_pending_queue_key", None):
                    self._lyrics_widget.clear()
        self._last_selected_queue_key = key
        self._update_queue_widget()
        self._update_history_highlighting()  # Update history highlighting when current track changes

    def _update_history_highlighting(self) -> None:
        """Update highlighting in history widget to show currently playing track."""
        if not hasattr(self, "_history_widget"):
            return
        
        current_key = self._playing_queue_key
        
        for i in range(self._history_widget.count()):
            item = self._history_widget.item(i)
            if item:
                entry = item.data(Qt.ItemDataRole.UserRole)
                widget = self._history_widget.itemWidget(item)
                if entry and widget:
                    is_playing = bool(current_key and entry.get("track_id") == current_key)
                    # History rows always issue Play; the highlight marks the
                    # accepted track, but must not advertise a Pause action.
                    widget.set_playing(is_playing, pause_action=False)
                    item.setSelected(is_playing)

    def _playerbar_track(self) -> TrackMetadata | None:
        """Accepted source identity, independent of queue selection or resolve."""
        metadata = getattr(self, "_playing_queue_entry", None)
        if (metadata is not None and self._engine.has_source()
                and self._playlist._track_key(metadata) == getattr(self, "_playing_queue_key", None)):
            return metadata
        return None

    def _accepted_source_label(self, current: TrackMetadata) -> str:
        """Describe the accepted transport source, not its metadata provider."""
        if self._playlist._track_key(current).startswith("local:"):
            return "Источник воспроизведения: локальный файл"
        info = getattr(self, "_current_track_info", None)
        source = str(getattr(info, "webpage_url", "") or getattr(info, "url", "") or "")
        host = (urlparse(source).hostname or "").lower()
        if host == "music.youtube.com":
            return "Источник воспроизведения: YouTube Music"
        if host in {"youtube.com", "www.youtube.com", "youtu.be"} or host.endswith(".googlevideo.com"):
            return "Источник воспроизведения: YouTube"
        return "Источник воспроизведения: неизвестен"

    def _show_current_in_queue(self) -> None:
        if self._playerbar_track() is None:
            return
        self._navigate_to_page(self._queue_page)
        index = self._accepted_queue_index()
        view = self._queue_page.view
        if index is None:
            view.clearSelection()
            view.selectionModel().clearCurrentIndex()
            self._queue_page.current_label.setText(
                f"Играет вне очереди: {self._playerbar_track().title}")
            return
        model_index = self._queue_model.index(index, 0)
        view.setCurrentIndex(model_index)

        def scroll_to_accepted():
            if (self._stacked_widget.currentWidget() is self._queue_page
                    and self._accepted_queue_index() == index):
                view.scrollTo(model_index, view.ScrollHint.PositionAtCenter)

        QTimer.singleShot(0, scroll_to_accepted)

    def _open_current_artist(self) -> None:
        current = self._playerbar_track()
        if current is None:
            return
        if (self._playlist._track_key(current).startswith("local:")
                and current.artist in self._library_page.artists):
            self._open_local_artist(current.artist)
        elif current.artist_browse_id:
            self._on_spotify_artist_selected(current.artist_browse_id,
                                             {"browse_id": current.artist_browse_id,
                                              "name": current.artist})

    def _open_current_album(self) -> None:
        current = self._playerbar_track()
        if current is None:
            return
        key = (current.artist, current.album)
        if (self._playlist._track_key(current).startswith("local:")
                and key in self._library_page.albums):
            self._open_local_album(key)
        elif current.album_browse_id:
            self._on_spotify_album_selected({"browse_id": current.album_browse_id,
                                             "title": current.album, "artist": current.artist,
                                             "artist_browse_id": current.artist_browse_id})

    def _on_fav_clicked(self) -> None:
        current = self._playerbar_track()
        if current:
            # Use metadata directly from TrackMetadata
            try:
                is_fav = self._db.toggle_favorite({
                    "video_id": current.video_id,
                    "track_id": self._playlist._track_key(current),
                    "stream_url": current.stream_url,
                    "title": current.title,
                    "artist": current.artist,
                    "thumbnail": current.cover_url,
                    "duration": int(current.duration_s),
                })
            except Exception as exc:
                logger.warning("Cannot update PlayerBar favorite: %s", type(exc).__name__)
                self._append_log("Не удалось изменить избранное")
                return
            if is_fav:
                # Create StreamInfo for favorites list
                info = StreamInfo(
                    query=self._stream_query(current),
                    track_id=self._playlist._track_key(current),
                    url=current.stream_url,
                    title=current.title,
                    duration_s=current.duration_s,
                    webpage_url=current.webpage_url,
                    extractor=current.artist,
                    video_id=current.video_id,
                    thumbnail=current.cover_url,
                )
                self._playlist._favorites.append(info)
            else:
                self._playlist._favorites = [
                    f
                    for f in self._playlist._favorites
                    if f.track_id != self._playlist._track_key(current)
                ]
            self._playlist.favorites_changed.emit()
            self._update_fav_button()
            self._refresh_favorites_ui()
            self._update_queue_widget()

    def _on_playlist_favorite_requested(self, track: dict, row: TrackItemWidget) -> None:
        metadata = self._metadata_from_data(track)
        try:
            is_favorite = self._db.toggle_favorite({
                "video_id": metadata.video_id,
                "track_id": self._playlist._track_key(metadata),
                "stream_url": metadata.stream_url,
                "title": metadata.title,
                "artist": metadata.artist,
                "thumbnail": metadata.cover_url,
                "duration": int(metadata.duration_s),
            })
        except Exception as exc:
            logger.warning("Cannot update playlist favorite: %s", type(exc).__name__)
            self._append_log("Не удалось изменить избранное")
            return
        row.set_favorite(is_favorite)
        self._update_fav_button()
        self._refresh_favorites_ui()

    def _update_fav_button(self) -> None:
        current = self._playerbar_track()
        if current:
            try:
                is_fav = self._db.is_favorite(self._playlist._track_key(current))
            except (sqlite3.Error, OSError) as exc:
                self._storage_notice("Прочитать избранное", exc)
                return
            self._player_bar.set_favorite(is_fav)
        else:
            self._player_bar.set_favorite(False)

    def _refresh_favorites_ui(self) -> None:
        """Reload the Favorites page immediately after a like/unlike."""
        if hasattr(self, "_recommendations"):
            self._recommendations.invalidate()
        self._load_favorites()
        page = getattr(self, "_current_playlist_page", None)
        if page is not None:
            page.refresh_favorite_states()
        if hasattr(self, "_recommendations_page") and self._stacked_widget.currentWidget() is self._recommendations_page:
            self._refresh_recommendations()

    def _load_favorites(self) -> None:
        if not hasattr(self, "_favorites_widget"):
            return
        try:
            favorites = self._db.get_favorites()
        except (sqlite3.Error, OSError) as exc:
            self._storage_notice("Загрузить избранное", exc)
            self._favorites_empty.setText("Не удалось загрузить избранное. Повторите попытку позже.")
            self._favorites_empty.show()
            return
        self._favorites_widget.clear()
        self._playlist._favorites.clear()
        self._load_favorites_from_db(favorites)
        self._favorites_empty.setText("Здесь появятся треки, которые вы добавите в избранное. Ищите музыку и нажимайте ♥.")
        self._favorites_empty.setVisible(not favorites)

    def _load_favorites_from_db(self, favorites: list[dict] | None = None) -> None:
        if favorites is None:
            favorites = self._db.get_favorites()
        for fav in favorites:
            video_id = fav["video_id"]
            
            # Try to get metadata from cache for cached tracks
            title = fav["title"]
            artist = fav["artist"]
            thumbnail = fav["thumbnail"]
            
            if video_id:
                cached_metadata = _get_track_metadata(video_id)
                if cached_metadata:
                    title = cached_metadata.get("title", title)
                    artist = cached_metadata.get("artist", artist)
                    thumbnail = cached_metadata.get("thumbnail", thumbnail)
            
            info = StreamInfo(
                track_id=fav.get("track_id", ""),
                query=fav.get("query") or fav.get("stream_url") or video_id,
                url=fav.get("stream_url") or (fav.get("track_id", "")[6:] if fav.get("track_id", "").startswith("local:") else ""),
                title=title,
                duration_s=float(fav["duration"] or 0),
                webpage_url=f"https://www.youtube.com/watch?v={video_id}" if video_id else "",
                extractor=artist,
                video_id=video_id,
                thumbnail=thumbnail,
            )
            self._playlist._favorites.append(info)

            clean_title, clean_artist, album = clean_track_metadata(title, artist)
            duration = _fmt_ms(int(fav["duration"] or 0) * 1000)

            # Don't show "Unknown artist" if we have actual artist data
            display_artist = clean_artist if clean_artist and clean_artist != "Unknown artist" else (artist if artist else "")

            track_widget = TrackItemWidget(
                title=clean_title,
                artist=display_artist,
                album=album,
                duration=duration,
                thumbnail=thumbnail if thumbnail else "",  # Ensure thumbnail is loaded if available
                is_favorite=True,
            )
            # Pass the enriched StreamInfo object instead of the raw dict
            track_widget.play_clicked.connect(lambda inf=info: self._on_favorite_play_clicked_with_info(inf))
            track_widget.fav_clicked.connect(lambda f=fav: self._toggle_favorite_from_list(f))
            track_widget.add_to_playlist_requested.connect(lambda f=fav: self._on_add_favorite_to_playlist(f))

            item = QListWidgetItem()
            item.setSizeHint(track_widget.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, info)  # Store StreamInfo instead of dict
            self._favorites_widget.addItem(item)
            self._favorites_widget.setItemWidget(item, track_widget)

        if favorites:
            self._append_log(f"Загружено {len(favorites)} избранных треков")

    @product_transition()
    def _on_favorite_play_clicked_with_info(self, info: StreamInfo) -> None:
        """Play a favorite track using the enriched StreamInfo object."""
        # Create TrackMetadata with full information
        title = info.title
        artist = info.extractor
        cover_url = info.thumbnail
        stream_url = info.url or (info.query if not info.video_id else "")
        video_id = info.video_id
        
        # Enrich metadata from cache if video_id is available
        if video_id:
            cached_metadata = _get_track_metadata(video_id)
            if cached_metadata:
                title = cached_metadata.get("title", title)
                artist = cached_metadata.get("artist", artist)
                cover_url = cached_metadata.get("thumbnail", cover_url)
        
        controller = getattr(self, "_orchestration", None)
        incoming_context = (controller.payload.get("source_context")
                            if controller is not None and controller.generation == getattr(self, "_play_request_id", None)
                            else None)
        if getattr(getattr(incoming_context, "identity", None), "provider_id", None) != info.video_id:
            incoming_context = None
        metadata = TrackMetadata(
            title=title,
            artist=artist,
            cover_url=cover_url,
            stream_url=stream_url,
            video_id=video_id,
            duration_s=info.duration_s,
            webpage_url=info.webpage_url,
            track_id=info.track_id,
        )
        
        # Add to queue with full metadata
        new_idx = self._playlist.add_track(metadata)
        self._playlist.play_at_index(new_idx)
        self._play_queue_item(metadata)

    def _on_favorite_play_clicked(self, fav: dict) -> None:
        from utils.track_identity import playable_source
        url = playable_source(fav)
        self._from_queue = False
        self._request_playback(url)

    def _on_add_favorite_to_playlist(self, fav: dict) -> None:
        """Handle add to playlist request from favorites items."""
        playlists = self._user_playlist_manager.get_all_playlists()
        
        if not playlists:
            # No playlists exist, offer to create one
            reply = QInputDialog.getText(
                self,
                "Create Playlist",
                "No playlists exist. Create a new playlist:",
            )
            if reply[0] and reply[1]:
                name = reply[0].strip()
                if name:
                    playlist_id = self._user_playlist_manager.create_playlist(name)
                    if playlist_id:
                        self._add_fav_to_playlist(playlist_id, fav)
            return

        # Create menu with existing playlists
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: 1px solid #3a3a3a;
            }
            QMenu::item {
                padding: 8px 20px;
            }
            QMenu::item:selected {
                background-color: #3ddc84;
                color: #141414;
            }
        """)

        # Add option to create new playlist
        create_action = menu.addAction("+ Create New Playlist")
        create_action.triggered.connect(lambda: self._create_playlist_and_add_fav(fav))

        menu.addSeparator()

        # Add existing playlists
        for playlist in playlists:
            action = menu.addAction(playlist.name)
            action.triggered.connect(lambda checked, p=playlist: self._add_fav_to_playlist(p.id, fav))

        try:
            menu.exec(QCursor.pos())
        finally:
            menu.deleteLater()

    def _create_playlist_and_add_fav(self, fav: dict) -> None:
        """Create a new playlist and add the favorite to it."""
        name, ok = QInputDialog.getText(
            self,
            "Create Playlist",
            "Enter playlist name:"
        )
        if ok and name.strip():
            playlist_id = self._user_playlist_manager.create_playlist(name.strip())
            if playlist_id:
                self._add_fav_to_playlist(playlist_id, fav)

    def _add_fav_to_playlist(self, playlist_id: int, fav: dict) -> None:
        """Add a favorite to a specific playlist."""
        duration_ms = round(float(fav.get("duration") or 0) * 1000)
        track_data = {
            "video_id": fav.get("video_id", ""),
            "title": fav.get("title", ""),
            "artist": fav.get("artist", ""),
            "thumbnail": fav.get("thumbnail", ""),
            "duration": duration_ms,
            "stream_url": fav.get("stream_url", ""),
            "track_id": fav.get("track_id", ""),
        }
        
        success = self._user_playlist_manager.add_track_to_playlist(playlist_id, track_data)
        if success:
            self._append_log(f"Added '{fav.get('title', 'Unknown')}' to playlist")
            # Refresh playlist widget if it's visible
            if hasattr(self, '_playlist_list_widget'):
                self._playlist_list_widget.refresh()
        else:
            self._append_log("Не удалось добавить трек: он уже есть или запись недоступна")

    def _toggle_favorite_from_list(self, fav: dict) -> None:
        is_fav = self._safe_toggle_favorite(fav)
        if is_fav is None:
            return
        self._append_log(f"{'Added to' if is_fav else 'Removed from'} favorites: {fav['title']}")
        self._update_fav_button()
        self._refresh_favorites_ui()

    def _load_history_from_db(self) -> None:
        if not hasattr(self, "_history_widget"):
            return
        try:
            history = self._db.get_history()
        except (sqlite3.Error, OSError) as exc:
            self._storage_notice("Загрузить историю", exc)
            self._history_empty.setText("Не удалось загрузить историю. Повторите попытку позже.")
            self._history_empty.show()
            return
        self._history_widget.clear()
        self._history_empty.setText("История появится после первого подтверждённого воспроизведения.")
        self._history_empty.setVisible(not history)
        for entry in history:
            entry_url = entry.get("url") or entry.get("query") or ""
            video_id = entry.get("video_id", "")
            
            # Try to get metadata from cache for cached tracks
            title = entry["title"]
            artist = entry["artist"]
            thumbnail = entry["thumbnail"]
            
            if video_id:
                cached_metadata = _get_track_metadata(video_id)
                if cached_metadata:
                    title = cached_metadata.get("title", title)
                    artist = cached_metadata.get("artist", artist)
                    thumbnail = cached_metadata.get("thumbnail", thumbnail)
            
            clean_title, clean_artist = beautify_cached_display_name(
                title, artist, raw_path_or_url=entry_url
            )
            duration = _fmt_ms(int(entry["duration"] or 0) * 1000)
            try:
                is_fav = self._db.is_favorite(entry.get("track_id") or video_id)
            except (sqlite3.Error, OSError) as exc:
                self._storage_notice("Прочитать избранное", exc)
                is_fav = False

            # Don't show "Unknown artist" if we have actual artist data
            display_artist = clean_artist if clean_artist and clean_artist != "Unknown artist" else (artist if artist else "")

            track_widget = TrackItemWidget(
                title=clean_title,
                artist=display_artist,
                album="",
                duration=duration,
                thumbnail=thumbnail if thumbnail else "",  # Ensure thumbnail is loaded if available
                is_favorite=is_fav,
            )
            track_widget.play_clicked.connect(lambda e=entry: self._on_history_play_clicked(e))
            track_widget.fav_clicked.connect(lambda e=entry: self._toggle_favorite_from_history(e))
            track_widget.add_to_playlist_requested.connect(lambda e=entry: self._on_add_history_to_playlist(e))

            item = QListWidgetItem()
            item.setSizeHint(track_widget.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self._history_widget.addItem(item)
            self._history_widget.setItemWidget(item, track_widget)

        if history:
            self._append_log(f"Загружено {len(history)} записей истории")
        
        # Apply highlighting after loading
        self._update_history_highlighting()

    def _on_history_play_clicked(self, entry: dict) -> None:
        from utils.track_identity import playable_source
        url = playable_source(entry)
        self._from_queue = False
        self._request_playback(url)

    def _on_add_history_to_playlist(self, entry: dict) -> None:
        """Handle add to playlist request from history items."""
        playlists = self._user_playlist_manager.get_all_playlists()
        
        if not playlists:
            # No playlists exist, offer to create one
            reply = QInputDialog.getText(
                self,
                "Create Playlist",
                "No playlists exist. Create a new playlist:",
            )
            if reply[0] and reply[1]:
                name = reply[0].strip()
                if name:
                    playlist_id = self._user_playlist_manager.create_playlist(name)
                    if playlist_id:
                        self._add_history_to_playlist(playlist_id, entry)
            return

        # Create menu with existing playlists
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #2a2a2a;
                color: #e8e8e8;
                border: 1px solid #3a3a3a;
            }
            QMenu::item {
                padding: 8px 20px;
            }
            QMenu::item:selected {
                background-color: #3ddc84;
                color: #141414;
            }
        """)

        # Add option to create new playlist
        create_action = menu.addAction("+ Create New Playlist")
        create_action.triggered.connect(lambda: self._create_playlist_and_add_history(entry))

        menu.addSeparator()

        # Add existing playlists
        for playlist in playlists:
            action = menu.addAction(playlist.name)
            action.triggered.connect(lambda checked, p=playlist: self._add_history_to_playlist(p.id, entry))

        try:
            menu.exec(QCursor.pos())
        finally:
            menu.deleteLater()

    def _create_playlist_and_add_history(self, entry: dict) -> None:
        """Create a new playlist and add the history entry to it."""
        name, ok = QInputDialog.getText(
            self,
            "Create Playlist",
            "Enter playlist name:"
        )
        if ok and name.strip():
            playlist_id = self._user_playlist_manager.create_playlist(name.strip())
            if playlist_id:
                self._add_history_to_playlist(playlist_id, entry)

    def _add_history_to_playlist(self, playlist_id: int, entry: dict) -> None:
        """Add a history entry to a specific playlist."""
        duration_ms = round(float(entry.get("duration") or 0) * 1000)
        track_data = {
            "video_id": entry.get("video_id", ""),
            "title": entry.get("title", ""),
            "artist": entry.get("artist", ""),
            "thumbnail": entry.get("thumbnail", ""),
            "duration": duration_ms,
            "stream_url": entry.get("stream_url", ""),
            "track_id": entry.get("track_id", ""),
            "query": entry.get("query", ""),
        }
        
        success = self._user_playlist_manager.add_track_to_playlist(playlist_id, track_data)
        if success:
            self._append_log(f"Added '{entry.get('title', 'Unknown')}' to playlist")
            # Refresh playlist widget if it's visible
            if hasattr(self, '_playlist_list_widget'):
                self._playlist_list_widget.refresh()
        else:
            self._append_log("Не удалось добавить трек: он уже есть или запись недоступна")

    def _toggle_favorite_from_history(self, entry: dict) -> None:
        is_fav = self._safe_toggle_favorite(entry)
        if is_fav is None:
            return
        self._append_log(f"{'Added to' if is_fav else 'Removed from'} favorites: {entry['title']}")
        self._load_history_from_db()
        self._update_fav_button()
        self._refresh_favorites_ui()

    def _sync_time_label(self) -> None:
        slider = self._player_bar.progress_slider
        if slider.isSliderDown():
            return
        # The signal path has already filtered stale pre-seek positions.
        pos = slider.value()
        dur = self._engine.duration()
        self._player_bar.set_progress(pos, dur)

    def _update_lyrics_sync(self) -> None:
        """Update lyrics synchronization based on current position."""
        if not hasattr(self, "_lyrics_widget"):
            return
            
        pos = getattr(self, "_lyrics_position_ms", 0)
        self._lyrics_widget.update_current_line(pos)

    def _on_volume_changed(self, value: int) -> None:
        self._engine.set_volume(max(0, min(100, value)) / 100.0)
        self._player_bar.set_muted(self._engine.is_muted())
        self._settings.setValue("volume", max(0, min(100, value)))
        if getattr(self, "_mpris", None) is not None:
            self._mpris.refresh()

    def _toggle_mute(self) -> None:
        self._is_muted = not self._engine.is_muted()
        self._engine.set_muted(self._is_muted)
        self._player_bar.set_muted(self._is_muted)
        self._settings.setValue("muted", self._is_muted)
        if getattr(self, "_mpris", None) is not None:
            self._mpris.refresh()

    def _on_discord_rpc_toggled(self, enabled: bool) -> None:
        if not self._discord_rpc.set_enabled(enabled):
            self.statusBar().showMessage("Изменение Discord действует только в этом сеансе: настройку не удалось сохранить.", 8000)
        self._append_log(f"Discord Rich Presence {'enabled' if enabled else 'disabled'}")

    def _on_close_to_tray_toggled(self, enabled: bool) -> None:
        from PyQt6.QtCore import QSettings as QtSettings
        previous = self._close_to_tray
        existed = self._settings.contains("close_to_tray")
        self._close_to_tray = bool(enabled)
        self._settings.setValue("close_to_tray", self._close_to_tray)
        self._settings.sync()
        if self._settings.status() != QtSettings.Status.NoError:
            self._close_to_tray = previous
            if existed:
                self._settings.setValue("close_to_tray", previous)
            else:
                self._settings.remove("close_to_tray")
            with QSignalBlocker(self._close_to_tray_cb):
                self._close_to_tray_cb.setChecked(previous)
            self.statusBar().showMessage("Не удалось сохранить поведение при закрытии окна.", 8000)
            return
        self._append_log(f"Close-to-tray {'enabled' if enabled else 'disabled'}")

    def _on_track_notifications_toggled(self, enabled: bool) -> None:
        from PyQt6.QtCore import QSettings as QtSettings
        previous = self._track_notifications
        existed = self._settings.contains("track_notifications")
        self._settings.setValue("track_notifications", bool(enabled))
        self._settings.sync()
        if self._settings.status() != QtSettings.Status.NoError:
            if existed:
                self._settings.setValue("track_notifications", previous)
            else:
                self._settings.remove("track_notifications")
            with QSignalBlocker(self._track_notify_cb):
                self._track_notify_cb.setChecked(previous)
            self.statusBar().showMessage("Не удалось сохранить настройку уведомлений.", 8000)
            return
        self._track_notifications = bool(enabled)

    def _load_crossfade_settings(self) -> None:
        """Load crossfade settings from config."""
        try:
            config_path = user_config_path()
            if config_path.exists():
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    crossfade_config = config.get("crossfade", {})
                    enabled = crossfade_config.get("enabled", False)
                    self._crossfade_enabled = enabled if isinstance(enabled, bool) else False
                    duration = float(crossfade_config.get("duration", 3.0))
                    self._crossfade_duration = max(1.0, min(5.0, duration)) if math.isfinite(duration) else 3.0
        except Exception as exc:
            logger.warning("Cannot load transition settings: %s", exc)
            self._crossfade_enabled = False
            self._crossfade_duration = 3.0

    def _save_crossfade_settings(self) -> bool:
        try:
            update_config_file(user_config_path(), {"crossfade": {
                "enabled": self._crossfade_enabled, "duration": self._crossfade_duration}})
            return True
        except Exception as exc:
            logger.warning("Cannot save transition settings: %s", exc)
            return False

    def _on_crossfade_toggled(self, enabled: bool) -> None:
        self._stop_crossfade_timer()
        self._crossfade_enabled = enabled
        if not self._save_crossfade_settings():
            self.statusBar().showMessage("Плавный переход действует в этом сеансе, но настройку не удалось сохранить.", 8000)
        self._append_log(f"Crossfade {'enabled' if enabled else 'disabled'}")

    def _on_crossfade_duration_changed(self, value: int) -> None:
        self._crossfade_duration = float(value)
        self._crossfade_duration_value.setText(f"{value}s")
        if not self._save_crossfade_settings():
            self.statusBar().showMessage("Длительность перехода действует в этом сеансе, но настройку не удалось сохранить.", 8000)

    def _stop_crossfade_timer(self) -> None:
        timer = self._crossfade_timer
        self._crossfade_timer = None
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        self._fading_out = False
        self._engine.cancel_fade()

    def _start_crossfade_fade_out(self) -> None:
        if self._crossfade_enabled:
            self._start_fade(fade_in=False)

    def _start_crossfade_fade_in(self) -> None:
        if self._crossfade_enabled:
            self._start_fade(fade_in=True)

    def _start_fade(self, *, fade_in: bool) -> None:
        # Do not restore full gain between priming a new source and fade-in.
        if self._crossfade_timer is not None:
            self._crossfade_timer.stop()
            self._crossfade_timer.deleteLater()
        timer = QTimer(self)
        self._crossfade_timer = timer
        timer.setInterval(50)
        generation = self._engine.fade_generation()
        self._fading_out = not fade_in
        self._engine.set_fade_multiplier(0.0 if fade_in else 1.0, generation=generation)
        started = time.monotonic()
        duration = max(0.05, float(self._crossfade_duration))

        def step():
            if timer is not self._crossfade_timer:
                return  # a retired timer may already have been deleted by Qt
            if generation != self._engine.fade_generation():
                timer.stop()
                timer.deleteLater()
                self._crossfade_timer = None
                self._fading_out = False
                return
            fraction = min(1.0, (time.monotonic() - started) / duration)
            self._engine.set_fade_multiplier(fraction if fade_in else 1.0 - fraction, generation=generation)
            if fraction == 1.0:
                timer.stop()
                timer.deleteLater()
                self._crossfade_timer = None
                self._fading_out = False
                # Fade-out holds at zero until resolve finishes/fails. Fade-in
                # ends exactly at the latest user volume, including zero.
        timer.timeout.connect(step)
        timer.start()

    def _on_lyrics_loaded(self, result: dict) -> None:
        """Handle loaded lyrics from new LyricsManager."""
        if getattr(self, "_shutdown_started", False):
            return
        lyrics_type = result.get("type", "unknown")
        
        # Store lyrics data for sync
        self._current_lyrics_data = result
        
        # Update the new Spotify-style widget
        if hasattr(self, "_lyrics_widget"):
            displayed = dict(result, message="Не удалось загрузить текст. Повторите попытку.") if lyrics_type == "error" else result
            self._lyrics_widget.set_lyrics(displayed)
            self._update_lyrics_sync()
        
        if lyrics_type == "synced":
            lines_count = len(result.get("lines", []))
            self._append_log(f"Lyrics loaded (synced, {lines_count} lines)")
        elif lyrics_type == "plain":
            self._append_log("Lyrics loaded (plain text)")
        else:
            error_msg = result.get("message", "Unknown error")
            self._append_log(f"Lyrics: {error_msg}")

    def _on_lyrics_line_clicked(self, time_ms: int) -> None:
        """Handle click on a lyrics line to seek to that position."""
        self._on_seek_changed(time_ms)
        self._append_log(f"Seeked to lyrics line: {time_ms}ms")

    def _on_lyrics_failed(self, error: str) -> None:
        """Handle lyrics loading failure."""
        if getattr(self, "_shutdown_started", False):
            return
        self._current_lyrics_data = {"type": "error", "message": error}
        if hasattr(self, "_lyrics_widget"):
            self._lyrics_widget.set_lyrics(dict(self._current_lyrics_data,
                message="Не удалось загрузить текст. Повторите попытку."))
        self._append_log(f"Lyrics: {error}")

    def _fetch_lyrics_for_current_track(self) -> None:
        """Fetch lyrics for the current track."""
        current = self._playlist.get_current()
        if not current:
            self._lyrics_manager.clear()
            self._current_lyrics_data = {}
            # Clear lyrics widget if no current track
            if hasattr(self, "_lyrics_widget"):
                self._lyrics_widget.show_no_lyrics()
            return

        # Clear UI immediately and show loading state
        if hasattr(self, "_lyrics_widget"):
            self._lyrics_widget.show_loading()
        
        # Clear current lyrics data to prevent stale sync
        self._current_lyrics_data = {}

        # Keep Live/Remix/feat. in provider matching; display cleanup is unrelated.
        local_path = self._local_source(current.stream_url)
        self._lyrics_manager.fetch_lyrics(current.title, current.artist,
            track_id=self._playlist._track_key(current), duration_seconds=current.duration_s,
            file_path=local_path or None)

    def _update_discord_presence(self) -> None:
        """Push the current playback state to the Discord Rich Presence integration.

        Passes the cover URL (thumbnails/cover thumbnail) when available so Discord shows track artwork.
        """
        try:
            if not self._discord_rpc.is_enabled():
                return

            current = self._playlist.get_current()
            if not current:
                self._discord_rpc.clear()
                return

            pos = self._engine.position()
            dur = self._engine.duration()
            is_playing = self._engine.is_playing()

            clean_title, clean_artist, _ = clean_track_metadata(current.title, current.artist)

            cover_url = current.cover_url or getattr(current, "thumbnail", "")
            # Prefer the HD upgraded URL when we're already tracking it for UI.
            if not cover_url and self._current_now_cover_url:
                cover_url = self._current_now_cover_url

            self._discord_rpc.update_presence(
                title=clean_title,
                artist=clean_artist or "Unknown artist",
                duration=dur,
                position=pos,
                is_playing=is_playing,
                cover_url=cover_url,
            )
        except Exception:
            pass

    def _notify_track_change(self, title: str, artist: str = "") -> None:
        """Show a tray-balloon / system notification when the track changes and
        the window is hidden or minimized.

        Users expect this behaviour on every desktop player: you alt-tabbed out, next track
        starts — and the OS gently tells you what is now playing.
        """
        try:
            if not hasattr(self, "_tray_icon"):
                return
            if not self._tray_icon.isVisible():
                return
            if not getattr(self, "_track_notify_cb", None):
                return
            if not self._track_notify_cb.isChecked():
                return

            # Do not notify if the window is currently visible and focused.
            window_hidden = not self.isVisible() or self.isMinimized()
            if not window_hidden and self.isActiveWindow():
                return

            # Avoid duplicate notifications for the same logical track
            # (queues repeat / same idempotent plays should not spam balloons).
            key = f"{title}|{artist}"
            if key == self._last_notified_track_key:
                return
            self._last_notified_track_key = key

            header = "LitePlayer"
            body = title if not artist else f"{title}\nby {artist}"
            icon = QSystemTrayIcon.MessageIcon.Information
            timeout_ms = 4000
            self._tray_icon.showMessage(header, body, icon, timeout_ms)
        except Exception as exc:
            logger.debug("[MainWindow] tray notification failed (non-fatal): %s", exc)

    def _append_log(self, message: str) -> None:
        self._log.appendPlainText(message)

    def _storage_notice(self, action: str, exc: Exception) -> None:
        logger.warning("Storage operation failed (%s): %s", action, type(exc).__name__)
        message = f"{action} не удалось: хранилище временно недоступно. Повторите действие позже."
        if hasattr(self, "_log"):
            self._append_log(message)
        if hasattr(self, "statusBar"):
            self.statusBar().showMessage(message, 8000)

    def _on_playlist_storage_failed(self, message: str) -> None:
        if hasattr(self, "_log"):
            self._append_log(message)
        self.statusBar().showMessage(message, 8000)

    def _safe_toggle_favorite(self, info: dict) -> bool | None:
        try:
            return self._db.toggle_favorite(info)
        except (sqlite3.Error, OSError) as exc:
            self._storage_notice("Изменить избранное", exc)
            return None

    def showEvent(self, event) -> None:
        """Install global media keys the first time the window is shown.

        ``GlobalHotkeys.install()`` needs a valid native window handle, which
        is only guaranteed to exist after the window has been shown once.
        """
        super().showEvent(event)
        if self._global_hotkeys is not None:
            try:
                self._global_hotkeys.install(int(self.winId()))
            except Exception as exc:
                logger.debug("[MainWindow] GlobalHotkeys install failed (non-fatal): %s", exc)

    def start_desktop_media(self) -> None:
        """Export the running window to Linux desktop controls when available."""
        if not sys.platform.startswith("linux") or self._mpris is not None:
            return
        try:
            from integrations.mpris import MprisService
            service = MprisService(self)
            if service.start():
                self._mpris = service
            else:
                logger.info("MPRIS session bus unavailable or service name in use")
                service.deleteLater()
        except Exception as exc:
            logger.info("MPRIS unavailable; playback remains local: %s", exc)

    def closeEvent(self, event) -> None:
        """Handle window close event.

        If ``close_to_tray`` is enabled (Settings > System Tray), the window
        is hidden to the system tray instead of quitting. When the setting is
        off we perform a full clean shutdown so users aren't confused by
        hidden processes.
        """
        if self._close_to_tray and QSystemTrayIcon.isSystemTrayAvailable():
            # Hide to tray — user can right-click tray icon > Quit when needed.
            event.ignore()
            self.hide()
            if hasattr(self, "_show_hide_action"):
                self._show_hide_action.setText("Show LitePlayer")
            if (
                hasattr(self, "_tray_icon")
                and self._tray_icon.isVisible()
                and getattr(self, "_track_notify_cb", None)
                and self._track_notify_cb.isChecked()
            ):
                self._tray_icon.showMessage(
                    "LitePlayer",
                    "Running in background. Right-click tray icon to quit.",
                    QSystemTrayIcon.MessageIcon.Information,
                    2500,
                )
            return

        # Full quit path: run cleanup, accept the close, tell QApplication to exit.
        QApplication.instance().setQuitOnLastWindowClosed(False)
        event.accept()
        self._cleanup_and_quit()

    def _toggle_window_visibility(self) -> None:
        """Toggle window visibility from tray menu. Updates menu label so text always
        describes the *next* action the user can take.
        """
        if self.isVisible():
            self.hide()
            if hasattr(self, "_show_hide_action"):
                self._show_hide_action.setText("Show LitePlayer")
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()
            if hasattr(self, "_show_hide_action"):
                self._show_hide_action.setText("Hide to Tray")

    @product_transition(terminal=True)
    def _cleanup_and_quit(self) -> None:
        """Stop publication/audio now; keep Qt alive until native workers finish."""
        if self._shutdown_started:
            return
        self._shutdown_started = True
        gapless = getattr(self, '_gapless', None)
        if gapless is not None:
            gapless.close()
        shift = getattr(self, '_source_shift', None)
        if shift is not None:
            shift.close()
        self._cancel_remote_recovery()
        controller = getattr(self, "_orchestration", None)
        if controller is not None:
            controller.shutdown()
        self._appearance_settings.background.shutdown()
        if hasattr(self, "_library_service"):
            self._library_service.shutdown()
        getattr(self, "_pending_detail_requests", {}).clear()
        logger.info("Shutdown started")
        application = QApplication.instance()
        if application is not None:
            application.setQuitOnLastWindowClosed(False)
            if getattr(self, "_keyboard_filter_installed", False):
                application.removeEventFilter(self)
                self._keyboard_filter_installed = False
        if self._mpris is not None:
            self._mpris.stop()
            self._mpris = None
        self.setEnabled(False)
        self.hide()
        if getattr(self, "_tray_icon", None) is not None:
            self._tray_icon.hide()
        for timer in self.findChildren(QTimer):
            timer.stop()
        self._settings.setValue("volume", self._player_bar.volume_slider.value())
        self._settings.setValue("muted", self._engine.is_muted())
        self._settings.setValue("shuffle", self._shuffle)
        self._settings.setValue("repeat_mode", self._repeat_mode)
        self._save_queue_state()
        self._settings.sync()
        if self._settings.status() != QSettings.Status.NoError:
            logger.error("Не удалось сохранить настройки и очередь при завершении работы")
        self._stop_crossfade_timer()
        self._engine.stop()
        # Collect ownership before any cleanup discards a current-worker field.
        self._shutdown_threads = list(self._worker_threads) + self.findChildren(QThread)
        for host in [self] + self.findChildren(QObject):
            self._shutdown_threads.extend(getattr(host, "_download_threads", []))
            if hasattr(host, "_download_threads"):
                _stop_download_threads(host, 0)
        self._shutdown_threads = list(dict.fromkeys(self._shutdown_threads))
        self._shutdown_pools = self.findChildren(QThreadPool)
        for worker in self._shutdown_threads:
            try:
                if worker.isRunning():
                    stop = getattr(worker, "stop", None)
                    if callable(stop):
                        stop()
                    worker.requestInterruption()
                    worker.quit()
            except RuntimeError as exc:
                logger.debug("Shutdown worker already released: %s", exc)
        if self._global_hotkeys is not None:
            try:
                self._global_hotkeys.uninstall()
            except Exception as exc:
                logger.warning("Cannot uninstall hotkeys: %s", exc)
        from utils.cover_loader import CoverLoader
        if CoverLoader._instance is not None:
            CoverLoader._instance.cancel_pending()
        self._lyrics_manager.clear()
        self._lyrics_widget.clear()
        self._discord_rpc.cleanup()
        self._save_equalizer_settings()
        self._recommendations.shutdown(0)
        self._streamer.shutdown(0)
        self._engine.cleanup()
        self._maybe_finish_quit()

    def _maybe_finish_quit(self) -> None:
        """Polling stays on the GUI loop; no forced deletion of live workers."""
        pending = not self._appearance_settings.background.is_idle()
        for thread in self._shutdown_threads:
            try:
                if not thread.wait(0):
                    pending = True
            except RuntimeError as exc:
                logger.debug("Completed shutdown worker released: %s", exc)
        for pool in self._shutdown_pools:
            if not pool.waitForDone(0):
                pending = True
        if not self._streamer.is_idle():
            pending = True
        if pending:
            QTimer.singleShot(100, self._maybe_finish_quit)
            return
        # Native run() functions have returned; drain completion accounting
        # before allowing Python/Qt destruction at application exit.
        self._streamer.shutdown(0)
        self._shutdown_threads.clear()
        self._shutdown_pools.clear()
        logger.info("Shutdown complete")
        QCoreApplication.quit()

    def _focus_main_search(self) -> None:
        self._navigate_to_page(self._dashboard_page)
        self._dashboard_search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._dashboard_search.selectAll()

    def eventFilter(self, watched, event) -> bool:
        if (event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Space
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and isinstance(watched, QWidget) and watched.window() is self):
            focus = QApplication.focusWidget()
            owner = focus if focus is not None and focus.window() is self else watched
            if not isinstance(owner, (QLineEdit, QTextEdit, QPlainTextEdit,
                                      QComboBox, QAbstractSpinBox, QAbstractButton,
                                      QAbstractSlider, QTabBar, QMenu)):
                event.accept()
                self._command_toggle()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.AltModifier:
            if event.key() == Qt.Key.Key_Left:
                event.accept()
                self._navigate_back()
                return
            if event.key() == Qt.Key.Key_Right:
                event.accept()
                self._navigate_forward()
                return
        if isinstance(self.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit,
                                           QComboBox, QAbstractSpinBox, QAbstractButton,
                                           QAbstractSlider, QTabBar, QMenu)):
            super().keyPressEvent(event)
            return

        if event.key() == Qt.Key.Key_Space:
            event.accept()
            self._command_toggle()

        elif event.key() == Qt.Key.Key_Left:
            event.accept()
            if self._engine.has_source():
                pos = self._player_bar.progress_slider.value()
                new_pos = max(0, pos - 5000)
                self._on_seek_changed(new_pos)

        elif event.key() == Qt.Key.Key_Right:
            event.accept()
            if self._engine.has_source():
                pos = self._player_bar.progress_slider.value()
                new_pos = min(self._player_bar.progress_slider.maximum(), pos + 5000)
                self._on_seek_changed(new_pos)

        elif event.key() == Qt.Key.Key_Up:
            event.accept()
            self._player_bar.set_volume(min(100, self._player_bar.volume_slider.value() + 5))

        elif event.key() == Qt.Key.Key_Down:
            event.accept()
            self._player_bar.set_volume(max(0, self._player_bar.volume_slider.value() - 5))

        else:
            super().keyPressEvent(event)

    @product_transition()
    def _play_search_track_next(self, data: dict) -> None:
        self._playlist.insert_next(self._metadata_from_data(data))

    @product_transition()
    def _play_album_next(self, tracks: list) -> None:
        self._playlist.insert_next_batch([self._metadata_from_data(data) for data in tracks])

    @product_transition()
    def _add_search_track_to_queue(self, data: dict) -> None:
        """Shared metadata adapter and Phase 3 queue insertion for every page."""
        self._playlist.add_track(self._metadata_from_data(data))

    def _refresh_recommendations(self) -> None:
        if getattr(self, "_shutdown_started", False):
            return
        self._recommendations.request_for_you(limit=20)
        seed = self._recommendation_seed
        if seed:
            self._recommendations.request_similar_to(seed.get("artist", ""), limit=20)
            self._recommendations.request_mix(seed, limit=20)
        else:
            for tag in ("similar", "mix"):
                self._recommendations_page.set_results(tag, [])

    def _on_recommendation_state(self, tag: str, state: str) -> None:
        if not getattr(self, "_shutdown_started", False) and hasattr(self, "_recommendations_page"):
            self._recommendations_page.set_state(tag, state)

    def _on_recommendations_ready(self, tag: str, recommendations: list) -> None:
        if not getattr(self, "_shutdown_started", False) and hasattr(self, "_recommendations_page"):
            self._recommendations_page.set_results(tag, recommendations)

    def _record_play_for_recommendations(self, track_data: dict) -> None:
        """Record a play for the recommendations engine."""
        try:
            self._play_stats.record_play(track_data)
        except Exception as exc:
            logger.warning(f"[MainWindow] Failed to record play for recommendations: {exc}")
