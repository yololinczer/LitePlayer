"""Opt-in conversion of existing payloads. Never mutate UI, queue or cache.

The caller supplies an existing canonical UUID for temporary snapshots. Use
CanonicalTrackStore.get_or_create_from_legacy for persistent exact-key reuse.
No title/artist matching, artist-string splitting or provider calls occur here.
"""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
import math
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from utils.track_identity import track_id
from core.recording_variants import RecordingVariantEvidence


def _payload(track) -> dict:
    if isinstance(track, Mapping):
        return dict(track)
    if is_dataclass(track) and not isinstance(track, type):
        return {field.name: getattr(track, field.name) for field in fields(track)}
    raise TypeError("Expected a legacy mapping or track dataclass")


def provider_identity_from_legacy(track, *, provider: Provider | None = None) -> ProviderIdentity:
    data = _payload(track)
    kind = str(data.get("resultType") or data.get("type") or data.get("category") or "").lower()
    if kind and kind not in {"track", "song", "songs", "video"}:
        raise ValueError("Album/artist/playlist payload is not a track")
    if data.get("is_artist"):
        raise ValueError("Artist payload is not a track")
    if provider is not None:
        provider = Provider(provider)
    source_id = str(data.get("track_id") or "")
    path = data.get("file_path") or data.get("path")
    if not path and source_id.startswith("local:"):
        path = source_id[len("local:"):]
    if not path and provider == Provider.LOCAL:
        path = data.get("stream_url") or data.get("url") or data.get("query")
    if not path and provider is None:
        try:
            source = track_id(data)
        except ValueError:
            source = ""
        if source.startswith("local:"):
            path = source[len("local:"):]
    if path:
        if provider not in (None, Provider.LOCAL):
            raise ValueError("Local path conflicts with requested provider")
        parts = urlsplit(str(path))
        if parts.scheme == "file":
            if parts.netloc not in ("", "localhost"):
                raise ValueError("Remote file URI is not a local identity")
            path = unquote(parts.path)
        elif str(path).startswith(("http://", "https://")):
            raise ValueError("Local identity requires a file path")
        normalized = os.path.normcase(str(Path(path).expanduser().resolve()))
        return ProviderIdentity(Provider.LOCAL, normalized)
    if provider not in (Provider.YTMUSIC, Provider.YOUTUBE):
        raise ValueError("Ambiguous legacy remote track: specify ytmusic or youtube")
    video_id = data.get("video_id") or data.get("videoId")
    if not video_id:
        # Existing source helper handles stable watch URLs, never use signed audio URLs.
        source = track_id(data)
        if source.startswith("youtube:"):
            video_id = source[len("youtube:"):]
    if not isinstance(video_id, str) or not video_id.strip() or ":" in video_id or "/" in video_id:
        raise ValueError("Remote track requires a native video ID, not a browse ID/URL/query")
    return ProviderIdentity(provider, video_id)


def _duration_ms(data):
    value = data.get("duration_ms")
    factor = 1
    if value is None:
        value = data.get("duration_s", data.get("duration_seconds", data.get("duration")))
        factor = 1000
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, str) and ":" in value:
            seconds = 0.0
            for part in value.split(":"):
                seconds = seconds * 60 + float(part)
            value, factor = seconds, 1000
        number = float(value) * factor
        return int(number) if math.isfinite(number) and 1 <= number <= 2**63 - 1 else None
    except (ValueError, TypeError, OverflowError):
        return None


def canonical_from_legacy_track(track, *, canonical_id: str, provider: Provider | None = None) -> CanonicalTrack:
    data = _payload(track)
    identity = provider_identity_from_legacy(data, provider=provider)
    raw_artists = data.get("artists")
    if raw_artists is None:
        raw_artists = (data.get("artist") or data.get("uploader") or "",)
    elif isinstance(raw_artists, str):
        raw_artists = (raw_artists,)
    elif not isinstance(raw_artists, (list, tuple)):
        raw_artists = (raw_artists,) if isinstance(raw_artists, Mapping) else ()
    artists = []
    for value in raw_artists:
        name = value.get("name") if isinstance(value, Mapping) else value
        if isinstance(name, str) and name.strip():
            # Presentation sentinels aren't actual artist identity metadata.
            if name.strip().casefold() not in {"unknown artist", "неизвестный исполнитель"}:
                artists.append(name.strip())
    album = data.get("album")
    if isinstance(album, Mapping):
        album = album.get("name")
    return CanonicalTrack(
        canonical_id=canonical_id, title=str(data.get("title") or ""), artists=tuple(artists),
        album=str(album) if album else None, duration_ms=_duration_ms(data),
        isrc=data.get("isrc"), provider_identities=(identity,),
        variant_evidence=RecordingVariantEvidence.from_provider(
            data.get("is_explicit", data.get("isExplicit")), identity.provider.value, identity.provider_id),
    )


def canonical_from_local_track(track, *, canonical_id: str) -> CanonicalTrack:
    return canonical_from_legacy_track(track, canonical_id=canonical_id, provider=Provider.LOCAL)


def canonical_from_ytmusic_track(track, *, canonical_id: str) -> CanonicalTrack:
    return canonical_from_legacy_track(track, canonical_id=canonical_id, provider=Provider.YTMUSIC)


def legacy_track_from_canonical(track: CanonicalTrack, *, identity: ProviderIdentity) -> dict:
    """Return core legacy fields for an explicitly chosen source, not raw payload.

    Artwork/availability/HTTP headers stay in their existing source context.
    Spotify is identity-only in this phase and cannot produce a playback dict.
    """
    if identity not in track.provider_identities:
        raise ValueError("Identity is not attached to this canonical track")
    if identity.provider == Provider.SPOTIFY:
        raise ValueError("Spotify playback adaptation is outside Phase 13.1")
    local = identity.provider == Provider.LOCAL
    path = identity.provider_id if local else ""
    video_id = "" if local else identity.provider_id
    source = path if local else "https://www.youtube.com/watch?v=" + video_id
    return {
        "canonical_id": track.canonical_id, "title": track.title, "artists": list(track.artists),
        "artist": ", ".join(track.artists), "album": track.album or "",
        "duration_ms": track.duration_ms or 0, "duration_s": (track.duration_ms or 0) / 1000,
        "isrc": track.isrc, "source": identity.provider.value,
        "track_id": ("local:" + path) if local else ("youtube:" + video_id),
        "video_id": video_id, "file_path": path, "stream_url": source, "query": source,
    }
