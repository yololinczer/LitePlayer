"""Derived, opt-in source trust; independent of track identity and persistence.

Flags must describe structural source evidence supplied by an adapter, not
presentation text. No I/O, provider calls, selection, ranking or cache here.
"""
from dataclasses import dataclass
from enum import Enum

from core.canonical_tracks import Provider

TRUST_POLICY_VERSION = 1


class SourceClass(str, Enum):
    LOCAL_EXACT = "local_exact"
    OFFICIAL_CATALOG = "official_catalog"
    OFFICIAL_ARTIST = "official_artist"
    TOPIC = "topic"
    COMMUNITY = "community"
    UNKNOWN = "unknown"


class TrustLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    UNKNOWN = "unknown"


class MetadataSource(str, Enum):
    EMBEDDED_TAGS = "embedded_tags"
    FILENAME = "filename"
    UNKNOWN = "unknown"


class TrustSignal(str, Enum):
    SOURCE_ORIGIN = "source_origin"
    LOCAL_ACCESS = "local_access"
    METADATA_PROVENANCE = "metadata_provenance"
    PLAYBACK_STATE = "playback_state"
    CONFLICT = "conflict"


@dataclass(frozen=True, slots=True)
class SourceTrustInput:
    provider: Provider | None
    is_catalog: bool | None = None
    is_official_artist: bool | None = None
    is_topic: bool | None = None
    is_community: bool | None = None
    is_available: bool | None = None
    local_exists: bool | None = None
    local_readable: bool | None = None
    metadata_source: MetadataSource = MetadataSource.UNKNOWN
    metadata_complete: bool | None = None
    source_conflict: bool = False

    def __post_init__(self):
        if self.provider is not None and not isinstance(self.provider, Provider):
            raise TypeError("Provider must be a known enum or None boundary sentinel")
        if not isinstance(self.metadata_source, MetadataSource):
            raise TypeError("Expected explicit MetadataSource")
        for name in ("is_catalog", "is_official_artist", "is_topic", "is_community",
                     "is_available", "local_exists", "local_readable", "metadata_complete"):
            value = getattr(self, name)
            if value is not None and type(value) is not bool:
                raise TypeError("Source evidence must be bool or None")
        if type(self.source_conflict) is not bool:
            raise TypeError("source_conflict must be bool")


@dataclass(frozen=True, slots=True)
class TrustEvidence:
    signal: TrustSignal
    outcome: TrustLevel
    detail: str

    def __post_init__(self):
        if not isinstance(self.signal, TrustSignal) or not isinstance(self.outcome, TrustLevel):
            raise TypeError("Expected typed trust evidence")
        if not isinstance(self.detail, str):
            raise TypeError("Evidence detail must be immutable text")


@dataclass(frozen=True, slots=True)
class TrustProfile:
    source_class: SourceClass
    metadata: TrustLevel
    playback: TrustLevel
    evidence: tuple[TrustEvidence, ...]
    has_conflict: bool = False

    def __post_init__(self):
        if not isinstance(self.source_class, SourceClass) or not isinstance(self.metadata, TrustLevel) or not isinstance(self.playback, TrustLevel):
            raise TypeError("Expected typed source/capability tiers")
        if type(self.has_conflict) is not bool:
            raise TypeError("has_conflict must be bool")
        object.__setattr__(self, "evidence", tuple(self.evidence))
        if any(not isinstance(item, TrustEvidence) for item in self.evidence):
            raise TypeError("Expected immutable TrustEvidence")


_METADATA = {
    SourceClass.OFFICIAL_CATALOG: TrustLevel.HIGH,
    SourceClass.OFFICIAL_ARTIST: TrustLevel.MEDIUM,
    SourceClass.TOPIC: TrustLevel.MEDIUM,
    SourceClass.COMMUNITY: TrustLevel.LOW,
    SourceClass.UNKNOWN: TrustLevel.UNKNOWN,
}
_ORIGIN_DETAIL = {
    SourceClass.LOCAL_EXACT: "current nonempty local file is readable",
    SourceClass.OFFICIAL_CATALOG: "explicit provider catalog entity evidence",
    SourceClass.OFFICIAL_ARTIST: "explicit original-artist source evidence",
    SourceClass.TOPIC: "explicit structural Topic source evidence",
    SourceClass.COMMUNITY: "explicit user-upload origin evidence",
    SourceClass.UNKNOWN: "source origin unresolved; display names carry no proof",
}


