"""Read-only playback preparation; no matching, mapping writes or transport."""

from dataclasses import dataclass, field
from enum import Enum
import math
from pathlib import Path
import time
from urllib.parse import parse_qs, unquote, urlsplit

from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.playback_source_resolver import (
    PlaybackResolutionRequest,
    PlaybackSelection,
    SourceAvailability,
    prepare_playback_candidate,
    resolve_playback_source,
)
from core.provider_trust import TrustProfile, classify_source_trust
from core.source_trust_adapters import trust_input_from_source

CONTEXT_MAX_AGE = 300.0


@dataclass(frozen=True, slots=True)
class PlaybackSourceContext:
    identity: ProviderIdentity
    trust: TrustProfile
    availability: SourceAvailability
    observed_at: float = field(default_factory=time.monotonic)

    def __post_init__(self):
        if not isinstance(self.identity, ProviderIdentity) or not isinstance(
            self.trust, TrustProfile
        ):
            raise TypeError("Expected prepared identity/trust")
        if not isinstance(self.availability, SourceAvailability):
            raise TypeError("Expected SourceAvailability")
        if not isinstance(self.observed_at, (int, float)) or not math.isfinite(self.observed_at):
            raise ValueError("Expected finite observation time")


def source_context(identity, payload):
    """Run local adapter in worker; raw provider JSON never leaves this boundary."""
    value = trust_input_from_source(identity.provider, payload)
    available = (
        SourceAvailability.AVAILABLE
        if value.is_available is True
        else SourceAvailability.UNAVAILABLE
        if value.is_available is False
        else SourceAvailability.UNKNOWN
    )
    return PlaybackSourceContext(identity, classify_source_trust(value), available)


def live_ytmusic_context(payload):
    vid = payload.get("videoId")
    return (
        source_context(ProviderIdentity(Provider.YTMUSIC, vid), payload)
        if isinstance(vid, str) and vid
        else None
    )


