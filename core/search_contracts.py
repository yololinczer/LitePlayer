"""Ephemeral provider candidates, independent of UI, transport and canonical ID.

Provider implementations are synchronous worker-call boundaries. Generations,
physical cancellation and scheduling belong to their callers. No provider
client, database, trust classification or playback selection is created here.
"""
from dataclasses import dataclass
from enum import Enum
from typing import ClassVar, Protocol, TypeAlias, runtime_checkable

from core.canonical_tracks import Provider, ProviderIdentity

MAX_SEARCH_LIMIT = 1000
DEFAULT_SEARCH_LIMIT = 30


class SearchKind(str, Enum):
    ALL = "all"
    TRACK = "track"
    ARTIST = "artist"
    ALBUM = "album"
    PLAYLIST = "playlist"


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    kind: SearchKind = SearchKind.ALL
    limit: int = DEFAULT_SEARCH_LIMIT

    def __post_init__(self):
        if not isinstance(self.query, str):
            raise TypeError("query must be a string")
        if not isinstance(self.kind, SearchKind):
            raise TypeError("kind must be SearchKind")
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_SEARCH_LIMIT:
            raise ValueError("limit must be an integer between 1 and 1000")
        # Keep original input; provider-required whitespace handling is separate.


EvidenceValue: TypeAlias = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class ProviderSearchEvidence:
    """Opaque, compact scalar attributes interpreted only at provider boundary.

    No raw JSON, clients, exception objects, buffers or mutable nested values.
    Adapters whitelist structural fields; generic consumers must not parse keys.
    """
    attributes: tuple[tuple[str, EvidenceValue], ...] = ()

    def __post_init__(self):
        entries = tuple(tuple(pair) for pair in self.attributes)
        if any(len(pair) != 2 or not isinstance(pair[0], str) or not pair[0]
               or type(pair[1]) not in (str, int, float, bool, type(None)) for pair in entries):
            raise TypeError("Evidence must contain named scalar pairs")
        if len({key for key, _ in entries}) != len(entries):
            raise ValueError("Duplicate evidence key")
        object.__setattr__(self, "attributes", entries)


EMPTY_EVIDENCE = ProviderSearchEvidence()


def _entity(result, kind):
    if not isinstance(result.provider, Provider):
        raise TypeError("Expected Provider")
    identity = result.identity
    if identity is not None and (
        not isinstance(identity, ProviderIdentity)
        or identity.provider != result.provider or identity.entity_type != kind.value
    ):
        raise ValueError("Identity provider/entity type must match result")
    if not isinstance(result.artwork_url, str) or not isinstance(result.evidence, ProviderSearchEvidence):
        raise TypeError("Expected artwork reference and compact evidence")


def _artists(result):
    if isinstance(result.artists, str):
        raise TypeError("artists must be a sequence of names")
    values = tuple(result.artists)
    if any(not isinstance(value, str) for value in values):
        raise TypeError("Artist names must be strings")
    object.__setattr__(result, "artists", values)


@dataclass(frozen=True, slots=True)
class TrackSearchResult:
    provider: Provider
    identity: ProviderIdentity | None
    title: str
    artists: tuple[str, ...] = ()
    album: str | None = None
    duration_ms: int | None = None
    artwork_url: str = ""
    isrc: str | None = None
    evidence: ProviderSearchEvidence = EMPTY_EVIDENCE
    kind: ClassVar[SearchKind] = SearchKind.TRACK

    def __post_init__(self):
        _entity(self, self.kind)
        _artists(self)
        if not isinstance(self.title, str) or self.album is not None and not isinstance(self.album, str):
            raise TypeError("Expected title/album strings")
        if self.isrc is not None and not isinstance(self.isrc, str):
            raise TypeError("ISRC must be a string or None")
        if self.duration_ms is not None and (type(self.duration_ms) is not int
                                             or not 0 < self.duration_ms <= 2**63 - 1):
            raise ValueError("duration_ms must be positive milliseconds or None")


@dataclass(frozen=True, slots=True)
class ArtistSearchResult:
    provider: Provider
    identity: ProviderIdentity | None
    name: str
    artwork_url: str = ""
    evidence: ProviderSearchEvidence = EMPTY_EVIDENCE
    kind: ClassVar[SearchKind] = SearchKind.ARTIST

    def __post_init__(self):
        _entity(self, self.kind)
        if not isinstance(self.name, str):
            raise TypeError("Artist name must be a string")