def classify_source_trust(value: SourceTrustInput) -> TrustProfile:
    """Semantic tiers, not probabilities or a recording match decision."""
    if not isinstance(value, SourceTrustInput):
        raise TypeError("Expected prepared SourceTrustInput")
    remote = value.is_catalog is True or value.is_official_artist is True or value.is_topic is True or value.is_community is True
    conflict = (value.source_conflict
        or (value.provider == Provider.LOCAL and remote)
        or (value.provider != Provider.LOCAL and (value.local_exists is not None or value.local_readable is not None))
        or (value.local_exists is False and value.local_readable is True)
        or (value.is_community is True and (value.is_catalog is True or value.is_official_artist is True or value.is_topic is True))
        or (value.is_official_artist is True and value.is_topic is True))
    if conflict:
        source = SourceClass.UNKNOWN
    elif value.provider == Provider.LOCAL:
        source = SourceClass.LOCAL_EXACT if value.local_exists is True and value.local_readable is True else SourceClass.UNKNOWN
    elif value.is_catalog is True:
        source = SourceClass.OFFICIAL_CATALOG
    elif value.is_official_artist is True:
        source = SourceClass.OFFICIAL_ARTIST
    elif value.is_topic is True:
        source = SourceClass.TOPIC
    elif value.is_community is True:
        source = SourceClass.COMMUNITY
    else:
        source = SourceClass.UNKNOWN
    if source == SourceClass.LOCAL_EXACT:
        metadata = (TrustLevel.MEDIUM if value.metadata_source == MetadataSource.EMBEDDED_TAGS and value.metadata_complete is True
                    else TrustLevel.LOW if value.metadata_source != MetadataSource.UNKNOWN else TrustLevel.UNKNOWN)
    else:
        metadata = _METADATA[source]
    unavailable = (value.is_available is False or
        (value.provider == Provider.LOCAL and (value.local_exists is False or value.local_readable is False)))
    if unavailable:
        playback = TrustLevel.LOW
    elif conflict:
        playback = TrustLevel.UNKNOWN
    elif source == SourceClass.LOCAL_EXACT:
        playback = TrustLevel.HIGH
    elif value.is_available is True:
        playback = TrustLevel.HIGH if source == SourceClass.OFFICIAL_CATALOG else TrustLevel.MEDIUM
    else:
        playback = TrustLevel.UNKNOWN
    local_level = (TrustLevel.UNKNOWN if value.provider != Provider.LOCAL else
                   TrustLevel.HIGH if value.local_exists is True and value.local_readable is True else
                   TrustLevel.LOW if value.local_exists is False or value.local_readable is False else TrustLevel.UNKNOWN)
    evidence = (
        TrustEvidence(TrustSignal.SOURCE_ORIGIN, TrustLevel.UNKNOWN if conflict else metadata, _ORIGIN_DETAIL[source]),
        TrustEvidence(TrustSignal.LOCAL_ACCESS, local_level, "local probe supplied; no filesystem access in classifier"),
        TrustEvidence(TrustSignal.METADATA_PROVENANCE, metadata, "source provenance tier; tag completeness cannot prove identity"),
        TrustEvidence(TrustSignal.PLAYBACK_STATE, playback, "current availability/suitability; no stream or decoder probe"),
        TrustEvidence(TrustSignal.CONFLICT, TrustLevel.LOW if conflict else TrustLevel.UNKNOWN,
                      "inconsistent structural source evidence" if conflict else "no structural source conflict"),
    )
    return TrustProfile(source, metadata, playback, evidence, conflict)
