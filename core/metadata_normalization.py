"""Opt-in comparison fields, never musical identity or display metadata.

NFKC/casefold is deliberately international. Only explicit trailing qualifiers
are removed from title_core; title and qualifiers retain their information.
Collapsed artist punctuation is ambiguous and is never a generic separator.
No provider calls, storage, caching, fuzzy matching or version classification.
"""
from dataclasses import dataclass
from enum import Enum
import math
import re
import unicodedata


_PUNCTUATION = str.maketrans({
    "‘": "'", "’": "'", "ʼ": "'", "“": '"', "”": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    "\u200b": None, "\ufeff": None, "\u2060": None,
})
_CLOSERS = {')': '(', ']': '[', '}': '{'}
_OPENERS = frozenset(_CLOSERS.values())
_FEATURE = re.compile(r"(?<!\w)(?:feat\.?|ft\.?|featuring)\s+")
_FEATURE_BLOCK = re.compile(r"^(?:feat\.?|ft\.?|featuring)\s+(.+)$")
_NOISE = frozenset({
    "official audio", "official video", "official music video", "music video",
    "lyric video", "lyrics video", "lyrics", "audio", "video", "visualizer",
    "hd", "4k", "hq", "official", "mv", "youtube",
})
_NOISE_SEPARATOR = re.compile(r"\s*(?:\+|\||/)\s*")
_QUALIFIER = re.compile(
    r"(?:live(?: version| at .+| from .+| in .+| on .+| recording| session| concert| acoustic(?: session)?)?"
    r"|(?:.+ )?remix(?: version)?|acoustic(?: version| session)?"
    r"|instrumental(?: version)?|karaoke(?: version)?|(?:.+ )?cover(?: version)?"
    r"|slowed(?: down)?(?: (?:\+|&|and) reverb)?|sped up|nightcore|reverb"
    r"|(?:[0-9]{4} )?remaster(?:ed)?(?: [0-9]{4})?"
    r"|(?:.+ )?radio edit|(?:.+ )?edit|demo|session|concert)"
)
_HINT = re.compile(
    r"(?<!\w)(?:radio edit|sped up|remaster(?:ed)?|instrumental|nightcore|"
    r"acoustic|karaoke|concert|session|slowed|reverb|remix|cover|live|edit|demo)(?!\w)"
)
_CLOCK = re.compile(r"[0-9]+:(?:[0-5][0-9]:)?[0-5][0-9](?:\.[0-9]+)?")
_MAX_DURATION = 2**63 - 1


class DurationUnit(str, Enum):
    MILLISECONDS = "milliseconds"
    SECONDS = "seconds"
    CLOCK = "clock"


class TitleQualifierContext(str, Enum):
    BRACKET = "bracket"
    DASH = "dash"


@dataclass(frozen=True, slots=True)
class TitleQualifier:
    """Normalized suffix fragment, including unrecognized retained qualifiers."""
    text: str
    context: TitleQualifierContext


@dataclass(frozen=True, slots=True)
class NormalizedTitle:
    title: str
    title_core: str
    featured_artists: tuple[str, ...] = ()
    version_hints: tuple[str, ...] = ()
    noise_hints: tuple[str, ...] = ()
    qualifiers: tuple[str, ...] = ()

    def __post_init__(self):
        for name in ("featured_artists", "version_hints", "noise_hints", "qualifiers"):
            object.__setattr__(self, name, tuple(getattr(self, name)))


@dataclass(frozen=True, slots=True)
class NormalizedTrackFields:
    title: str
    title_core: str
    artists: tuple[str, ...] = ()
    featured_artists: tuple[str, ...] = ()
    album: str | None = None
    duration_ms: int | None = None
    version_hints: tuple[str, ...] = ()
    noise_hints: tuple[str, ...] = ()
    qualifiers: tuple[str, ...] = ()

    def __post_init__(self):
        for name in ("artists", "featured_artists", "version_hints", "noise_hints", "qualifiers"):
            object.__setattr__(self, name, tuple(getattr(self, name)))


