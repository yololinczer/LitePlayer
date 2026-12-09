"""Opt-in structural source adapters; no API/DB/Qt imports or runtime hooks.

Local probe is bounded filesystem I/O and must run in a caller's worker.
Raw provider data must be trusted extraction output, not presentation strings.
"""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path

from core.canonical_tracks import Provider
from core.provider_trust import MetadataSource, SourceTrustInput


def _payload(value):
    if isinstance(value, Mapping):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    raise TypeError("Expected provider mapping or existing metadata dataclass")


def _bool(value):
    return value if type(value) is bool else None


def trust_input_from_ytmusic(value) -> SourceTrustInput:
    data = _payload(value)
    kind, video = data.get("resultType"), data.get("videoType")
    kind_ok = kind is None or kind in ("song", "video")
    catalog = kind == "song" or video == "MUSIC_VIDEO_TYPE_ATV"
    artist = video == "MUSIC_VIDEO_TYPE_OMV"
    community = video == "MUSIC_VIDEO_TYPE_UGC"
    bad_type = video is not None and video not in ("MUSIC_VIDEO_TYPE_ATV", "MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_UGC")
    conflict = (not kind_ok or bad_type or (kind == "song" and (artist or community))
                or (kind == "video" and video == "MUSIC_VIDEO_TYPE_ATV")
                or ("isAvailable" in data and data["isAvailable"] is not None and type(data["isAvailable"]) is not bool))
    return SourceTrustInput(Provider.YTMUSIC, is_catalog=True if catalog else None,
        is_official_artist=True if artist else None, is_community=True if community else None,
        is_available=_bool(data.get("isAvailable")), source_conflict=conflict)


def trust_input_from_youtube(value) -> SourceTrustInput:
    data = _payload(value)
    availability = data.get("availability")
    available = (True if availability in ("public", "unlisted") else
                 False if availability in ("private", "premium_only", "subscriber_only", "needs_auth") else None)
    # channel_is_verified is not a verified recording/artist relationship.
    # Title/channel text, descriptions and invented origin flags are ignored.
    return SourceTrustInput(Provider.YOUTUBE, is_available=available)


def trust_input_from_local(value, *, metadata_source=MetadataSource.UNKNOWN) -> SourceTrustInput:
    data = _payload(value)
    path = data.get("path") or data.get("file_path")
    exists, readable = None, None
    if isinstance(path, (str, Path)) and str(path):
        try:
            target = Path(path)
            exists = target.is_file()
            readable = False
            if exists:
                with target.open("rb") as stream:
                    readable = bool(stream.read(1))
        except (OSError, ValueError, RuntimeError):
            # Failed probe is not proof of origin; never leak path in evidence.
            exists, readable = False, False
    title = data.get("title")
    artist = data.get("artist")
    complete = (isinstance(title, str) and bool(title.strip()) and
        title.strip().casefold() not in ("unknown", "unknown title", "неизвестное название") and
        isinstance(artist, str) and bool(artist.strip()) and
        artist.strip().casefold() not in ("unknown", "unknown artist", "неизвестный исполнитель"))
    available = True if exists and readable else False if exists is False or readable is False else None
    return SourceTrustInput(Provider.LOCAL, is_available=available, local_exists=exists,
        local_readable=readable, metadata_source=metadata_source, metadata_complete=complete)


def trust_input_from_source(provider, value, **local_options) -> SourceTrustInput:
    """Unsupported/future provider boundary; no fabricated Spotify API parsing."""
    try:
        known = Provider(provider)
    except (TypeError, ValueError):
        return SourceTrustInput(None)
    if known == Provider.LOCAL:
        return trust_input_from_local(value, **local_options)
    if local_options:
        raise TypeError("Local probe options apply only to LOCAL")
    if known == Provider.YTMUSIC:
        return trust_input_from_ytmusic(value)
    if known == Provider.YOUTUBE:
        return trust_input_from_youtube(value)
    return SourceTrustInput(known)  # Reservation only; no provider-name trust.
