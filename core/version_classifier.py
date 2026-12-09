"""Opt-in version evidence, not musical identity, matching or source selection.

Input is already normalized. Only explicit title qualifier contexts carry
semantic weight. Core title, artists, album and ungrounded hints never decide a
tag. An empty profile is UNSPECIFIED, never proof of an original recording.
"""
from dataclasses import dataclass
from enum import Enum
import re

from core.metadata_normalization import (
    NormalizedTrackFields, TitleQualifierContext, extract_title_qualifiers,
    is_noise_qualifier,
)


class TrackVersion(str, Enum):
    LIVE = "live"
    CONCERT = "concert"
    SESSION = "session"
    ACOUSTIC = "acoustic"
    REMIX = "remix"
    REMASTER = "remaster"
    EDIT = "edit"
    RADIO_EDIT = "radio_edit"
    DEMO = "demo"
    INSTRUMENTAL = "instrumental"
    KARAOKE = "karaoke"
    COVER = "cover"
    SLOWED = "slowed"
    SPED_UP = "sped_up"
    NIGHTCORE = "nightcore"
    REVERB = "reverb"
    UNKNOWN = "unknown"


class VersionConfidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class EvidenceSource(str, Enum):
    BRACKET_QUALIFIER = "bracket_qualifier"
    DASH_QUALIFIER = "dash_qualifier"


@dataclass(frozen=True, slots=True)
class VersionEvidence:
    tag: TrackVersion
    source: EvidenceSource
    raw: str
    confidence: VersionConfidence

    def __post_init__(self):
        object.__setattr__(self, "tag", TrackVersion(self.tag))
        object.__setattr__(self, "source", EvidenceSource(self.source))
        object.__setattr__(self, "confidence", VersionConfidence(self.confidence))
        if not isinstance(self.raw, str) or not self.raw:
            raise ValueError("Evidence raw must be a non-empty normalized fragment")


@dataclass(frozen=True, slots=True)
class TrackVersionProfile:
    version_tags: tuple[TrackVersion, ...]
    confidence: VersionConfidence
    evidence: tuple[VersionEvidence, ...]
    has_alternate_version_evidence: bool
    has_conflict: bool = False

    def __post_init__(self):
        object.__setattr__(self, "version_tags", tuple(TrackVersion(tag) for tag in self.version_tags))
        object.__setattr__(self, "confidence", VersionConfidence(self.confidence))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        if any(not isinstance(item, VersionEvidence) for item in self.evidence):
            raise ValueError("Profile evidence must contain immutable VersionEvidence")


# Fixed priority, not input order, makes profiles comparable in a later phase.
_TAG_ORDER = {tag: index for index, tag in enumerate(TrackVersion)}
_CONFIDENCE_ORDER = {VersionConfidence.LOW: 0, VersionConfidence.MEDIUM: 1,
                     VersionConfidence.HIGH: 2}
_SOURCE = {TitleQualifierContext.BRACKET: EvidenceSource.BRACKET_QUALIFIER,
           TitleQualifierContext.DASH: EvidenceSource.DASH_QUALIFIER}
# Consume the whole qualifier, rather than mining keywords in an artist/venue.
# More specific multiword forms are atoms; Radio Edit does not emit EDIT.
_ATOMS = re.compile(
    r"(?:(?P<radio_edit>radio (?:edit|version))"
    r"|(?P<remaster>(?:[0-9]{4} |digital )?remaster(?:ed)?(?: [0-9]{4})?)"
    r"|(?P<sped_up>(?:sped|speed) up)"
    r"|(?P<slowed>slowed(?: down)?)"
    r"|(?P<concert>in concert|concert(?: recording)?)"
    r"|(?P<session>(?:bbc |studio )?session)"
    r"|(?P<live>live(?: recording)?)"
    r"|(?P<acoustic>acoustic)"
    r"|(?P<remix>remix)"
    r"|(?P<edit>(?:single |extended |club )?edit)"
    r"|(?P<demo>(?:early )?demo)"
    r"|(?P<instrumental>instrumental)"
    r"|(?P<karaoke>karaoke)"
    r"|(?P<cover>cover)"
    r"|(?P<nightcore>nightcore)"
    r"|(?P<reverb>reverb(?:ed)?))"
    r"(?: version)?(?=$|[ +&/,])"
)
_JOIN = re.compile(r" *(?:\+|&|/|,) *| +and +| +")
_COMBINED = re.compile(r" *(?:\+|&|/|,) *| +and +")
_LIVE_VENUE = re.compile(r"live (?:at|from|in|on) .+")
_NAMED = re.compile(r"(.+) (remix|cover)(?: version)?")
_UNKNOWN = re.compile(r"version [0-9]+|.+ version|.+ mix")
_CREDIT_PREFIX = re.compile(r"(?:feat\.?|ft\.?|featuring|with|from)(?: |$)")
_NON_VERSION_PREFIX = re.compile(
    r"(?:feat\.?|ft\.?|featuring|with|from|official|lyrics?|visualizer|"
    r"music video|audio|video)(?: |$)"
)


