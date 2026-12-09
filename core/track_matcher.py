"""Opt-in recording/version comparison, independent of providers and transport.

Prepared inputs only: normalize → classify → prepare → match. No persistence,
source ranking/selection, aliases, provider calls or automatic canonical merge.
EXACT may have metadata anomalies; it is not permission to persist a mapping.
"""
from dataclasses import dataclass
from enum import Enum
import re
from uuid import UUID

from core.canonical_tracks import CanonicalTrack, ProviderIdentity, normalize_isrc
from core.metadata_normalization import NormalizedTrackFields
from core.version_classifier import TrackVersion, TrackVersionProfile, VersionConfidence
from core.recording_variants import RecordingVariantEvidence, VariantTruth
from core.match_authority import MatchAuthority


class MatchDecision(str, Enum):
    EXACT = "exact"
    STRONG = "strong"
    UNCERTAIN = "uncertain"
    REJECT = "reject"


class MatchSignal(str, Enum):
    CANONICAL_ID = "canonical_id"
    PROVIDER_IDENTITY = "provider_identity"
    ISRC = "isrc"
    TITLE = "title"
    ARTIST = "artist"
    FEATURED_ARTIST = "featured_artist"
    DURATION = "duration"
    VERSION = "version"
    ALBUM = "album"
    RECORDING_VARIANT = "recording_variant"


class EvidenceOutcome(str, Enum):
    EXACT = "exact"
    SUPPORT = "support"
    NEUTRAL = "neutral"
    CONTRADICTION = "contradiction"
    HARD_CONTRADICTION = "hard_contradiction"


@dataclass(frozen=True, slots=True)
class TrackMatchInput:
    normalized: NormalizedTrackFields
    version: TrackVersionProfile
    isrc: str | None = None
    canonical_id: str | None = None
    provider_identities: tuple[ProviderIdentity, ...] = ()
    variant_evidence: RecordingVariantEvidence = RecordingVariantEvidence()
    authority: MatchAuthority | None = None

    def __post_init__(self):
        if not isinstance(self.variant_evidence, RecordingVariantEvidence):
            raise TypeError("Expected immutable recording facts")
        if self.authority is not None and not isinstance(self.authority, MatchAuthority):
            raise TypeError("Expected immutable comparison authority")
        if not isinstance(self.normalized, NormalizedTrackFields) or not isinstance(self.version, TrackVersionProfile):
            raise TypeError("Expected normalized fields and supplied version profile")
        fields = self.normalized
        if not isinstance(fields.title, str) or not isinstance(fields.title_core, str):
            raise ValueError("Prepared title fields must be strings")
        if fields.album is not None and not isinstance(fields.album, str):
            raise ValueError("Prepared album must be a string or None")
        if any(not isinstance(value, str) or not value for value in (*fields.artists, *fields.featured_artists)):
            raise ValueError("Prepared artists must be non-empty strings")
        if fields.duration_ms is not None and (type(fields.duration_ms) is not int or not 0 < fields.duration_ms <= 2**63-1):
            raise ValueError("Prepared duration must be positive integer milliseconds or None")
        tags = set(self.version.version_tags)
        if tags != {item.tag for item in self.version.evidence} or bool(tags) != self.version.has_alternate_version_evidence:
            raise ValueError("Version profile must have consistent supporting evidence")
        if {TrackVersion.SLOWED, TrackVersion.SPED_UP} <= tags and not self.version.has_conflict:
            raise ValueError("Contradictory version profile must declare its conflict")
        object.__setattr__(self, "isrc", normalize_isrc(self.isrc))
        if self.canonical_id is not None:
            if not isinstance(self.canonical_id, str):
                raise ValueError("Canonical ID must be a UUID string or None")
            object.__setattr__(self, "canonical_id", str(UUID(self.canonical_id)))
        identities = tuple(self.provider_identities)
        if any(not isinstance(item, ProviderIdentity) or item.entity_type != "track" for item in identities):
            raise ValueError("Only exact track ProviderIdentity values are accepted")
        object.__setattr__(self, "provider_identities", tuple(sorted(set(identities),
            key=lambda item: (item.provider.value, item.entity_type, item.provider_id))))


@dataclass(frozen=True, slots=True)
class MatchEvidence:
    signal: MatchSignal
    outcome: EvidenceOutcome
    weight: int
    detail: str

    def __post_init__(self):
        if not isinstance(self.signal, MatchSignal):
            object.__setattr__(self, "signal", MatchSignal(self.signal))
        if not isinstance(self.outcome, EvidenceOutcome):
            object.__setattr__(self, "outcome", EvidenceOutcome(self.outcome))
        if type(self.weight) is not int or not isinstance(self.detail, str):
            raise ValueError("Evidence weight/detail must be immutable int/string values")


