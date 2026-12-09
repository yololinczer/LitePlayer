"""Lyrics providers and LRC parsing for LitePlayer.

Replaces the inline provider logic in ``integrations/lyrics_manager.py``.
Everything here is Qt-free and individually testable; ``LyricsManager``
keeps its role as the Qt-facing owner of the worker thread.

Bugs this module fixes
----------------------
**Genius was queried without a token.** ``_try_genius_api`` was guarded by
``if REQUESTS_AVAILABLE`` alone, so with no token configured it sent
``Authorization: Bearer None``, got 401, and swallowed the failure — one
guaranteed dead round trip on every lookup. :class:`GeniusProvider` now
reports itself unavailable when no token is set.

**Mojibake on scraped pages.** ``requests`` follows RFC 2616 and falls
back to ISO-8859-1 for ``text/*`` responses that declare no charset, so
``response.text`` mangled every non-ASCII lyric — exactly the "wrong
encoding" symptom. :func:`_decode_response` decodes explicitly instead.

**LRC lines with repeated timestamps were dropped.** A line such as
``[00:12.00][01:30.00]Chorus`` carries the same text at two positions;
the old single-match regex kept only the first, so repeated choruses
never highlighted the second time around.

**Provider order.** ``syncedlyrics`` ran first, which aggregates several
back ends and is slow. LRCLIB is a single fast endpoint with the best
synced coverage, so it now leads and ``syncedlyrics`` is the broad net
behind it.

**No local fallback.** Embedded ``USLT``/``SYLT``/``©lyr`` tags were never
read, so a fully tagged local file still showed "Lyrics not found" when
offline. :class:`EmbeddedTagProvider` closes that gap.
"""

from __future__ import annotations

import bisect
import logging
import math
import unicodedata
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence, runtime_checkable

logger = logging.getLogger(__name__)

#: Timeout for HTTP requests owned by LitePlayer. Third-party syncedlyrics
#: manages its own requests and does not expose a timeout argument.
DEFAULT_TIMEOUT: float = 6.0

#: ``[mm:ss.xx]`` or ``[mm:ss]``; ``xx`` may be 2 or 3 digits.
_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")

#: LRC metadata headers: ``[ar:...]``, ``[ti:...]``, ``[offset:+250]``.
_METADATA_RE = re.compile(r"^\[([a-zA-Z#]+):(.*)\]$")


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LyricsLine:
    """One timed line of synced lyrics."""

    time_ms: int
    text: str


@dataclass(slots=True)
class Lyrics:
    """A lyrics lookup result.

    ``synced`` is the authoritative form when present; ``plain_text`` is
    always populated so a view can render something either way.
    """

    kind: str = "none"  # "synced" | "plain" | "none" | "error"
    error: str = ""
    lines: list[LyricsLine] = field(default_factory=list)
    plain_text: str = ""
    source: str = ""
    # LRC: positive offset advances lyrics, negative delays them.
    offset_ms: int = 0
    _times: tuple[int, ...] = field(init=False, repr=False)

    def __post_init__(self):
        self.lines.sort(key=lambda line: line.time_ms)
        self._times = tuple(line.time_ms for line in self.lines)

    @property
    def is_synced(self) -> bool:
        return self.kind == "synced" and bool(self.lines)

    @property
    def is_empty(self) -> bool:
        return self.kind == "none" or (not self.lines and not self.plain_text.strip())

    def to_dict(self) -> dict[str, Any]:
        """Backwards-compatible shape for the existing lyrics widget.

        The old manager emitted ``{"type": "synced", "lines": [(ms, text)]}``
        or ``{"type": "plain", "text": ...}``; that contract is preserved
        so the view needs no change.
        """
        if self.is_synced:
            return {
                "type": "synced",
                "lines": [(line.time_ms, line.text) for line in self.lines],
                "source": self.source,
                "offset_ms": self.offset_ms,
            }
        if self.plain_text.strip():
            return {"type": "plain", "text": self.plain_text, "source": self.source}
        if self.kind == "error":
            return {"type": "error", "message": self.error or "Lyrics provider error"}
        return {"type": "not_found", "message": "Lyrics not found"}

    def line_index_at(self, position_ms: int) -> int:
        """Index of the line active at ``position_ms``, or ``-1``.

        Uses binary search: this is called on every position tick (five
        times a second), and the previous linear scan walked the whole
        lyric each time.
        """
        if not self.lines:
            return -1
        target = position_ms + self.offset_ms
        index = bisect.bisect_right(self._times, target) - 1
        return index if index >= 0 else -1

    def line_at(self, position_ms: int) -> Optional[tuple[int, str]]:
        index = self.line_index_at(position_ms)
        if index < 0:
            return None
        return index, self.lines[index].text


