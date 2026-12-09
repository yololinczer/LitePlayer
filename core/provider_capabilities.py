"""Static, opt-in operations implemented by current music integrations.

Support describes integration functionality, never source trust, session
readiness, enabled state or current availability. No clients or I/O here.
"""
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from core.canonical_tracks import Provider

CAPABILITY_SCHEMA_VERSION = 1


class ProviderCapability(str, Enum):
    SEARCH = "search"
    METADATA = "metadata"
    PLAYBACK = "playback"
    LIBRARY_READ = "library_read"
    PLAYLIST_READ = "playlist_read"
    PLAYLIST_WRITE = "playlist_write"


class CapabilitySupport(str, Enum):
    SUPPORTED = "supported"
    CONDITIONAL = "conditional"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CapabilityDescriptor:
    capability: ProviderCapability
    support: CapabilitySupport

    def __post_init__(self):
        if not isinstance(self.capability, ProviderCapability):
            raise TypeError("Expected ProviderCapability")
        if not isinstance(self.support, CapabilitySupport):
            raise TypeError("Expected CapabilitySupport")


_CAPABILITY_INDEX = MappingProxyType({item: index for index, item in enumerate(ProviderCapability)})


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    provider: Provider | None
    capabilities: tuple[CapabilityDescriptor, ...]

    def __post_init__(self):
        if self.provider is not None and not isinstance(self.provider, Provider):
            raise TypeError("Expected Provider or None unknown-provider boundary")
        entries = tuple(self.capabilities)
        if any(not isinstance(item, CapabilityDescriptor) for item in entries):
            raise TypeError("Expected immutable CapabilityDescriptor entries")
        if tuple(item.capability for item in entries) != tuple(ProviderCapability):
            raise ValueError("Capabilities must be exhaustive in enum declaration order")
        object.__setattr__(self, "capabilities", entries)

    def support_for(self, capability: ProviderCapability) -> CapabilitySupport:
        """Return an explicit state; CONDITIONAL must never become implicit True."""
        if not isinstance(capability, ProviderCapability):
            raise TypeError("Expected ProviderCapability")
        return self.capabilities[_CAPABILITY_INDEX[capability]].support


def _profile(provider, *supported, default=CapabilitySupport.UNSUPPORTED):
    return ProviderCapabilities(provider, tuple(
        CapabilityDescriptor(item, CapabilitySupport.SUPPORTED if item in supported else default)
        for item in ProviderCapability
    ))


_PROFILES = (
    # SEARCH is LibraryService/LibraryStore querying, not just UI filtering.
    # Saved LitePlayer playlists are application collections, not LOCAL-owned.
    _profile(Provider.LOCAL, ProviderCapability.SEARCH, ProviderCapability.METADATA,
             ProviderCapability.PLAYBACK, ProviderCapability.LIBRARY_READ),
    # videoId playback and public playlist reading share the yt-dlp transport.
    # No authenticated account-library or remote playlist-write integration.
    _profile(Provider.YTMUSIC, ProviderCapability.SEARCH, ProviderCapability.METADATA,
             ProviderCapability.PLAYBACK, ProviderCapability.PLAYLIST_READ),
    # Internal ytsearch during resolution is not a production candidate-search
    # operation. The old extract_artist_tracks helper has no production caller.
    _profile(Provider.YOUTUBE, ProviderCapability.METADATA, ProviderCapability.PLAYBACK,
             ProviderCapability.PLAYLIST_READ),
    _profile(Provider.SPOTIFY, default=CapabilitySupport.UNKNOWN),
)
_REGISTRY = MappingProxyType({profile.provider: profile for profile in _PROFILES})
_UNKNOWN = _profile(None, default=CapabilitySupport.UNKNOWN)


def get_provider_capabilities(provider: Provider | str) -> ProviderCapabilities:
    """Safe deserialization boundary for unsupported/future provider values.

    A known enum with a missing registry entry raises rather than pretending
    that its capabilities were audited. No runtime registration is supported.
    """
    try:
        known = Provider(provider)
    except (TypeError, ValueError):
        return _UNKNOWN
    return _REGISTRY[known]


def iter_provider_capabilities() -> tuple[ProviderCapabilities, ...]:
    """Return immutable descriptors in provider enum declaration order."""
    return _PROFILES