def recover_identities(query, payload):
    """Worker-side recovery; ambiguous YouTube/YTMusic owners are not guessed."""
    context = payload.get("source_context")
    explicit = str(payload.get("track_id") or "")
    path = payload.get("file_path") or (explicit[6:] if explicit.startswith("local:") else "")
    video = (
        payload.get("video_id")
        or payload.get("videoId")
        or (explicit[8:] if explicit.startswith("youtube:") else "")
    )
    parts = urlsplit(query)
    if not path and (parts.scheme == "file" and parts.netloc in ("", "localhost")):
        path = unquote(parts.path)
    if not path and (
        Path(query).is_absolute()
        or (
            not parts.scheme
            and Path(query).suffix.lower()
            in {".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".opus", ".wma"}
        )
    ):
        path = query
    if path:
        from core.track_adapters import provider_identity_from_legacy

        identity = provider_identity_from_legacy({"file_path": path}, provider=Provider.LOCAL)
        return (identity,)
    if not video:
        host = (parts.hostname or "").lower()
        if host in ("youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com"):
            video = parse_qs(parts.query).get("v", [""])[0]
        elif host == "youtu.be":
            video = parts.path.strip("/")
    if isinstance(video, str) and video and not any(c in video for c in "/:"):
        identities = (
            ProviderIdentity(Provider.YOUTUBE, video),
            ProviderIdentity(Provider.YTMUSIC, video),
        )
        return (
            (context.identity,)
            if isinstance(context, PlaybackSourceContext) and context.identity in identities
            else identities
        )
    return ()


def lookup_canonical(db_path, identities):
    """Own readonly SQLite connection/transaction; never initialize the store."""
    import sqlite3

    conn = sqlite3.connect(
        Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05, isolation_level=None
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        owners = set()
        for identity in identities:
            row = conn.execute(
                "SELECT canonical_id FROM provider_identities WHERE provider=? AND entity_type=? AND provider_id=?",
                (identity.provider.value, identity.entity_type, identity.provider_id),
            ).fetchone()
            if row:
                owners.add(row[0])
        if len(owners) != 1:
            return None  # Missing or ambiguous origin remains legacy.
        # Class methods are snapshot readers; constructor/schema writer is not called.
        from core.canonical_store import CanonicalTrackStore

        return CanonicalTrackStore._get(conn, next(iter(owners)))
    finally:
        conn.close()


class PreparationCode(str, Enum):
    CANONICAL = "canonical"
    NO_CONTEXT = "no_context"
    LOOKUP_FAILED = "lookup_failed"
    BUILD_FAILED = "build_failed"


@dataclass(frozen=True, slots=True)
class PreparedPlayback:
    track: CanonicalTrack | None
    selection: PlaybackSelection | None
    code: PreparationCode
    build_us: float = 0.0
    resolver_us: float = 0.0


def build_candidates(track, contexts=(), *, local_probe=None):
    """Request-scoped local snapshots only; never network-probe remote sources."""
    by_identity = {
        context.identity: context
        for context in contexts
        if isinstance(context, PlaybackSourceContext)
    }
    probe = source_context if local_probe is None else local_probe
    candidates = []
    now = time.monotonic()
    for identity in track.provider_identities:
        if identity.provider == Provider.LOCAL:
            try:
                context = probe(identity, {"file_path": identity.provider_id})
            except (OSError, ValueError, RuntimeError):
                context = source_context(identity, {})
                context = PlaybackSourceContext(
                    identity, context.trust, SourceAvailability.UNAVAILABLE
                )
        else:
            context = by_identity.get(identity) or source_context(identity, {})
        availability = (
            context.availability
            if now - context.observed_at <= CONTEXT_MAX_AGE
            else SourceAvailability.UNKNOWN
        )
        candidates.append(
            prepare_playback_candidate(
                canonical_id=track.canonical_id,
                identity=identity,
                trust=context.trust,
                availability=availability,
            )
        )
    return tuple(candidates)


def prepare_request(db_path, query, payload, *, lookup=lookup_canonical, local_probe=None):
    try:
        identities = recover_identities(query, payload)
        if not identities:
            return PreparedPlayback(None, None, PreparationCode.NO_CONTEXT)
        track = lookup(db_path, identities)
    except Exception:
        # Optional lookup failure must not break the intact original request.
        # Exception messages may contain paths/credentials; none are published.
        return PreparedPlayback(None, None, PreparationCode.LOOKUP_FAILED)
    if track is None:
        return PreparedPlayback(None, None, PreparationCode.NO_CONTEXT)
    start = time.perf_counter_ns()
    try:
        context = payload.get("source_context")
        candidates = build_candidates(
            track, (context,) if context is not None else (), local_probe=local_probe
        )
        built = time.perf_counter_ns()
        selection = resolve_playback_source(PlaybackResolutionRequest(track, candidates))
        preferred = payload.get('selected_source_identity')
        if (payload.get('queue_entry_id') and isinstance(preferred, ProviderIdentity)
                and preferred in track.provider_identities):
            from core.playback_source_resolver import PlaybackEligibility, PlaybackSelection, ResolutionReason
            from dataclasses import replace
            accepted = next((c for c in selection.ranked if c.identity == preferred
                             and c.eligibility != PlaybackEligibility.INELIGIBLE), None)
            if accepted is not None:
                order = (accepted,) + tuple(c for c in selection.ranked if c != accepted)
                ranked = tuple(replace(c, position=i, reasons=tuple(r for r in c.reasons
                    if r not in (ResolutionReason.SELECTED, ResolutionReason.LOWER_PRIORITY))
                    + ((ResolutionReason.SELECTED,) if i == 0 else
                       (ResolutionReason.LOWER_PRIORITY,) if c.eligibility != PlaybackEligibility.INELIGIBLE else ()))
                    for i, c in enumerate(order))
                selection = PlaybackSelection(ranked[0], ranked)
    except Exception:
        # Canonical found: never bypass source policy via the legacy path.
        return PreparedPlayback(track, None, PreparationCode.BUILD_FAILED)
    return PreparedPlayback(
        track,
        selection,
        PreparationCode.CANONICAL,
        (built - start) / 1000,
        (time.perf_counter_ns() - built) / 1000,
    )


def transport_query(identity):
    """Translate only supported current transport domains, never search by ID."""
    if identity.provider == Provider.LOCAL:
        return identity.provider_id
    if identity.provider in (Provider.YTMUSIC, Provider.YOUTUBE):
        from urllib.parse import urlencode

        return "https://www.youtube.com/watch?" + urlencode({"v": identity.provider_id})
    raise ValueError("No current transport for this identity")