@dataclass(frozen=True, slots=True)
class AlbumSearchResult:
    provider: Provider
    identity: ProviderIdentity | None
    title: str
    artists: tuple[str, ...] = ()
    year: str = ""
    release_type: str = "Album"
    artwork_url: str = ""
    evidence: ProviderSearchEvidence = EMPTY_EVIDENCE
    kind: ClassVar[SearchKind] = SearchKind.ALBUM

    def __post_init__(self):
        _entity(self, self.kind)
        _artists(self)
        if any(not isinstance(value, str) for value in (self.title, self.year, self.release_type)):
            raise TypeError("Expected album display strings")


@dataclass(frozen=True, slots=True)
class PlaylistSearchResult:
    provider: Provider
    identity: ProviderIdentity | None
    title: str
    creator: str | None = None
    track_count: int | None = None
    year: str = ""
    artwork_url: str = ""
    evidence: ProviderSearchEvidence = EMPTY_EVIDENCE
    kind: ClassVar[SearchKind] = SearchKind.PLAYLIST

    def __post_init__(self):
        _entity(self, self.kind)
        if not isinstance(self.title, str) or not isinstance(self.year, str):
            raise TypeError("Expected playlist display strings")
        if self.creator is not None and not isinstance(self.creator, str):
            raise TypeError("Creator must be a string or None")
        if self.track_count is not None and (type(self.track_count) is not int or self.track_count < 0):
            raise ValueError("track_count must be a non-negative integer or None")


SearchResult: TypeAlias = TrackSearchResult | ArtistSearchResult | AlbumSearchResult | PlaylistSearchResult
_RESULT_TYPES = (TrackSearchResult, ArtistSearchResult, AlbumSearchResult, PlaylistSearchResult)


class SearchErrorCode(str, Enum):
    NETWORK = "network"
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    AUTHENTICATION = "authentication"
    UNAVAILABLE = "unavailable"
    INVALID_REQUEST = "invalid_request"
    INVALID_RESPONSE = "invalid_response"
    UNSUPPORTED_KIND = "unsupported_kind"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class SearchError:
    provider: Provider
    code: SearchErrorCode
    message: str

    def __post_init__(self):
        if not isinstance(self.provider, Provider) or not isinstance(self.code, SearchErrorCode):
            raise TypeError("Expected provider-scoped SearchErrorCode")
        if not isinstance(self.message, str) or not self.message:
            raise ValueError("Expected safe non-empty message")


@dataclass(frozen=True, slots=True)
class SearchResponse:
    provider: Provider
    request: SearchRequest
    results: tuple[SearchResult, ...] = ()
    error: SearchError | None = None
    warnings: tuple[SearchError, ...] = ()

    def __post_init__(self):
        if not isinstance(self.provider, Provider) or not isinstance(self.request, SearchRequest):
            raise TypeError("Expected provider and immutable request")
        values = tuple(self.results)
        if any(not isinstance(value, _RESULT_TYPES) or value.provider != self.provider for value in values):
            raise ValueError("Response results must belong to its provider")
        if self.request.kind != SearchKind.ALL and any(value.kind != self.request.kind for value in values):
            raise ValueError("Result kind must match requested kind")
        if len(values) > self.request.limit:
            raise ValueError("Response exceeds requested result limit")
        warnings = tuple(self.warnings)
        if any(not isinstance(value, SearchError) or value.provider != self.provider for value in warnings):
            raise ValueError("Warnings must belong to response provider")
        if self.error is not None and (not isinstance(self.error, SearchError)
                                      or self.error.provider != self.provider or values):
            raise ValueError("Failure must be provider-scoped with no results")
        object.__setattr__(self, "results", values)
        object.__setattr__(self, "warnings", warnings)


@runtime_checkable
class SearchProvider(Protocol):
    """Blocking operation, called in caller's worker; no thread-safety promise.

    supported_kinds refines SEARCH, it does not replace capability registry.
    A caller owns generations, late-response rejection and cancellation.
    """
    @property
    def provider(self) -> Provider: ...

    @property
    def supported_kinds(self) -> frozenset[SearchKind]: ...

    def search(self, request: SearchRequest) -> SearchResponse: ...