def normalize_text(value: str | None) -> str:
    """Comparison text only. Preserve accents, ZWJ/ZWNJ, emoji and punctuation."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError("Metadata text must be a string or None")
    value = unicodedata.normalize("NFKC", value).translate(_PUNCTUATION).casefold()
    # Casefold can create combining sequences; normalize again for idempotence.
    value = unicodedata.normalize("NFKC", value)
    return " ".join(value.split())


def normalize_artist(value: str | None) -> str:
    return normalize_text(value)


def normalize_album(value: str | None) -> str | None:
    return normalize_text(value) or None


def _unique(values):
    return tuple(dict.fromkeys(value for value in values if value))


def _balanced_brackets(text):
    stack = []
    for char in text:
        if char in _OPENERS:
            stack.append(char)
        elif char in _CLOSERS:
            if not stack or stack.pop() != _CLOSERS[char]:
                return False
    return not stack


def _suffix_blocks(text, *, allow_block_only=False):
    """Consume disjoint balanced trailing blocks backwards, in linear time.

    Nested content is retained verbatim. Unmatched/mixed brackets stop parsing;
    a block-only title is not interpreted as a qualifier without a core title.
    """
    end = len(text)
    blocks = []
    while end:
        while end and text[end - 1].isspace():
            end -= 1
        if not end or text[end - 1] not in _CLOSERS:
            break
        stack = []
        start = end - 1
        while start >= 0:
            char = text[start]
            if char in _CLOSERS:
                stack.append(_CLOSERS[char])
            elif char in _OPENERS:
                if not stack or stack.pop() != char:
                    return text, ()
                if not stack:
                    break
            start -= 1
        if start < 0:
            return text, ()
        blocks.append((text[start:end], text[start + 1:end - 1].strip()))
        end = start
    prefix = text[:end].rstrip()
    # A balanced trailing block can sit inside a malformed outer title.
    # Preserve that entire title instead of inventing a qualifier boundary.
    if not _balanced_brackets(prefix):
        return text, ()
    return (prefix, tuple(reversed(blocks))) if prefix or allow_block_only else (text, ())


def _top_level_dash_parts(text):
    """Split spaced dashes outside brackets in one forward pass."""
    parts, start, depth = [], 0, 0
    for position, char in enumerate(text):
        if char in _OPENERS:
            depth += 1
        elif char in _CLOSERS:
            depth -= 1
        elif depth == 0 and char == " " and text.startswith(" - ", position):
            parts.append(text[start:position])
            start = position + 3
    return (*parts, text[start:])


def extract_title_qualifiers(normalized: NormalizedTrackFields | NormalizedTitle) -> tuple[TitleQualifier, ...]:
    """Additive context API; do not change legacy title_core/hints/qualifiers.

    Accept already normalized fields, not raw metadata. Balanced trailing
    bracket blocks and spaced dash components retain their source context.
    No version meaning is assigned here. The consumer decides which trailing
    dash components are qualifiers, and must not mine core-title keywords.
    """
    if not isinstance(normalized, (NormalizedTitle, NormalizedTrackFields)):
        raise TypeError("Expected normalized title or track fields")
    title = normalized.title
    # The existing scanner already validates these disjoint suffix blocks.
    # Avoid two extra full-title scans for the common no-dash input.
    if " - " not in title:
        _, blocks = _suffix_blocks(title)
        return tuple(TitleQualifier(body, TitleQualifierContext.BRACKET) for _, body in blocks)
    if not _balanced_brackets(title):
        return ()
    parts = _top_level_dash_parts(title)
    if not parts[0]:
        return ()
    result = []
    for index, part in enumerate(parts):
        prefix, blocks = _suffix_blocks(part, allow_block_only=index > 0)
        if index and prefix:
            result.append(TitleQualifier(prefix, TitleQualifierContext.DASH))
        result.extend(TitleQualifier(body, TitleQualifierContext.BRACKET) for _, body in blocks)
    return tuple(result)


def is_noise_qualifier(text: str) -> bool:
    """Already normalized provider/quality-only fragment, no version evidence.

    8D markers remain untouched by legacy normalization; consumers may still
    ignore them as recording-version evidence.
    """
    if text in _NOISE or text in {"8d", "8d audio"}:
        return True
    pieces = _NOISE_SEPARATOR.split(text)
    return len(pieces) > 1 and all(piece in _NOISE for piece in pieces)


def extract_featured_artists(value: str | None) -> tuple[str, tuple[str, ...]]:
    """Primary credit + explicit feat/ft/featuring credit, not separator guessing.

    A collapsed guest such as 'B & C' remains one credit. 'with' is ambiguous
    and stays in the name/title; structured provider arrays are preferable.
    """
    text = normalize_text(value)
    prefix, blocks = _suffix_blocks(text)
    if len(blocks) == 1:
        match = _FEATURE_BLOCK.fullmatch(blocks[0][1])
        if match:
            return prefix, (match[1].strip(),)
    match = _FEATURE.search(text)
    if match and match.start() > 0:
        primary, guest = text[:match.start()].rstrip(), text[match.end():].strip()
        if primary and guest and not any(char in primary + guest for char in "()[]{}"):
            return primary, (guest,)
    return text, ()


def normalize_artists(artists) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Keep structured order; deduplicate exact normalized credits, first wins."""
    if artists is None:
        artists = ()
    elif isinstance(artists, str):
        artists = (artists,)
    primary, featured = [], []
    for artist in artists:
        name, guests = extract_featured_artists(artist)
        primary.append(name)
        featured.extend(guests)
    return _unique(primary), _unique(featured)


