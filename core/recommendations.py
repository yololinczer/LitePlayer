"""Recommendation engine for LitePlayer.

Why this module owns its own statistics table
---------------------------------------------
Recommendations need to know how *often* something was played.
:meth:`core.database.DatabaseManager.add_to_history` deliberately deletes
every earlier row for a track before inserting the new one, so that the
history list can be rendered with a plain ``ORDER BY played_at DESC``:

    DELETE FROM history WHERE track_id = ?
    INSERT INTO history (...) VALUES (...)

That is correct for a "recently played" list, but it means the ``history``
table holds at most **one row per track** and play counts are destroyed as
they are produced. Nothing in the existing schema can answer "which
artists does this user listen to most".

Rather than rewrite ``add_to_history`` — which the history UI depends on
and which would need a data migration — this module keeps an additive
``play_stats`` table alongside it. Existing behaviour is untouched, and
:meth:`PlayStatsStore.backfill_from_history` seeds the table from existing
playback history; unplayed favourites contribute only their affinity bonus so recommendations are not empty on
first run.

Layering
--------
Everything above :class:`RecommendationService` is pure Python plus
sqlite3 — no Qt, no network at import time — so the scoring logic is
unit-testable. Network access lives behind the
:class:`SimilarArtistProvider` protocol and is always executed off the GUI
thread by :class:`RecommendationService`.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional, Protocol, Sequence, runtime_checkable

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------

#: Days after which a play contributes half as much to artist affinity.
#: Roughly a month: recent taste dominates without erasing older habits.
DEFAULT_HALF_LIFE_DAYS: float = 30.0

#: Affinity added by marking a track as a favourite, expressed in
#: "equivalent fresh plays". A favourite is a deliberate signal and is
#: worth more than a single incidental play.
FAVOURITE_WEIGHT: float = 4.0

#: Tracks played within this window are suppressed in "For You" so the
#: shelf does not just mirror the recently-played list.
DEFAULT_COOLDOWN_HOURS: float = 6.0

#: Cache lifetime for similar-artist lookups, in seconds (7 days).
SIMILAR_CACHE_TTL: float = 7 * 24 * 3600

_SECONDS_PER_DAY: float = 86400.0


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TrackStat:
    """Aggregated play statistics for one track."""

    video_id: str
    title: str
    artist: str
    thumbnail: str = ""
    play_count: int = 0
    last_played_at: float = 0.0
    is_favourite: bool = False

    @property
    def age_days(self) -> float:
        if not self.last_played_at:
            return math.inf
        return max(0.0, (time.time() - self.last_played_at) / _SECONDS_PER_DAY)


@dataclass(frozen=True, slots=True)
class ArtistScore:
    """An artist and the affinity the listener has shown for them."""

    artist: str
    score: float
    play_count: int
    track_count: int


@dataclass(slots=True)
class Recommendation:
    """One recommended track plus the reason it was chosen.

    ``reason`` is surfaced in the UI ("Because you listen to X"), which
    makes an opaque ranking explainable and much easier to debug.
    """

    video_id: str
    title: str
    artist: str
    thumbnail: str = ""
    score: float = 0.0
    reason: str = ""
    source: str = "library"

    def to_dict(self) -> dict[str, Any]:
        """Shape expected by the existing track-dict call sites."""
        from utils.track_identity import playable_source
        key = _stored_key(self.video_id)
        video_id = key[len("youtube:"):] if key.startswith("youtube:") else ""
        source = playable_source({"track_id": key})
        return {
            "video_id": video_id, "track_id": key,
            "stream_url": source if key.startswith(("local:", "url:")) else "",
            "title": self.title, "artist": self.artist, "thumbnail": self.thumbnail,
            "query": ("" if key.startswith('unresolved:') else
                      key[len("query:"):] if key.startswith("query:") else f"{self.artist} {self.title}".strip()),
            "requires_resolution": key.startswith('unresolved:'),
            "reason": self.reason, "score": round(self.score, 4), "source": self.source,
        }



def _normalise_artist(name: str) -> str:
    """Canonical key for artist comparison.

    YouTube Music returns the same artist as ``"Radiohead"``,
    ``"radiohead"`` and ``"Radiohead - Topic"``; without folding these
    together the affinity score fragments across near-duplicates.
    """
    if not name:
        return ""
    cleaned = str(name).strip()
    for suffix in (" - topic", " - Topic", " – Topic", "- Topic"):
        if cleaned.lower().endswith(suffix.lower()):
            cleaned = cleaned[: -len(suffix)]
            break
    # Only the first credited artist drives affinity; features are noise.
    separators = (",", " feat.", " ft.", " & ", " x ", " и ")
    indices = [cleaned.casefold().find(separator) for separator in separators]
    indices = [index for index in indices if index > 0]
    if indices:
        cleaned = cleaned[:min(indices)]
    return " ".join(cleaned.split()).casefold()


def _track_key(data):
    from utils.track_identity import track_id
    from core.durable_sources import durable_track_data
    if any(data.get(key) for key in ("track_id", "video_id", "stream_url", "file_path", "query", "url")):
        # Statistics are derived metadata, never authority to replay a direct
        # transport. Explicit stable authority lives in queues/collections.
        source = dict(data)
        source.pop('persistent_source', None)
        return durable_track_data(source)['track_id']
    title, artist = str(data.get("title") or "").strip(), str(data.get("artist") or "").strip()
    if not title and not artist:
        raise ValueError("Missing track identity")
    return track_id({"query": f"{artist} {title}"})


def _stored_key(value):
    value = str(value or "").strip()
    if value.startswith('legacy:'):
        return value
    if value.startswith("local:") and not Path(value[6:]).is_absolute():
        return "legacy:" + value[6:]  # old artist|title surrogate is not a file path
    return _track_key({"video_id": value})


def _count(value):
    try:
        return min(2**63 - 1, max(0, int(value or 0)))
    except (ValueError, TypeError, OverflowError):
        return 0


def _timestamp(value):
    try:
        result = float(value or 0)
        return max(0.0, result) if math.isfinite(result) else 0.0
    except (ValueError, TypeError, OverflowError):
        return 0.0


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
class PlayStatsStore:
    """Additive play-count store living beside the existing tables.

    Uses the same database file as :class:`~core.database.DatabaseManager`
    by default so there is one file to back up, but creates only its own
    tables and never modifies ``history`` or ``favorites``.
    """

    def __init__(self, db_path: str | Path | None = None, *, lock_timeout: float = 10.0) -> None:
        if db_path is None:
            from utils.paths import database_path
            db_path = database_path()
        self.db_path = Path(db_path)
        self.lock_timeout = lock_timeout
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.error("Cannot create database directory %s: %s", self.db_path.parent, exc)
        self._init_schema()

    # -- schema -------------------------------------------------------
    def _connect(self, *, write: bool = True):
        from utils.sqlite_store import connection
        return connection(self.db_path, transaction=write, timeout=self.lock_timeout)

    def _init_schema(self) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS play_stats (
                        video_id        TEXT PRIMARY KEY,
                        title           TEXT NOT NULL DEFAULT '',
                        artist          TEXT NOT NULL DEFAULT '',
                        artist_key      TEXT NOT NULL DEFAULT '',
                        thumbnail       TEXT NOT NULL DEFAULT '',
                        play_count      INTEGER NOT NULL DEFAULT 0,
                        last_played_at  REAL NOT NULL DEFAULT 0
                    )
                    """
                )
                # Artist affinity queries always group by artist_key.
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_play_stats_artist ON play_stats(artist_key)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS similar_artists_cache (
                        artist_key  TEXT PRIMARY KEY,
                        payload     TEXT NOT NULL,
                        fetched_at  REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS recommendation_meta (
                        key   TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                # Normalize provider keys and redact old transport keys. The
                # marker versions this additive, idempotent logical migration.
                for row in conn.execute("SELECT * FROM play_stats").fetchall():
                    try:
                        key = _stored_key(row["video_id"])
                    except (ValueError, OSError, RuntimeError):
                        continue
                    if key == row["video_id"]:
                        continue
                    existing = conn.execute("SELECT * FROM play_stats WHERE video_id=?", (key,)).fetchone()
                    if existing is None:
                        conn.execute("UPDATE play_stats SET video_id=? WHERE video_id=?", (key, row["video_id"]))
                    else:
                        conn.execute("UPDATE play_stats SET play_count=?, last_played_at=? WHERE video_id=?",
                                     (_count(_count(existing["play_count"]) + _count(row["play_count"])),
                                      max(_timestamp(existing["last_played_at"]), _timestamp(row["last_played_at"])), key))
                        conn.execute("DELETE FROM play_stats WHERE video_id=?", (row["video_id"],))
                conn.execute("INSERT OR REPLACE INTO recommendation_meta (key,value) VALUES ('source_identity_schema','2')")
        except sqlite3.Error as exc:
            logger.error("Could not initialise recommendation schema: %s", exc)

    # -- writes -------------------------------------------------------
    def record_play(self, track: dict[str, Any]) -> None:
        """Increment the play count for a track.

        Call this next to ``DatabaseManager.add_to_history``. Stable source-namespace ``track_id`` takes priority over video ID, local path and query.
        Metadata-only callers use an artist+title query identity.
        """
        try:
            video_id = _track_key(track)
        except (ValueError, OSError, RuntimeError):
            return
        title = str(track.get("title") or "").strip()
        artist = str(track.get("artist") or "").strip()

        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO play_stats
                        (video_id, title, artist, artist_key, thumbnail, play_count, last_played_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(video_id) DO UPDATE SET
                        play_count     = MAX(0, CAST(play_count AS INTEGER)) + 1,
                        last_played_at = excluded.last_played_at,
                        -- keep the richest metadata seen so far
                        title          = CASE WHEN excluded.title  != '' THEN excluded.title  ELSE title  END,
                        artist         = CASE WHEN excluded.artist != '' THEN excluded.artist ELSE artist END,
                        artist_key     = CASE WHEN excluded.artist != '' THEN excluded.artist_key ELSE artist_key END,
                        thumbnail      = CASE WHEN excluded.thumbnail != '' THEN excluded.thumbnail ELSE thumbnail END
                    """,
                    (
                        video_id,
                        title,
                        artist,
                        _normalise_artist(artist),
                        str(track.get("thumbnail") or ""),
                        time.time(),
                    ),
                )
        except sqlite3.Error as exc:
            logger.warning("Could not record play for %s: %s", title or video_id, exc)

    def backfill_from_history(self, force: bool = False) -> int:
        """Seed ``play_stats`` from existing playback ``history`` only.

        Runs once (guarded by a marker row) unless ``force`` is set.
        Because ``history`` was deduplicated on write, each row can only
        prove *one* play — so every seeded track starts at a count of 1.
        Real counts accumulate from the first :meth:`record_play` onward.

        Returns the number of rows seeded.
        """
        try:
            with self._connect() as conn:
                if not force:
                    row = conn.execute(
                        "SELECT value FROM recommendation_meta WHERE key = 'backfilled'"
                    ).fetchone()
                    if row is not None:
                        return 0

                seeded = 0
                for table, has_time in (("history", True),):
                    if not self._table_exists(conn, table):
                        continue
                    time_col = "played_at" if table == "history" else "added_at"
                    try:
                        rows = conn.execute(
                            f"SELECT *, {time_col} AS ts FROM {table}"
                        ).fetchall()
                    except sqlite3.Error as exc:
                        logger.debug("Skipping backfill from %s: %s", table, exc)
                        continue

                    for row in rows:
                        try:
                            video_id = _track_key(dict(row))
                        except (ValueError, OSError, RuntimeError):
                            continue
                        title = str(row["title"] or "").strip()
                        artist = str(row["artist"] or "").strip()
                        cursor = conn.execute(
                            """
                            INSERT INTO play_stats
                                (video_id, title, artist, artist_key, thumbnail,
                                 play_count, last_played_at)
                            VALUES (?, ?, ?, ?, ?, 1, ?)
                            ON CONFLICT(video_id) DO NOTHING
                            """,
                            (
                                video_id,
                                title,
                                artist,
                                _normalise_artist(artist),
                                str(row["thumbnail"] or ""),
                                _parse_timestamp(row["ts"]) if has_time else time.time(),
                            ),
                        )
                        seeded += cursor.rowcount

                conn.execute(
                    "INSERT OR REPLACE INTO recommendation_meta (key, value) VALUES ('backfilled', ?)",
                    (str(time.time()),),
                )
                if seeded:
                    logger.info("Seeded %d track(s) into play_stats from existing data", seeded)
                return seeded
        except sqlite3.Error as exc:
            logger.warning("Backfill failed: %s", exc)
            return 0

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return row is not None

    # -- reads --------------------------------------------------------
    def all_stats(self) -> list[TrackStat]:
        """Every known track with its play statistics and favourite flag."""
        try:
            with self._connect(write=False) as conn:
                favourites: set[str] = set()
                favourite_rows = []
                if self._table_exists(conn, "favorites"):
                    try:
                        favourite_rows = conn.execute("SELECT * FROM favorites").fetchall()
                        for row in favourite_rows:
                            try:
                                favourites.add(_track_key(dict(row)))
                            except (ValueError, OSError, RuntimeError):
                                continue
                    except sqlite3.Error:
                        pass

                rows = conn.execute(
                    """
                    SELECT video_id, title, artist, thumbnail, play_count, last_played_at
                    FROM play_stats
                    """
                ).fetchall()
        except sqlite3.Error as exc:
            logger.warning("Could not read play stats: %s", exc)
            return []

        stats = []
        for row in rows:
            try:
                key = _stored_key(row["video_id"])
                stats.append(TrackStat(video_id=key, title=str(row["title"] or ""),
                    artist=str(row["artist"] or ""), thumbnail=str(row["thumbnail"] or ""),
                    play_count=_count(row["play_count"]), last_played_at=_timestamp(row["last_played_at"]),
                    is_favourite=key in favourites))
            except (ValueError, TypeError, OSError, RuntimeError):
                logger.debug("Skipping invalid stats row")
        present = {stat.video_id for stat in stats}
        for row in favourite_rows:
            try:
                key = _track_key(dict(row))
            except (ValueError, OSError, RuntimeError):
                continue
            if key not in present:
                stats.append(TrackStat(key, str(row["title"] or ""), str(row["artist"] or ""),
                                       str(row["thumbnail"] or ""), is_favourite=True))
                present.add(key)
        return sorted(stats, key=lambda stat: stat.video_id)

    # -- similar-artist cache ----------------------------------------
    def get_cached_similar(self, artist: str) -> Optional[list[str]]:
        """Cached similar-artist names, or ``None`` when absent or stale."""
        key = _normalise_artist(artist)
        if not key:
            return None
        try:
            with self._connect(write=False) as conn:
                row = conn.execute(
                    "SELECT payload, fetched_at FROM similar_artists_cache WHERE artist_key = ?",
                    (key,),
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        stamp = _timestamp(row["fetched_at"])
        if not stamp or stamp > time.time() or (time.time() - stamp) > SIMILAR_CACHE_TTL:
            return None
        try:
            payload = json.loads(row["payload"])
            return list(dict.fromkeys(x.strip() for x in payload if isinstance(x, str) and x.strip())) if isinstance(payload, list) else None
        except (ValueError, TypeError):
            return None

    def cache_similar(self, artist: str, similar: Sequence[str]) -> None:
        key = _normalise_artist(artist)
        if not key:
            return
        try:
            with self._connect() as conn:
                conn.execute("DELETE FROM similar_artists_cache WHERE fetched_at < ?", (time.time() - SIMILAR_CACHE_TTL,))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO similar_artists_cache (artist_key, payload, fetched_at)
                    VALUES (?, ?, ?)
                    """,
                    (key, json.dumps(list(similar)), time.time()),
                )
        except sqlite3.Error as exc:
            logger.debug("Could not cache similar artists for %s: %s", artist, exc)


def _better_display_name(current: str, candidate: str) -> str:
    """Pick the nicer of two spellings of the same artist.

    The store holds whatever the source supplied, so one artist can be
    recorded as ``"Radiohead"``, ``"radiohead"`` and ``"Radiohead - Topic"``.
    The "Because you listen to ..." line is user-visible, so prefer a
    properly capitalised variant over an all-lowercase one, and a
    ``- Topic``-free variant over one carrying the suffix.
    """
    candidate = (candidate or "").strip()
    current = (current or "").strip()
    if not candidate:
        return current
    if not current:
        return candidate

    def rank(name: str) -> tuple[int, int]:
        has_topic = "topic" in name.casefold()
        is_capitalised = name != name.casefold()
        return (0 if has_topic else 1, 1 if is_capitalised else 0)

    return candidate if rank(candidate) > rank(current) else current


def _parse_timestamp(value: Any) -> float:
    """Convert sqlite's ``CURRENT_TIMESTAMP`` text into a POSIX float."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return _timestamp(value)
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            from datetime import datetime, timezone

            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return 0.0


# ---------------------------------------------------------------------------
# Similar-artist providers
# ---------------------------------------------------------------------------
@runtime_checkable
class SimilarArtistProvider(Protocol):
    """Source of "artists similar to X".

    Implementations perform network I/O and must only ever be called from
    a worker thread.
    """

    name: str

    def similar_artists(self, artist: str, limit: int = 10) -> list[str]:
        """Return artist names similar to ``artist``; empty list on failure."""
        ...


class LastFmSimilarArtists:
    """Last.fm ``artist.getSimilar``. Requires a free API key.

    Chosen as the default because it is the only one of the three common
    options that exposes similarity without OAuth: Spotify needs a client
    credentials exchange, and Deezer's related-artists endpoint requires
    resolving an artist ID first.
    """

    name = "last.fm"
    _ENDPOINT = "https://ws.audioscrobbler.com/2.0/"

    def __init__(self, api_key: str, timeout: float = 8.0) -> None:
        self._api_key = api_key
        self._timeout = timeout

    def similar_artists(self, artist: str, limit: int = 10) -> list[str]:
        if not (self._api_key and artist):
            return []
        params = {
            "method": "artist.getsimilar",
            "artist": artist,
            "api_key": self._api_key,
            "format": "json",
            "limit": str(limit),
        }
        try:
            data = _http_get_json(self._ENDPOINT, params, self._timeout)
        except Exception as exc:
            logger.debug("Last.fm similar lookup failed for %r: %s", artist, exc)
            raise

        if not isinstance(data, dict) or data.get("error"):
            raise RuntimeError("Last.fm returned an error or invalid response")
        similar = data.get("similarartists", {}).get("artist", [])
        if isinstance(similar, dict):
            similar = [similar]
        names: list[str] = []
        for entry in similar:
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                if name:
                    names.append(name)
        return names[:limit]


class DeezerSimilarArtists:
    """Deezer's public API — no key required, but needs an ID lookup first."""

    name = "deezer"
    _SEARCH = "https://api.deezer.com/search/artist"
    _RELATED = "https://api.deezer.com/artist/{id}/related"

    def __init__(self, timeout: float = 8.0) -> None:
        self._timeout = timeout

    def similar_artists(self, artist: str, limit: int = 10) -> list[str]:
        if not artist:
            return []
        try:
            found = _http_get_json(self._SEARCH, {"q": artist, "limit": "1"}, self._timeout)
            if not isinstance(found, dict) or found.get("error"):
                raise RuntimeError("Deezer returned an error or invalid response")
            entries = found.get("data") or []
            if not entries:
                return []
            artist_id = entries[0].get("id")
            if artist_id is None:
                return []
            related = _http_get_json(
                self._RELATED.format(id=artist_id), {"limit": str(limit)}, self._timeout
            )
        except Exception as exc:
            logger.debug("Deezer similar lookup failed for %r: %s", artist, exc)
            raise

        names: list[str] = []
        if not isinstance(related, dict) or related.get("error"):
            raise RuntimeError("Deezer returned an error or invalid response")
        for entry in related.get("data") or []:
            name = str(entry.get("name") or "").strip()
            if name:
                names.append(name)
        return names[:limit]


def _http_get_json(url: str, params: dict[str, str], timeout: float) -> dict[str, Any]:
    """GET JSON using ``requests`` when available, else ``urllib``.

    Keeping a stdlib path means the recommendation feature degrades
    gracefully rather than failing at import if ``requests`` is missing.
    """
    try:
        import requests

        from utils.http_client import http_get
        with http_get(url, params=params, timeout=timeout) as response:
            response.raise_for_status()
            return response.json()
    except ImportError:
        pass

    import urllib.parse
    import urllib.request

    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{url}?{query}", headers={"User-Agent": "LitePlayer/0.2"}
    )
    from utils.http_client import urllib_open
    with urllib_open(request, timeout=timeout) as handle:
        # Explicit UTF-8: several music APIs omit charset and the stdlib
        # would otherwise leave non-ASCII artist names mangled.
        return json.loads(handle.read().decode("utf-8", errors="replace"))


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------
def _unique_recommendations(items, limit):
    seen, result = set(), []
    for item in items:
        if len(result) >= max(0, limit):
            break
        key = _stored_key(item.video_id) if item.video_id else None
        if key is not None and key in seen:
            continue
        if key is not None:
            seen.add(key)
        result.append(item)
    return result


class RecommendationEngine:
    """Scores and ranks recommendations. Pure logic — safe on any thread."""

    def __init__(
        self,
        store: PlayStatsStore,
        provider: Optional[SimilarArtistProvider] = None,
        *,
        half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
        favourite_weight: float = FAVOURITE_WEIGHT,
        cooldown_hours: float = DEFAULT_COOLDOWN_HOURS,
    ) -> None:
        if not math.isfinite(half_life_days) or half_life_days <= 0:
            raise ValueError("half_life_days must be positive")
        if not math.isfinite(favourite_weight) or favourite_weight < 0 or not math.isfinite(cooldown_hours) or cooldown_hours < 0:
            raise ValueError("Weights and cooldown must be finite and nonnegative")
        self._store = store
        self._provider = provider
        self._half_life = float(half_life_days)
        self._favourite_weight = float(favourite_weight)
        self._cooldown = float(cooldown_hours) * 3600.0

    # -- scoring ------------------------------------------------------
    def _decay(self, age_days: float) -> float:
        """Exponential recency decay with a configurable half-life."""
        if math.isinf(age_days):
            return 0.0
        return 0.5 ** (age_days / self._half_life)

    def artist_affinity(self, stats: Optional[Sequence[TrackStat]] = None) -> list[ArtistScore]:
        """Rank artists by how strongly the listener favours them.

        An artist's score sums each of their tracks' play counts weighted
        by recency, plus a flat bonus per favourited track.
        """
        stats = list(stats) if stats is not None else self._store.all_stats()
        buckets: dict[str, dict[str, Any]] = {}

        for stat in stats:
            key = _normalise_artist(stat.artist)
            if not key:
                continue
            bucket = buckets.setdefault(
                key, {"display": stat.artist, "score": 0.0, "plays": 0, "tracks": 0}
            )
            bucket["display"] = _better_display_name(bucket["display"], stat.artist)
            contribution = stat.play_count * self._decay(stat.age_days)
            if stat.is_favourite:
                contribution += self._favourite_weight
            bucket["score"] += contribution
            bucket["plays"] += stat.play_count
            bucket["tracks"] += 1

        scores = [
            ArtistScore(
                artist=data["display"],
                score=round(data["score"], 6),
                play_count=data["plays"],
                track_count=data["tracks"],
            )
            for data in buckets.values()
        ]
        scores.sort(key=lambda a: (-a.score, a.artist.casefold()))
        return scores

    def top_artists(self, limit: int = 10) -> list[ArtistScore]:
        return self.artist_affinity()[: max(0, limit)]

    # -- shelves ------------------------------------------------------
    def recommend_for_you(self, limit: int = 20) -> list[Recommendation]:
        """Tracks from the user's own library, ranked by artist affinity.

        Tracks played inside the cooldown window are suppressed: without
        that, this shelf degenerates into a copy of "recently played",
        which users read as the feature being broken.
        """
        stats = self._store.all_stats()
        if not stats:
            return []

        affinity_scores = self.artist_affinity(stats)
        affinity = {_normalise_artist(a.artist): a.score for a in affinity_scores}
        display = {_normalise_artist(a.artist): a.artist for a in affinity_scores}
        now = time.time()
        results: list[Recommendation] = []

        for stat in stats:
            key = _normalise_artist(stat.artist)
            base = affinity.get(key, 0.0)
            if base <= 0.0:
                continue
            if stat.last_played_at and (now - stat.last_played_at) < self._cooldown:
                continue

            # Favour tracks the user has heard less often *within* an
            # artist they like, so the shelf surfaces deep cuts rather
            # than repeating the same three songs.
            novelty = 1.0 / (1.0 + math.log1p(max(0, stat.play_count)))
            score = base * novelty
            if stat.is_favourite:
                score *= 1.25

            results.append(
                Recommendation(
                    video_id=stat.video_id,
                    title=stat.title,
                    artist=display.get(key, stat.artist),
                    thumbnail=stat.thumbnail,
                    score=score,
                    reason=f"Because you listen to {display.get(key, stat.artist)}",
                    source="library",
                )
            )

        results.sort(key=lambda r: (-r.score, r.title.casefold(), r.video_id))
        return _unique_recommendations(results, limit)

    def similar_artist_names(self, artist: str, limit: int = 10) -> list[str]:
        """Similar artists, served from cache when possible.

        Performs network I/O on a cache miss — call from a worker thread.
        """
        if not artist or limit <= 0:
            return []
        cached = self._store.get_cached_similar(artist)
        if cached is not None:
            return cached[:limit]
        if self._provider is None:
            return []
        try:
            names = self._provider.similar_artists(artist, limit=limit)
        except Exception as exc:
            logger.warning("Similar-artist provider %s failed: %s", self._provider.name, exc)
            raise
        # Cache even an empty result, so a dead artist does not trigger a
        # network round trip on every render of the shelf.
        if not isinstance(names, (list, tuple)):
            raise ValueError("Invalid similar artists response")
        names = list(dict.fromkeys(name.strip() for name in names if isinstance(name, str) and name.strip()))
        self._store.cache_similar(artist, names)
        return names[:limit]

    def similar_to_artist(self, artist: str, limit: int = 20) -> list[Recommendation]:
        """Library tracks by artists similar to ``artist``.

        Returns tracks the user already has, by neighbouring artists —
        useful even with no provider configured, since a listener's own
        library usually contains several related artists.
        """
        names = self.similar_artist_names(artist, limit=max(limit, 10))
        if not names:
            return []
        wanted = {_normalise_artist(n) for n in names if n}
        wanted.discard(_normalise_artist(artist))

        results = [
            Recommendation(
                video_id=stat.video_id,
                title=stat.title,
                artist=stat.artist,
                thumbnail=stat.thumbnail,
                score=1.0 + stat.play_count * 0.1,
                reason=f"Similar to {artist}",
                source="similar",
            )
            for stat in self._store.all_stats()
            if _normalise_artist(stat.artist) in wanted
        ]
        results.sort(key=lambda r: (-r.score, r.title.casefold(), r.video_id))
        return _unique_recommendations(results, limit)

    def build_mix(self, seed: dict[str, Any], limit: int = 25) -> list[Recommendation]:
        """Build a mix around one seed track — the one-click "make a mix" action.

        Ordering is deliberate: more of the seed artist first, then
        neighbouring artists, then general affinity picks. Duplicates are
        removed while preserving that priority.
        """
        if limit <= 0:
            return []
        seed_artist = str(seed.get("artist") or "").strip()
        seed_id = _track_key(seed) if seed else ""
        seed_key = _normalise_artist(seed_artist)

        picked: dict[str, Recommendation] = {}

        def add(items: Iterable[Recommendation]) -> None:
            for item in items:
                if len(picked) >= limit:
                    return
                if not item.video_id or _stored_key(item.video_id) == seed_id:
                    continue
                picked.setdefault(_stored_key(item.video_id), item)

        if seed_key:
            same_artist = [
                Recommendation(
                    video_id=s.video_id,
                    title=s.title,
                    artist=s.artist,
                    thumbnail=s.thumbnail,
                    score=100.0 + s.play_count,
                    reason=f"More from {seed_artist}",
                    source="seed-artist",
                )
                for s in self._store.all_stats()
                if _normalise_artist(s.artist) == seed_key
            ]
            same_artist.sort(key=lambda r: (-r.score, r.title.casefold(), r.video_id))
            add(same_artist)
            add(self.similar_to_artist(seed_artist, limit=limit))

        add(self.recommend_for_you(limit=limit))
        return list(picked.values())[:max(0, limit)]


# ---------------------------------------------------------------------------
# Qt facade — keeps all network work off the GUI thread
# ---------------------------------------------------------------------------
try:
    from PyQt6.QtCore import QObject, QRunnable, QThreadPool, Qt, pyqtSignal

    _QT_AVAILABLE = True
except Exception:  # pragma: no cover - Qt is optional for the pure engine
    _QT_AVAILABLE = False


if _QT_AVAILABLE:

    class _RecommendationTask(QRunnable):
        """Runs one engine call on the thread pool."""

        def __init__(self, fn, signals: "_TaskSignals", tag: str, token: int, is_current) -> None:
            super().__init__()
            self.setAutoDelete(True)
            self._fn = fn
            self._signals = signals
            self._tag = tag
            self._token = token
            self._is_current = is_current

        def run(self) -> None:
            if not self._is_current():
                return
            try:
                result = [r.to_dict() for r in self._fn()]
            except Exception as exc:
                logger.exception("Recommendation task %s failed", self._tag)
                try:
                    self._signals.failed.emit(self._tag, self._token, str(exc))
                except RuntimeError:
                    pass
                return
            try:
                self._signals.done.emit(self._tag, self._token, result)
            except RuntimeError:
                pass  # receiver destroyed during shutdown

    class _TaskSignals(QObject):
        done = pyqtSignal(str, int, list)
        failed = pyqtSignal(str, int, str)

    class RecommendationService(QObject):
        """Thread-safe front end for the UI.

        Every method returns immediately and delivers results through
        :attr:`recommendations_ready`, so a slow Last.fm call can never
        block the interface.
        """

        state_changed = pyqtSignal(str, str)
        recommendations_ready = pyqtSignal(str, list)  # (tag, [track_dict])
        recommendations_failed = pyqtSignal(str, str)  # (tag, error)

        def __init__(
            self,
            engine: RecommendationEngine,
            parent: Optional[QObject] = None,
            max_threads: int = 2,
        ) -> None:
            super().__init__(parent)
            self._engine = engine
            self._pool = QThreadPool(self)
            self._pool.setMaxThreadCount(max(1, max_threads))
            self._signals = _TaskSignals()
            self._generations = {}
            self._closed = False
            self.states = {}
            self.results = {}
            self.errors = {}
            self._signals.done.connect(self._accept_result, Qt.ConnectionType.QueuedConnection)
            self._signals.failed.connect(self._accept_error, Qt.ConnectionType.QueuedConnection)

        @property
        def engine(self) -> RecommendationEngine:
            return self._engine

        def request_for_you(self, limit: int = 20) -> None:
            self._submit("for_you", lambda: self._engine.recommend_for_you(limit))

        def request_similar_to(self, artist: str, limit: int = 20) -> None:
            self._submit("similar", lambda: self._engine.similar_to_artist(artist, limit))

        def request_mix(self, seed: dict[str, Any], limit: int = 25) -> None:
            snapshot = dict(seed)
            self._submit("mix", lambda: self._engine.build_mix(snapshot, limit))

        def invalidate(self) -> None:
            """Playback/stat context changed; late results cannot publish."""
            for tag in self._generations:
                self._generations[tag] += 1
                self.results.pop(tag, None)
                self.errors.pop(tag, None)
                self._set_state(tag, "IDLE")

        def _set_state(self, tag, state):
            self.states[tag] = state
            self.state_changed.emit(tag, state)

        def _accepts(self, tag, token):
            return not self._closed and token == self._generations.get(tag)

        def _accept_result(self, tag, token, result):
            if not self._accepts(tag, token):
                return
            self.results[tag] = result
            self.errors.pop(tag, None)
            self._set_state(tag, "READY" if result else "EMPTY")
            self.recommendations_ready.emit(tag, result)

        def _accept_error(self, tag, token, error):
            if not self._accepts(tag, token):
                return
            self.errors[tag] = error
            self._set_state(tag, "ERROR")
            self.recommendations_failed.emit(tag, error)

        def _submit(self, tag: str, fn) -> None:
            if self._closed:
                return
            token = self._generations.get(tag, 0) + 1
            self._generations[tag] = token
            self._set_state(tag, "LOADING")
            task = _RecommendationTask(fn, self._signals, tag, token, lambda: self._accepts(tag, token))
            try:
                self._pool.start(task)
            except RuntimeError as exc:
                self._accept_error(tag, token, str(exc))

        def shutdown(self, timeout_ms: int = 2000) -> None:
            self._closed = True
            self.invalidate()
            try:
                self._pool.clear()
                self._pool.waitForDone(timeout_ms)
            except RuntimeError as exc:
                logger.debug("Recommendation pool shutdown: %s", exc)

else:  # pragma: no cover

    class RecommendationService:  # type: ignore[no-redef]
        """Placeholder raised only if Qt is unavailable."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("RecommendationService requires PyQt6")


__all__ = [
    "ArtistScore",
    "DeezerSimilarArtists",
    "LastFmSimilarArtists",
    "PlayStatsStore",
    "Recommendation",
    "RecommendationEngine",
    "RecommendationService",
    "SimilarArtistProvider",
    "TrackStat",
]
