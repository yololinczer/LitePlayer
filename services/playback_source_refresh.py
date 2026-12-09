"""Same-representation renewal adapter for the selected playback source.

Mapped-source ranking stays in core.playback_source_resolver. Provider work uses
its selected ProviderIdentity on the existing preparation pool; no discovery,
Source Shift, GUI callbacks or persistent transport credentials are added.
"""
from dataclasses import dataclass, field
from enum import Enum
from core.canonical_tracks import ProviderIdentity
from core.playback_source_resolver import PlaybackSelection

# Playback transport renewal is deliberately separate from mapped-source ranking.
# This identity is prepared from the selected ProviderIdentity and immutable
# provider representation; URLs and headers are transient resolver results only.
@dataclass(frozen=True, slots=True)
class LogicalPlaybackSource:
    identity: ProviderIdentity = field(repr=False)
    representation: str = field(repr=False)
    characteristics: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    def __post_init__(self):
        if not isinstance(self.identity, ProviderIdentity) or self.identity.entity_type != 'track':
            raise ValueError('InvalidLogicalPlaybackSource')
        if len(self.identity.provider_id) > 4096:
            raise ValueError('InvalidLogicalPlaybackSource')
        if not isinstance(self.representation, str) or not 0 < len(self.representation) <= 256:
            raise ValueError('InvalidRepresentation')
        values = tuple(sorted(self.characteristics))
        if len(values) > 16 or len({k for k, _ in values}) != len(values):
            raise ValueError('InvalidPlaybackCharacteristics')
        if any(not isinstance(k, str) or not isinstance(v, str) or not 0 < len(k) <= 64 or len(v) > 256 for k, v in values):
            raise ValueError('InvalidPlaybackCharacteristics')
        object.__setattr__(self, 'characteristics', values)

    @classmethod
    def from_selection(cls, selection, representation, characteristics=()):
        if not isinstance(selection, PlaybackSelection) or selection.selected is None:
            raise ValueError('NoSelectedPlaybackSource')
        return cls(selection.selected.identity, representation, characteristics)

    @property
    def key(self):
        import hashlib
        import json
        payload = [self.identity.provider.value, self.identity.entity_type,
                   self.identity.provider_id, self.representation, self.characteristics]
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()).digest()


class SourceRefreshCode(str, Enum):
    AUTHORIZATION = 'Authorization'
    PROVIDER_UNAVAILABLE = 'ProviderUnavailable'
    NO_SOURCE = 'NoSource'
    SAME_SOURCE_UNAVAILABLE = 'SameSourceUnavailable'
    MALFORMED_CANDIDATE = 'MalformedCandidate'
    TIMEOUT = 'Timeout'
    CANCELLED = 'Cancelled'
    SOURCE_MISMATCH = 'SourceMismatch'
    REPRESENTATION_MISMATCH = 'RepresentationMismatch'


class SourceRefreshError(Exception):
    def __init__(self, code):
        if not isinstance(code, SourceRefreshCode):
            raise TypeError('InvalidRefreshCode')
        self.code = code
        super().__init__(code.value)


@dataclass(frozen=True, slots=True)
class RefreshedPlaybackSource:
    source: LogicalPlaybackSource
    url: str = field(repr=False)
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    expires_at: float | None = None

    def __post_init__(self):
        from urllib.parse import urlsplit
        import math
        if not isinstance(self.source, LogicalPlaybackSource) or not isinstance(self.url, str) or len(self.url) > 16384:
            raise SourceRefreshError(SourceRefreshCode.MALFORMED_CANDIDATE)
        try:
            parsed = getattr(urlsplit, '__wrapped__', urlsplit)(self.url)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                raise ValueError
            _ = parsed.port
        except ValueError:
            raise SourceRefreshError(SourceRefreshCode.MALFORMED_CANDIDATE) from None
        headers = tuple(self.headers)
        if len(headers) > 64 or any(not isinstance(k, str) or not isinstance(v, str) or '\r' in k+v or '\n' in k+v for k, v in headers):
            raise SourceRefreshError(SourceRefreshCode.MALFORMED_CANDIDATE)
        if sum(len(k)+len(v) for k, v in headers) > 16384:
            raise SourceRefreshError(SourceRefreshCode.MALFORMED_CANDIDATE)
        if self.expires_at is not None and (type(self.expires_at) not in (int, float) or not math.isfinite(self.expires_at)):
            raise SourceRefreshError(SourceRefreshCode.MALFORMED_CANDIDATE)
        object.__setattr__(self, 'headers', headers)


def refresh_playback_source(source, reason, resolver, *, cancelled, deadline):
    """Run on the existing resolver pool, never a GUI/native actor.

    Resolver must renew this exact selected representation and honor the supplied
    cancellation/deadline. This adds no provider discovery or Source Shift.
    Provider exceptions are converted to safe codes without retaining their text.
    """
    import time
    if not isinstance(source, LogicalPlaybackSource) or reason not in ('Unauthorized', 'Forbidden', 'UrlExpired'):
        raise SourceRefreshError(SourceRefreshCode.MALFORMED_CANDIDATE)
    if cancelled.is_set():
        raise SourceRefreshError(SourceRefreshCode.CANCELLED)
    try:
        candidate = resolver(source, reason, cancelled=cancelled, deadline=deadline)
    except SourceRefreshError:
        raise
    except Exception:
        raise SourceRefreshError(SourceRefreshCode.PROVIDER_UNAVAILABLE) from None
    if cancelled.is_set():
        raise SourceRefreshError(SourceRefreshCode.CANCELLED)
    if time.monotonic() >= deadline:
        raise SourceRefreshError(SourceRefreshCode.TIMEOUT)
    if candidate is None:
        raise SourceRefreshError(SourceRefreshCode.NO_SOURCE)
    if not isinstance(candidate, RefreshedPlaybackSource):
        raise SourceRefreshError(SourceRefreshCode.MALFORMED_CANDIDATE)
    if candidate.source.identity != source.identity:
        raise SourceRefreshError(SourceRefreshCode.SOURCE_MISMATCH)
    if candidate.source != source:
        raise SourceRefreshError(SourceRefreshCode.REPRESENTATION_MISMATCH)
    return candidate