def _qualifier(body):
    match = _FEATURE_BLOCK.fullmatch(body)
    if match:
        return (match[1].strip(),), (), ()
    if body in _NOISE:
        return (), (), (body,)
    pieces = _NOISE_SEPARATOR.split(body)
    if len(pieces) > 1 and all(piece in _NOISE for piece in pieces):
        return (), (), _unique(pieces)
    # Question marks explicitly preserve ambiguity instead of guessing a version.
    if "?" not in body and _QUALIFIER.fullmatch(body):
        hints = _unique("remaster" if match[0] == "remastered" else match[0]
                        for match in _HINT.finditer(body))
        return (), hints, ()
    return None


def normalize_title(value: str | None) -> NormalizedTitle:
    title = normalize_text(value)
    prefix, blocks = _suffix_blocks(title)
    retained, qualifiers = [], []
    for full, body in blocks:
        if _qualifier(body) is None:
            retained.append(full)
        else:
            qualifiers.append(body)
    core = " ".join((prefix, *retained)).strip()
    if qualifiers and core.endswith(" -"):
        core = core[:-2].rstrip()
    # Only spaced dash separators qualify; AC/DC and blink-182 remain intact.
    parts = core.split(" - ")
    dash_qualifiers = []
    while len(parts) > 1 and parts[0] and _qualifier(parts[-1]) is not None:
        dash_qualifiers.append(parts.pop())
    core = " - ".join(parts)
    qualifiers[:0] = reversed(dash_qualifiers)
    primary, guests = extract_featured_artists(core)
    if guests:
        # Preserve the removed text and marker in qualifiers, not just the name.
        qualifiers.insert(0, core[len(primary):].strip())
        core = primary
    featured, versions, noise = list(guests), [], []
    for qualifier in qualifiers:
        result = _qualifier(qualifier)
        if result:
            found_featured, found_versions, found_noise = result
            featured.extend(found_featured)
            versions.extend(found_versions)
            noise.extend(found_noise)
    return NormalizedTitle(title, core, _unique(featured), _unique(versions),
                           _unique(noise), tuple(qualifiers))


def normalize_duration_ms(value, *, unit: DurationUnit) -> int | None:
    """Explicit units. Unknown/invalid → None; fractional ms round half-even."""
    try:
        unit = DurationUnit(unit)
    except (ValueError, TypeError):
        return None
    if value is None or isinstance(value, bool):
        return None
    if unit == DurationUnit.CLOCK:
        if not isinstance(value, str) or not _CLOCK.fullmatch(value.strip()):
            return None
        parts = value.strip().split(":")
        try:
            seconds = 0
            for part in parts[:-1]:
                seconds = seconds * 60 + int(part)
            # Whole fields are exact; only the fractional seconds use float.
            if seconds > _MAX_DURATION // 60000:
                return None
            number = seconds * 60000 + round(float(parts[-1]) * 1000)
        except (ValueError, OverflowError):
            return None
    else:
        factor = 1000 if unit == DurationUnit.SECONDS else 1
        if type(value) is int:
            number = value * factor
        elif isinstance(value, (float, str)):
            try:
                raw = float(value)
                if not math.isfinite(raw) or raw <= 0 or raw > _MAX_DURATION / factor:
                    return None
                number = round(raw * factor)
            except (ValueError, OverflowError):
                return None
        else:
            return None
    return number if 0 < number <= _MAX_DURATION else None


def normalize_track_fields(*, title: str | None = "", artists=(), album: str | None = None,
                           duration_ms=None) -> NormalizedTrackFields:
    """Common provider-neutral input shape; caller resolves duration units."""
    parsed = normalize_title(title)
    primary, featured = normalize_artists(artists)
    return NormalizedTrackFields(
        parsed.title, parsed.title_core, primary,
        _unique((*featured, *parsed.featured_artists)), normalize_album(album),
        normalize_duration_ms(duration_ms, unit=DurationUnit.MILLISECONDS),
        parsed.version_hints, parsed.noise_hints, parsed.qualifiers,
    )


def normalize_canonical_track(track) -> NormalizedTrackFields:
    """Read only display fields. Never inspect canonical/provider IDs or write DB."""
    return normalize_track_fields(title=track.title, artists=track.artists,
                                  album=track.album, duration_ms=track.duration_ms)