# ---------------------------------------------------------------------------
# LRC parsing
# ---------------------------------------------------------------------------
def parse_lrc(text: str) -> Lyrics:
    """Parse LRC or plain text into a :class:`Lyrics`.

    Handles repeated timestamps on one line, ``[offset:...]`` headers, and
    files that mix timed lines with untimed ones. Metadata headers are
    consumed rather than leaking into the displayed text, which the old
    parser did whenever a file had no timed lines at all.
    """
    if not text or not text.strip():
        return Lyrics()

    timed: list[LyricsLine] = []
    untimed: list[str] = []
    offset_ms = 0

    for raw_line in text.splitlines():
        line = raw_line.lstrip("\ufeff").strip()
        if not line:
            continue

        matches = list(_TIMESTAMP_RE.finditer(line))
        if matches:
            # Text is whatever follows the final timestamp on the line.
            body = line[matches[-1].end():].strip()
            for match in matches:
                minutes = int(match.group(1))
                seconds = int(match.group(2))
                if seconds >= 60:
                    continue
                fraction = match.group(3) or "0"
                # Two digits mean centiseconds, three mean milliseconds.
                milliseconds = int(fraction.ljust(3, "0")[:3]) if len(fraction) == 3 \
                    else int(fraction.ljust(2, "0")[:2]) * 10
                stamp = (minutes * 60 + seconds) * 1000 + milliseconds
                if body:
                    timed.append(LyricsLine(stamp, body))
            continue

        meta = _METADATA_RE.match(line)
        if meta:
            key, value = meta.group(1).lower(), meta.group(2).strip()
            if key == "offset":
                try:
                    offset_ms = int(value.replace("+", ""))
                except ValueError:
                    pass
            continue  # never render metadata as a lyric

        untimed.append(line)

    if timed:
        timed.sort(key=lambda item: item.time_ms)
        return Lyrics(
            kind="synced",
            lines=timed,
            plain_text="\n".join(line.text for line in timed),
            offset_ms=offset_ms,
        )

    if untimed:
        return Lyrics(kind="plain", plain_text="\n".join(untimed))

    return Lyrics()