@dataclass(frozen=True, slots=True)
class MatchResult:
    decision: MatchDecision
    score: int
    evidence: tuple[MatchEvidence, ...]
    contradictions: tuple[MatchEvidence, ...]
    has_anomaly: bool = False
    authority: MatchAuthority | None = None

    def __post_init__(self):
        if not isinstance(self.decision, MatchDecision):
            object.__setattr__(self, "decision", MatchDecision(self.decision))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        object.__setattr__(self, "contradictions", tuple(self.contradictions))
        if type(self.score) is not int or not 0 <= self.score <= 100:
            raise ValueError("Score must be an integer in 0..100")
        if any(not isinstance(item, MatchEvidence) for item in (*self.evidence, *self.contradictions)):
            raise ValueError("Result evidence must contain immutable MatchEvidence")


STRONG_THRESHOLD = 88
EXCELLENT_ABSOLUTE_MS, EXCELLENT_PERCENT = 1500, 1
GOOD_ABSOLUTE_MS, GOOD_PERCENT = 3000, 2
WEAK_ABSOLUTE_MS, WEAK_PERCENT = 5000, 3
HARD_ABSOLUTE_MS, HARD_PERCENT = 10000, 10
_UNKNOWN_ARTISTS = frozenset({"unknown artist", "неизвестный исполнитель"})
_UNKNOWN_ALBUMS = frozenset({"unknown album", "неизвестный альбом"})
_NUMBERS = re.compile(r"(?<!\w)([0-9]+)(?!\w)|(?<!\w)part +([ivxlcdm]+)(?!\w)")
_HARD_VERSIONS = ((TrackVersion.LIVE, TrackVersion.REMIX),
                  (TrackVersion.SLOWED, TrackVersion.SPED_UP))
# Generic marker spelling is not a named recording detail. Anything else stays
# opaque: different or omitted venue/remixer/mastering qualifiers cap metadata.
_GENERIC_VERSION = frozenset({
    "live", "live version", "live recording", "concert", "concert version", "concert recording", "in concert",
    "session", "session version", "acoustic", "acoustic version", "remix", "remix version",
    "remaster", "remastered", "remaster version", "remastered version", "digital remaster",
    "edit", "edit version", "radio edit", "radio version", "demo", "demo version",
    "instrumental", "instrumental version", "karaoke", "karaoke version", "cover", "cover version",
    "slowed", "slowed down", "slowed version", "sped up", "sped up version", "speed up version",
    "nightcore", "nightcore version", "reverb", "reverbed", "reverb version",
})


def prepare_match_input(track: CanonicalTrack, normalized: NormalizedTrackFields,
                        version: TrackVersionProfile) -> TrackMatchInput:
    """Copy only identity fields; caller supplies matching normalized snapshots."""
    if not isinstance(track, CanonicalTrack):
        raise TypeError("Expected CanonicalTrack; adapt provider data before preparation")
    return TrackMatchInput(normalized, version, track.isrc, track.canonical_id,
                           track.provider_identities, track.variant_evidence)


def _recording_variant(a, b):
    left, right = a.variant_evidence.explicit, b.variant_evidence.explicit
    if VariantTruth.UNKNOWN in (left, right):
        return MatchEvidence(MatchSignal.RECORDING_VARIANT, EvidenceOutcome.NEUTRAL,
                             0, "explicit status unknown; absence does not mean clean"), left != right
    if left != right:
        return MatchEvidence(MatchSignal.RECORDING_VARIANT, EvidenceOutcome.HARD_CONTRADICTION,
                             -40, "known provider/user explicit versus clean conflict"), True
    return MatchEvidence(MatchSignal.RECORDING_VARIANT, EvidenceOutcome.NEUTRAL,
                         0, "compatible declared explicit status; not recording identity proof"), False


def _identity(a, b):
    same_canonical = a.canonical_id is not None and a.canonical_id == b.canonical_id
    same_source = bool(set(a.provider_identities).intersection(b.provider_identities))
    same_isrc = a.isrc is not None and a.isrc == b.isrc
    evidence = [
        MatchEvidence(MatchSignal.CANONICAL_ID, EvidenceOutcome.EXACT if same_canonical else EvidenceOutcome.NEUTRAL,
                      100 if same_canonical else 0, "same canonical UUID" if same_canonical else "no shared canonical UUID; different IDs are neutral"),
        MatchEvidence(MatchSignal.PROVIDER_IDENTITY, EvidenceOutcome.EXACT if same_source else EvidenceOutcome.NEUTRAL,
                      100 if same_source else 0, "shared exact track identity" if same_source else "no shared exact track identity; source names carry no weight"),
    ]
    if same_isrc:
        evidence.append(MatchEvidence(MatchSignal.ISRC, EvidenceOutcome.EXACT, 100, "same valid ISRC"))
    elif a.isrc is not None and b.isrc is not None:
        evidence.append(MatchEvidence(MatchSignal.ISRC, EvidenceOutcome.CONTRADICTION, -15, "different valid ISRCs; metadata-only decision capped"))
    else:
        evidence.append(MatchEvidence(MatchSignal.ISRC, EvidenceOutcome.NEUTRAL, 0, "ISRC unavailable on one or both records"))
    return same_canonical or same_source or same_isrc, evidence