def _atoms(body):
    """Linear forward consumption. A leftover word invalidates this grammar."""
    position, tags = 0, set()
    while position < len(body):
        match = _ATOMS.match(body, position)
        if match is None:
            return None
        tags.add(TrackVersion(match.lastgroup))
        position = match.end()
        if position == len(body):
            return tuple(sorted(tags, key=_TAG_ORDER.__getitem__))
        join = _JOIN.match(body, position)
        if join is None or join.end() == len(body):
            return None
        position = join.end()
    return None


def _single(body):
    if not body or "?" in body or _NON_VERSION_PREFIX.match(body) or is_noise_qualifier(body):
        return None
    # All remaining venue text is opaque, even "Remix Club" or "Concert Hall".
    if _LIVE_VENUE.fullmatch(body):
        return (TrackVersion.LIVE,), VersionConfidence.HIGH
    tags = _atoms(body)
    if tags:
        return tags, VersionConfidence.HIGH
    named = _NAMED.fullmatch(body)
    if named and not any(char in named[1] for char in "()[]{}"):
        return (TrackVersion(named[2]),), VersionConfidence.HIGH
    # "Mix" is not a synonym for REMIX; Original Mix proves no alternative.
    if body == "original mix":
        return None
    if body == "mix":
        return (TrackVersion.UNKNOWN,), VersionConfidence.LOW
    if _UNKNOWN.fullmatch(body) and not any(char in body for char in "()[]{}"):
        return (TrackVersion.UNKNOWN,), VersionConfidence.HIGH
    return None


def _interpret(body):
    if not body or "?" in body or _CREDIT_PREFIX.match(body):
        return None
    if _LIVE_VENUE.fullmatch(body):
        return {TrackVersion.LIVE: VersionConfidence.HIGH}
    tags = _atoms(body)
    if tags:
        return {tag: VersionConfidence.HIGH for tag in tags}
    # Split only a bounded qualifier context, never the full title or artists.
    pieces = _COMBINED.split(body)
    if len(pieces) > 1:
        tags = {}
        for piece in pieces:
            result = _single(piece)
            if result is not None:
                for tag in result[0]:
                    tags[tag] = max(tags.get(tag, VersionConfidence.LOW), result[1],
                                    key=_CONFIDENCE_ORDER.__getitem__)
            elif not is_noise_qualifier(piece):
                break
        else:
            if tags:
                return tags
    result = _single(body)
    return {tag: result[1] for tag in result[0]} if result else None


def classify_track_version(normalized: NormalizedTrackFields) -> TrackVersionProfile:
    """Every tag has explicit, normalized source-fragment evidence.

    Hints without context and album/artist-only evidence are ignored. Unsupported
    dash components stop the trailing suffix chain. Bracket blocks are separate
    explicit contexts. Conflicting speed instructions retain both tags and their
    evidence, but lower the overall confidence. No matching policy is applied.
    """
    if not isinstance(normalized, NormalizedTrackFields):
        raise TypeError("Expected NormalizedTrackFields; normalize before classification")
    evidence, seen, stopped_dash = [], set(), False
    # Walk suffixes backwards to avoid reading a core dash component as a marker.
    for qualifier in reversed(extract_title_qualifiers(normalized)):
        is_dash = qualifier.context == TitleQualifierContext.DASH
        if is_dash and stopped_dash:
            continue
        result = _interpret(qualifier.text)
        if result is None:
            if is_dash and not is_noise_qualifier(qualifier.text):
                stopped_dash = True
            continue
        for tag, confidence in result.items():
            key = (tag, _SOURCE[qualifier.context], qualifier.text)
            if key not in seen:
                seen.add(key)
                evidence.append(VersionEvidence(tag, key[1], qualifier.text, confidence))
    # Generic EDIT adds no meaning alongside the specific RADIO_EDIT.
    if any(item.tag == TrackVersion.RADIO_EDIT for item in evidence):
        evidence = [item for item in evidence if item.tag != TrackVersion.EDIT]
    # Stable tag order, with source fragments in their original title order.
    evidence.reverse()
    evidence.sort(key=lambda item: _TAG_ORDER[item.tag])
    tags = tuple(sorted({item.tag for item in evidence}, key=_TAG_ORDER.__getitem__))
    conflict = TrackVersion.SLOWED in tags and TrackVersion.SPED_UP in tags
    confidence = (VersionConfidence.LOW if conflict or not evidence else
                  max((item.confidence for item in evidence), key=_CONFIDENCE_ORDER.__getitem__))
    return TrackVersionProfile(tags, confidence, tuple(evidence), bool(tags), conflict)