_GENIUS_NOISE = (
    re.compile(r"^\d+\s+Contributors?.*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"\b\d*\s*Embed\s*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^You might also like.*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^See .+ Live.*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^Get tickets.*$", re.MULTILINE | re.IGNORECASE),
)


def clean_scraped_lyrics(text: str, *, strip_sections: bool = False) -> str:
    """Strip Genius page furniture from scraped lyrics.

    ``strip_sections`` removes ``[Chorus]``-style markers. It defaults to
    **off**: the old cleaner deleted every bracketed span unconditionally,
    which also destroyed legitimate lyrics that happen to use brackets,
    and its ``len(line) > 1`` filter silently dropped one-character lines
    such as a lone "O" or CJK text.
    """
    cleaned = text
    for pattern in _GENIUS_NOISE:
        cleaned = pattern.sub("", cleaned)
    if strip_sections:
        cleaned = re.sub(r"^\[[^\]]{0,40}\]\s*$", "", cleaned, flags=re.MULTILINE)

    lines = [line.rstrip() for line in cleaned.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()

    # Collapse runs of blank lines to a single separator.
    result: list[str] = []
    for line in lines:
        if not line.strip() and result and not result[-1].strip():
            continue
        result.append(line)
    return "\n".join(result)


# ---------------------------------------------------------------------------
# Provider protocol
# ---------------------------------------------------------------------------
@runtime_checkable
class LyricsProvider(Protocol):
    """One source of lyrics. Implementations may block; never call on the GUI thread."""

    name: str

    def available(self) -> bool:
        """False when the provider cannot run (missing dependency or token)."""
        ...

    def fetch(self, title: str, artist: str, **hints: Any) -> Optional[Lyrics]:
        """Return lyrics/None; failures are isolated by LyricsProviderChain."""
        ...


def _decode_response(response: Any) -> str:
    """Decode an HTTP response body without the ISO-8859-1 trap.

    ``requests`` defaults ``response.encoding`` to ISO-8859-1 for
    ``text/*`` replies that omit a charset, so ``response.text`` silently
    mangles UTF-8. Honour a declared charset, otherwise decode as UTF-8.
    """
    declared = (response.headers.get("content-type") or "").lower()
    if "charset=" in declared:
        charset = declared.split("charset=", 1)[1].split(";")[0].strip()
    else:
        charset = "utf-8"
    try:
        return response.content.decode(charset, errors="replace")
    except (LookupError, AttributeError):
        return response.content.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

def select_lrclib_result(rows, title, artist, duration=None):
    def normal(text):
        return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', str(text)).casefold()))
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        candidate = row.get('trackName') or row.get('name') or ''
        if normal(candidate) != normal(title) or normal(row.get('artistName', '')) != normal(artist):
            continue
        distance = 0.0
        if duration and row.get('duration') is not None:
            try:
                distance = abs(float(row['duration']) - float(duration))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(distance) or distance > max(10.0, float(duration) * .08):
                continue
        matches.append((distance, row))
    return min(matches, key=lambda item: item[0])[1] if matches else None

class LrclibProvider:
    """LRCLIB — free, no key, best synced coverage. Tried first."""

    name = "lrclib"
    _GET = "https://lrclib.net/api/get"
    _SEARCH = "https://lrclib.net/api/search"

    def __init__(self, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._timeout = timeout

    def available(self) -> bool:
        try:
            import requests  # noqa: F401
            return True
        except ImportError:
            return False

    def fetch(self, title: str, artist: str, **hints: Any) -> Optional[Lyrics]:
        from utils.http_client import http_get

        duration = hints.get("duration_seconds")
        params: dict[str, Any] = {"track_name": title, "artist_name": artist}
        if hints.get("album"):
            params["album_name"] = hints["album"]
        if duration:
            params["duration"] = int(duration)

        errors = []
        for url, query in ((self._GET, params), (self._SEARCH, {"q": f"{artist} {title}".strip()})):
            try:
                with http_get(url, params=query, timeout=self._timeout) as response:
                    if response.status_code == 404:
                        continue
                    if response.status_code != 200:
                        raise RuntimeError(f"LRCLIB HTTP {response.status_code}")
                    data = response.json()
            except Exception as exc:
                errors.append(exc)
                logger.debug("LRCLIB request failed (%s): %s", url, exc)
                continue

            if not isinstance(data, (dict, list)):
                errors.append(ValueError("Invalid LRCLIB response"))
                continue
            data = select_lrclib_result(data if isinstance(data, list) else [data], title, artist, duration)
            if not isinstance(data, dict):
                continue

            synced = data.get("syncedLyrics")
            if isinstance(synced, str) and synced.strip():
                result = parse_lrc(synced)
                if not result.is_empty:
                    result.source = self.name
                    return result
            plain = data.get("plainLyrics")
            if isinstance(plain, str) and plain.strip():
                return Lyrics(kind="plain", plain_text=plain.strip(), source=self.name)
        if errors:
            raise RuntimeError("LRCLIB lookup failed") from errors[0]
        return None


class SyncedLyricsProvider:
    """``syncedlyrics`` — aggregates several back ends. Broad but slower."""

    name = "syncedlyrics"

    def available(self) -> bool:
        try:
            import syncedlyrics  # noqa: F401
            return True
        except ImportError:
            return False

    def fetch(self, title: str, artist: str, **hints: Any) -> Optional[Lyrics]:
        import syncedlyrics

        query = f"{title} {artist}".strip()
        import inspect
        search = getattr(syncedlyrics, "search", None)
        if search is None:
            raw = syncedlyrics.get_lyrics(query, allow_plain_format=True)
        else:
            parameters = inspect.signature(search).parameters
            options = {}
            if "providers" in parameters:
                # Musixmatch in syncedlyrics writes credentials relative to CWD
                # and has an unbounded token retry. Use its public provider filter
                # to keep installed/read-only runs free of these side effects.
                options["providers"] = ["Lrclib", "Deezer", "NetEase", "Megalobiz", "Genius"]
            if "allow_plain_format" in parameters:
                raw = search(query, allow_plain_format=True, **options)
            elif "plain_only" in parameters:
                raw = search(query, plain_only=False, **options)
            else:
                raw = search(query, **options)

        if not raw:
            return None
        if not isinstance(raw, str):
            raise ValueError("Invalid syncedlyrics response")
        result = parse_lrc(raw)
        if result.is_empty:
            return None
        result.source = self.name
        return result


class GeniusProvider:
    """Genius — plain lyrics only, and only when a token is configured.

    Genius serves lyrics as HTML, so this scrapes the song page after an
    API search. Without a token the class reports itself unavailable
    instead of issuing a doomed ``Bearer None`` request.
    """

    name = "genius"
    _SEARCH = "https://api.genius.com/search"

    def __init__(self, token: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._token = (token or "").strip()
        self._timeout = timeout

    def set_token(self, token: Optional[str]) -> None:
        self._token = (token or "").strip()

    def available(self) -> bool:
        if not self._token:
            return False
        try:
            import bs4  # noqa: F401
            import requests  # noqa: F401
            return True
        except ImportError:
            return False

    def fetch(self, title: str, artist: str, **hints: Any) -> Optional[Lyrics]:
        import bs4
        from utils.http_client import http_get

        try:
            with http_get(
                self._SEARCH,
                headers={"Authorization": f"Bearer {self._token}"},
                params={"q": f"{artist} {title}".strip()},
                timeout=self._timeout,
            ) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Genius HTTP {response.status_code}")
                hits = response.json().get("response", {}).get("hits", [])
            if not hits:
                return None
            candidates = []
            for hit in hits:
                if not isinstance(hit, dict) or not isinstance(hit.get("result"), dict):
                    continue
                candidate = hit["result"]
                primary = candidate.get("primary_artist") or {}
                if not isinstance(primary, dict):
                    continue
                if select_lrclib_result([{"trackName": candidate.get("title", ""),
                                         "artistName": primary.get("name", "")}], title, artist):
                    candidates.append(candidate)
            song_url = candidates[0].get("url") if candidates else None
            if not song_url:
                return None
            # The API-provided lyric page must not downgrade its HTTPS origin.
            from utils.http_client import check_redirect
            check_redirect(self._SEARCH, song_url)
            with http_get(song_url, timeout=self._timeout) as page:
                if page.status_code != 200:
                    raise RuntimeError(f"Genius page HTTP {page.status_code}")
                html = _decode_response(page)
        except Exception as exc:
            from utils.network_errors import raise_if_certificate_error
            raise_if_certificate_error(exc)
            logger.debug("Genius lookup failed: %s", exc)
            raise

        soup = bs4.BeautifulSoup(html, "html.parser")
        containers = soup.select("div[data-lyrics-container='true']")
        if not containers:
            return None
        text = "\n".join(c.get_text(separator="\n") for c in containers)
        cleaned = clean_scraped_lyrics(text)
        if not cleaned.strip():
            return None
        return Lyrics(kind="plain", plain_text=cleaned, source=self.name)


class EmbeddedTagProvider:
    """Lyrics embedded in the audio file's own tags.

    Last in the chain but the only one that works offline. Reads ID3
    ``SYLT`` (synced) and ``USLT`` (unsynced), MP4 ``©lyr``, and Vorbis
    ``LYRICS``/``UNSYNCEDLYRICS`` comments.
    """

    name = "embedded-tags"

    def available(self) -> bool:
        try:
            import mutagen  # noqa: F401
            return True
        except ImportError:
            return False

    def fetch(self, title: str, artist: str, **hints: Any) -> Optional[Lyrics]:
        path = hints.get("file_path")
        if not path:
            return None
        try:
            candidate = Path(path)
            if not candidate.is_file():
                return None
        except OSError:
            return None

        from mutagen import File as MutagenFile

        try:
            audio = MutagenFile(str(candidate))
        except Exception as exc:
            logger.debug("Could not read tags from %s: %s", candidate, exc)
            raise
        if audio is None:
            return None

        tags = getattr(audio, "tags", None)

        # ID3 SYLT carries real timing — prefer it over any plain text.
        if tags is not None and hasattr(tags, "getall"):
            try:
                for frame in tags.getall("SYLT"):
                    if getattr(frame, "format", 2) != 2:
                        continue  # MPEG frame counts are not milliseconds
                    pairs = getattr(frame, "text", None) or []
                    lines = []
                    for pair in pairs:
                        try:
                            chunk, stamp = pair
                            text = str(chunk or "").strip()
                            if text:
                                lines.append(LyricsLine(max(0, int(stamp)), text))
                        except (TypeError, ValueError, OverflowError):
                            continue
                    if lines:
                        lines.sort(key=lambda item: item.time_ms)
                        return Lyrics(
                            kind="synced",
                            lines=lines,
                            plain_text="\n".join(line.text for line in lines),
                            source=self.name,
                        )
            except Exception as exc:
                logger.debug("SYLT parse failed: %s", exc)

            try:
                for frame in tags.getall("USLT"):
                    text = str(getattr(frame, "text", "") or "").strip()
                    if text:
                        result = parse_lrc(text)
                        result.source = self.name
                        return result if not result.is_empty else None
            except Exception as exc:
                logger.debug("USLT parse failed: %s", exc)

        for key in ("\xa9lyr", "lyrics", "LYRICS", "UNSYNCEDLYRICS", "unsyncedlyrics"):
            try:
                value = audio.get(key)
            except Exception:
                continue
            if not value:
                continue
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            text = str(value).strip()
            if text:
                result = parse_lrc(text)
                result.source = self.name
                return result if not result.is_empty else None
        return None


# ---------------------------------------------------------------------------
# Chain
# ---------------------------------------------------------------------------
class LyricsProviderChain:
    """Tries providers in order and returns the first usable result.

    A plain-text hit does not stop the search immediately: it is held
    while the remaining providers are tried, because a later synced
    result is strictly more useful. The best result found wins.
    """

    def __init__(
        self,
        providers: Optional[Sequence[LyricsProvider]] = None,
        *,
        genius_token: Optional[str] = None,
        prefer_synced: bool = True,
    ) -> None:
        if providers is None:
            providers = [
                LrclibProvider(),
                SyncedLyricsProvider(),
                GeniusProvider(genius_token),
                EmbeddedTagProvider(),
            ]
        self._providers = list(providers)
        self._prefer_synced = prefer_synced

    @property
    def providers(self) -> list[LyricsProvider]:
        return list(self._providers)

    def available_providers(self) -> list[str]:
        """Names of providers that can actually run — useful for diagnostics."""
        names = []
        for provider in self._providers:
            try:
                if provider.available():
                    names.append(provider.name)
            except Exception:
                pass
        return names

    def fetch(
        self,
        title: str,
        artist: str,
        *,
        is_cancelled=None,
        **hints: Any,
    ) -> Lyrics:
        """Run the chain.

        Args:
            title: Track title.
            artist: Track artist.
            is_cancelled: Optional zero-argument callable checked between
                providers. The old fetcher called ``QThread.quit()`` to
                cancel, which does nothing to a ``run()`` without an event
                loop, so a cancelled lookup still ran every provider to
                completion. This gives cancellation a real effect.
            **hints: Extra context (``album``, ``duration_seconds``,
                ``file_path``) that individual providers may use.

        Returns:
            The best :class:`Lyrics` found; empty when nothing matched.
        """
        if not title and not artist and not hints.get("file_path"):
            return Lyrics()

        best: Optional[Lyrics] = None
        errors = []

        for provider in self._providers:
            if is_cancelled is not None and is_cancelled():
                logger.debug("Lyrics lookup cancelled before %s", provider.name)
                return best or Lyrics()

            try:
                if provider.name in {"lrclib", "syncedlyrics", "genius"} and (not title or not artist):
                    continue
                if not provider.available():
                    logger.debug("Skipping unavailable lyrics provider: %s", provider.name)
                    continue
                result = provider.fetch(title, artist, **hints)
                if result is not None and not isinstance(result, Lyrics):
                    raise ValueError("Invalid lyrics provider result")
                if result is not None and result.kind == "error":
                    raise RuntimeError(result.error or "Lyrics provider error")
            except Exception as exc:
                errors.append(exc)
                # A provider must never take the whole chain down.
                logger.debug("Lyrics provider %s raised: %s", provider.name, exc)
                continue

            if result is None or result.is_empty:
                continue
            if not result.source:
                result.source = provider.name

            if result.is_synced or not self._prefer_synced:
                logger.info("Lyrics for %r by %r from %s", title, artist, result.source)
                return result

            if best is None:
                best = result  # keep the plain hit, keep looking for synced

        if best is not None:
            logger.info("Plain lyrics for %r by %r from %s", title, artist, best.source)
            return best
        logger.info("No lyrics found for %r by %r", title, artist)
        if errors:
            return Lyrics(kind="error", error="Не удалось загрузить текст. Повторите попытку.")
        return Lyrics()


__all__ = [
    "EmbeddedTagProvider",
    "GeniusProvider",
    "LrclibProvider",
    "Lyrics",
    "LyricsLine",
    "LyricsProvider",
    "LyricsProviderChain",
    "SyncedLyricsProvider",
    "clean_scraped_lyrics",
    "parse_lrc",
]
