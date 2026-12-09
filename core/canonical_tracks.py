"""Immutable musical snapshots, independent of transport, UI and persistence.

Equality compares the complete snapshot; entity identity is ``canonical_id``.
IDs are supplied by the caller. Only explicit persistent creation generates a
UUID, never a metadata adapter. Provider identities are exact opaque keys.
"""
from dataclasses import dataclass
from enum import Enum
import re
from uuid import UUID, uuid4
from core.recording_variants import RecordingVariantEvidence


class Provider(str, Enum):
    LOCAL = "local"
    YTMUSIC = "ytmusic"
    YOUTUBE = "youtube"
    SPOTIFY = "spotify"  # Reserved identity; no client or auth integration.


def new_canonical_id() -> str:
    return str(uuid4())


def normalize_isrc(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    compact = value.replace("-", "").replace(" ", "").strip().upper()
    return compact if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}", compact) else None


@dataclass(frozen=True, slots=True)
class ProviderIdentity:
    provider: Provider
    provider_id: str
    entity_type: str = "track"

    def __post_init__(self):
        object.__setattr__(self, "provider", Provider(self.provider))
        for name in ("provider_id", "entity_type"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
            object.__setattr__(self, name, value.strip())


@dataclass(frozen=True, slots=True)
class CanonicalTrack:
    canonical_id: str
    title: str
    artists: tuple[str, ...] = ()
    album: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    provider_identities: tuple[ProviderIdentity, ...] = ()
    variant_evidence: RecordingVariantEvidence = RecordingVariantEvidence()
    metadata_revision: int = 0

    def __post_init__(self):
        if not isinstance(self.variant_evidence, RecordingVariantEvidence):
            raise TypeError("Expected immutable recording variant evidence")
        if type(self.metadata_revision) is not int or self.metadata_revision < 0:
            raise ValueError("Invalid metadata revision")
        if not isinstance(self.canonical_id, str):
            raise ValueError("canonical_id must be a UUID string")
        object.__setattr__(self, "canonical_id", str(UUID(self.canonical_id)))
        if not isinstance(self.title, str):
            raise ValueError("title must be a string (empty means unknown)")
        if self.album is not None and not isinstance(self.album, str):
            raise ValueError("album must be a string or None")
        if self.duration_ms is not None and (
            type(self.duration_ms) is not int or not 0 < self.duration_ms <= 2**63 - 1
        ):
            raise ValueError("duration_ms must be a positive SQLite integer or None")
        if isinstance(self.artists, str):
            raise ValueError("artists must be a sequence of names, not display text")
        artists = tuple(self.artists)
        if any(not isinstance(name, str) or not name.strip() for name in artists):
            raise ValueError("artists must contain non-empty strings")
        object.__setattr__(self, "artists", artists)
        identities = tuple(self.provider_identities)
        if any(not isinstance(item, ProviderIdentity) or item.entity_type != "track" for item in identities):
            raise ValueError("CanonicalTrack accepts track ProviderIdentity objects only")
        if len(set(identities)) != len(identities):
            raise ValueError("Duplicate ProviderIdentity")
        # Identities are a set with a deterministic tuple representation.
        object.__setattr__(self, "provider_identities", tuple(sorted(
            identities, key=lambda item: (item.provider.value, item.entity_type, item.provider_id)
        )))
        object.__setattr__(self, "isrc", normalize_isrc(self.isrc))


def native_playback_identity(identity):
    """YT Music video ids use the existing exact YouTube playback path.

    This is a provider protocol alias, not a recording match or a cross-service
    search. Keep the original requested ProviderIdentity separately.
    """
    if identity.provider == Provider.YTMUSIC:
        return ProviderIdentity(Provider.YOUTUBE, identity.provider_id, identity.entity_type)
    return identity


def has_playback_association(track, identity):
    return (identity in track.provider_identities
            or any(native_playback_identity(known) == identity for known in track.provider_identities))