def _title(a, b):
    left, right = a.normalized.title_core, b.normalized.title_core
    if not left or not right:
        return MatchEvidence(MatchSignal.TITLE, EvidenceOutcome.NEUTRAL, 0, "non-empty title missing"), True
    if left == right:
        return MatchEvidence(MatchSignal.TITLE, EvidenceOutcome.EXACT, 40, "exact non-empty normalized title_core"), False
    unclear = (TrackVersion.UNKNOWN in a.version.version_tags or TrackVersion.UNKNOWN in b.version.version_tags or
               any(value.version.version_tags and any(char in value.normalized.title_core for char in "()[]{}") for value in (a, b)))
    if unclear:
        return MatchEvidence(MatchSignal.TITLE, EvidenceOutcome.CONTRADICTION, -10, "non-exact core with unresolved/residual version qualifier"), True
    if _NUMBERS.findall(left) != _NUMBERS.findall(right):
        return MatchEvidence(MatchSignal.TITLE, EvidenceOutcome.HARD_CONTRADICTION, -40, "numeric or Part/Roman title sequence differs"), True
    lwords, rwords = frozenset(left.split()), frozenset(right.split())
    if lwords == rwords or (min(len(lwords), len(rwords)) >= 2 and (lwords < rwords or rwords < lwords) and abs(len(lwords)-len(rwords)) == 1):
        return MatchEvidence(MatchSignal.TITLE, EvidenceOutcome.SUPPORT, 20, "soft token order/subset relation; never exact title"), True
    return MatchEvidence(MatchSignal.TITLE, EvidenceOutcome.HARD_CONTRADICTION, -40, "non-equivalent normalized title_core"), True


def _artists(a, b):
    left, right = a.normalized.artists, b.normalized.artists
    if not left or not right or any(value in _UNKNOWN_ARTISTS for value in (*left, *right)):
        return MatchEvidence(MatchSignal.ARTIST, EvidenceOutcome.NEUTRAL, 0, "artist credit unavailable or presentation placeholder"), True
    if left == right:
        return MatchEvidence(MatchSignal.ARTIST, EvidenceOutcome.EXACT, 30, "exact ordered artists"), False
    if frozenset(left) == frozenset(right):
        return MatchEvidence(MatchSignal.ARTIST, EvidenceOutcome.SUPPORT, 28, "same complete collaboration set; order differs"), False
    if left[0] == right[0]:
        return MatchEvidence(MatchSignal.ARTIST, EvidenceOutcome.SUPPORT, 20, "same primary artist; incomplete/different collaboration credits"), True
    if any("," in value or "&" in value or " x " in value for value in (*left, *right)):
        return MatchEvidence(MatchSignal.ARTIST, EvidenceOutcome.CONTRADICTION, -10, "ambiguous collapsed artist credit; no separator/alias guessing"), True
    return MatchEvidence(MatchSignal.ARTIST, EvidenceOutcome.HARD_CONTRADICTION, -35, "different unambiguous primary artist credits; aliases unresolved"), True


def _featured(a, b):
    left, right = a.normalized.featured_artists, b.normalized.featured_artists
    if not left or not right:
        return MatchEvidence(MatchSignal.FEATURED_ARTIST, EvidenceOutcome.NEUTRAL, 0, "featured credit missing; omission is neutral"), False
    if frozenset(left) == frozenset(right):
        return MatchEvidence(MatchSignal.FEATURED_ARTIST, EvidenceOutcome.SUPPORT, 1, "same explicit featured credits"), False
    return MatchEvidence(MatchSignal.FEATURED_ARTIST, EvidenceOutcome.CONTRADICTION, -5, "different non-empty featured credits"), True


def _duration(a, b):
    left, right = a.normalized.duration_ms, b.normalized.duration_ms
    if left is None or right is None:
        return MatchEvidence(MatchSignal.DURATION, EvidenceOutcome.NEUTRAL, 0, "duration unavailable; metadata-only decision capped"), True
    delta, maximum = abs(left-right), max(left, right)
    for absolute, percent, weight, name in (
        (EXCELLENT_ABSOLUTE_MS, EXCELLENT_PERCENT, 20, "excellent"),
        (GOOD_ABSOLUTE_MS, GOOD_PERCENT, 18, "good"),
        (WEAK_ABSOLUTE_MS, WEAK_PERCENT, 8, "weak"),
    ):
        if delta <= absolute and delta*100 <= maximum*percent:
            return MatchEvidence(MatchSignal.DURATION, EvidenceOutcome.SUPPORT, weight,
                                 f"delta={delta}ms; {name}, <=min({absolute}ms,{percent}% max)"), name == "weak"
    if delta > HARD_ABSOLUTE_MS and delta*100 > maximum*HARD_PERCENT:
        return MatchEvidence(MatchSignal.DURATION, EvidenceOutcome.HARD_CONTRADICTION, -30,
                             f"delta={delta}ms; >max({HARD_ABSOLUTE_MS}ms,{HARD_PERCENT}% max)"), True
    return MatchEvidence(MatchSignal.DURATION, EvidenceOutcome.CONTRADICTION, -20,
                         f"delta={delta}ms; suspicious duration outside compatible bands"), True


def _versions(a, b):
    left, right = a.version, b.version
    ltags, rtags = frozenset(left.version_tags), frozenset(right.version_tags)
    if left.has_conflict or right.has_conflict:
        return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.CONTRADICTION, -4, "internally conflicted version profile; cannot auto-match metadata"), True
    for x, y in _HARD_VERSIONS:
        if (x in ltags and y not in ltags and y in rtags and x not in rtags) or (y in ltags and x not in ltags and x in rtags and y not in rtags):
            return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.HARD_CONTRADICTION, -25, f"exclusive version conflict: {x.value}/{y.value}"), True
    if TrackVersion.UNKNOWN in ltags or TrackVersion.UNKNOWN in rtags:
        return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.CONTRADICTION, -4, "UNKNOWN alternate version; identity proof required"), True
    if ltags != rtags:
        return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.CONTRADICTION, -4, "different/partial version tags; UNSPECIFIED is not ORIGINAL"), True
    if not ltags:
        return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.NEUTRAL, 0, "both UNSPECIFIED; absence is not proof of original recording"), False
    if left.confidence != VersionConfidence.HIGH or right.confidence != VersionConfidence.HIGH:
        return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.CONTRADICTION, -4, "explicit version evidence is not high confidence"), True
    ldetails = frozenset((item.tag, item.raw) for item in left.evidence if item.raw not in _GENERIC_VERSION)
    rdetails = frozenset((item.tag, item.raw) for item in right.evidence if item.raw not in _GENERIC_VERSION)
    if ldetails != rdetails:
        return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.CONTRADICTION, -4, "version detail differs/omitted: venue, remixer, mastering or qualifier"), True
    return MatchEvidence(MatchSignal.VERSION, EvidenceOutcome.SUPPORT, 4, "same high-confidence version tags and compatible explicit details"), False


def _album(a, b):
    left, right = a.normalized.album, b.normalized.album
    if left and left == right and left not in _UNKNOWN_ALBUMS:
        return MatchEvidence(MatchSignal.ALBUM, EvidenceOutcome.SUPPORT, 5, "same non-placeholder normalized album"), False
    return MatchEvidence(MatchSignal.ALBUM, EvidenceOutcome.NEUTRAL, 0, "album missing/different/placeholder; release context only"), False


def match_tracks(a: TrackMatchInput, b: TrackMatchInput) -> MatchResult:
    """Symmetric, deterministic diagnostic result; no automatic mapping writes.

    Identity proof fixes EXACT/100 but never hides contradictory metadata.
    Without it, hard contradiction forces REJECT and any soft cap forces
    UNCERTAIN. STRONG requires exact title, complete compatible artists and
    excellent/good duration, in addition to the explicit score threshold.
    """
    if not isinstance(a, TrackMatchInput) or not isinstance(b, TrackMatchInput):
        raise TypeError("match_tracks requires prepared TrackMatchInput values")
    exact, evidence = _identity(a, b)
    capped = any(item.signal == MatchSignal.ISRC and item.outcome == EvidenceOutcome.CONTRADICTION
                 for item in evidence)
    for compare in (_title, _artists, _featured, _duration, _versions, _album, _recording_variant):
        item, cap = compare(a, b)
        evidence.append(item)
        capped = capped or cap
    contradictions = tuple(item for item in evidence if item.outcome in
                           (EvidenceOutcome.CONTRADICTION, EvidenceOutcome.HARD_CONTRADICTION))
    authority = a.authority if a.authority == b.authority else None
    if exact:
        return MatchResult(MatchDecision.EXACT, 100, tuple(evidence), contradictions, bool(contradictions), authority)
    score = max(0, min(100, sum(item.weight for item in evidence)))
    if any(item.outcome == EvidenceOutcome.HARD_CONTRADICTION for item in contradictions):
        decision = MatchDecision.REJECT
    elif capped or score < STRONG_THRESHOLD:
        decision = MatchDecision.UNCERTAIN
    else:
        decision = MatchDecision.STRONG
    return MatchResult(decision, score, tuple(evidence), contradictions, authority=authority)
