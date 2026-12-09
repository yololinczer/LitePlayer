"""Allowlisted durable intent. Transport URLs/headers are never session authority."""
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from core.canonical_tracks import Provider, ProviderIdentity


@dataclass(frozen=True, slots=True)
class StablePersistentSource:
    kind: str
    value: str

    def __post_init__(self):
        if self.kind not in ('local', 'provider', 'query', 'stable_direct') or not isinstance(self.value, str) or not self.value:
            raise ValueError('InvalidPersistentSource')
        if self.kind == 'local' and not Path(self.value).is_absolute():
            raise ValueError('PersistentLocalPathMustBeAbsolute')
        if self.kind == 'provider' and (not self.value.startswith('youtube:')
                or not self.value[8:] or any(c in self.value[8:] for c in '/:?#')):
            raise ValueError('InvalidStableProviderSource')
        if self.kind == 'query' and ('://' in self.value or self.value.startswith('url:')):
            raise ValueError('TransportIsNotSearchIntent')
        if self.kind == 'stable_direct':
            parts = urlsplit(self.value)
            if (parts.scheme not in ('http', 'https') or not parts.hostname
                    or parts.username or parts.password or parts.query or parts.fragment):
                raise ValueError('DirectSourceRequiresCredentialFreeStableAuthority')

    @classmethod
    def stable_direct(cls, url):
        """Explicit caller assertion, never inferred from an arbitrary transport URL."""
        return cls('stable_direct', url)

    def playable(self):
        if self.kind == 'provider':
            return 'https://www.youtube.com/watch?v=' + self.value[8:]
        return self.value


def identity_dict(value):
    if value is None:
        return None
    if not isinstance(value, ProviderIdentity):
        raise TypeError('Expected exact provider identity')
    if value.provider == Provider.LOCAL and not Path(value.provider_id).is_absolute():
        raise ValueError('LocalIdentityRequiresAbsolutePath')
    # Remote provider identity is opaque, but must not smuggle a transport URL.
    if value.provider != Provider.LOCAL and any(c in value.provider_id for c in '/:?#'):
        raise ValueError('TransportIsNotProviderIdentity')
    return dict(provider=value.provider.value, provider_id=value.provider_id,
                entity_type=value.entity_type)


def decode_identity(value):
    if value is None:
        return None
    result = ProviderIdentity(**value)
    identity_dict(result)
    return result


def canonical_uuid(value):
    if not value:
        return None
    return str(UUID(value))


def persistent_source(data):
    explicit = data.get('persistent_source')
    if isinstance(explicit, dict):
        explicit = StablePersistentSource(**explicit)
    if isinstance(explicit, StablePersistentSource):
        return explicit
    original = data.get('original_source_identity')
    if isinstance(original, dict):
        original = decode_identity(original)
    if isinstance(original, ProviderIdentity):
        if original.provider == Provider.LOCAL:
            return StablePersistentSource('local', original.provider_id)
        if original.provider in (Provider.YOUTUBE, Provider.YTMUSIC):
            return StablePersistentSource('provider', 'youtube:' + original.provider_id)
    from utils.track_identity import track_id
    try:
        key = track_id(data)
    except (ValueError, TypeError):
        return None
    if key.startswith('local:'):
        return StablePersistentSource('local', key[6:])
    if key.startswith('youtube:'):
        return StablePersistentSource('provider', key)
    if key.startswith('query:'):
        return StablePersistentSource('query', key[6:])
    # Generic HTTP is volatile unless explicitly asserted stable. No token-name
    # blacklist can establish persistence authority for future CDN URL forms.
    return None


def durable_track_data(data):
    """Projection shared by queue and collections; unknown fields are excluded."""
    if not any(data.get(k) for k in ('track_id', 'video_id', 'videoId', 'stream_url',
                                    'url', 'query', 'webpage_url', 'file_path', 'queue_entry_id')):
        raise ValueError('MissingDurableSourceIntent')
    allowed = ('title', 'artist', 'album', 'thumbnail', 'cover_url', 'duration',
               'duration_s', 'artist_browse_id', 'album_browse_id', 'queue_entry_id')
    result = {k: data[k] for k in allowed if k in data}
    result['canonical_id'] = canonical_uuid(data.get('canonical_id'))
    for name in ('original_source_identity', 'selected_source_identity'):
        value = data.get(name)
        result[name] = identity_dict(decode_identity(value) if isinstance(value, dict) else value)
    result['metadata_authority'] = data.get('metadata_authority', 'original_selection')
    if result['metadata_authority'] not in ('original_selection', 'canonical', 'user'):
        raise ValueError('InvalidMetadataAuthority')
    source = persistent_source(data)
    if source is None:
        raw = str(data.get('track_id') or data.get('stream_url') or data.get('url')
                  or data.get('video_id') or data.get('videoId') or data.get('webpage_url')
                  or data.get('file_path') or data.get('query') or data.get('queue_entry_id') or '')
        key = raw if raw.startswith('unresolved:') else 'unresolved:' + hashlib.sha256(raw.encode()).hexdigest()
        result.update(track_id=key, stream_url='', query='', webpage_url='', video_id='',
                      persistent_source=None, requires_resolution=True)
    else:
        key = (source.value if source.kind == 'provider' else
               'local:' + source.value if source.kind == 'local' else
               'query:' + source.value if source.kind == 'query' else 'url:' + source.value)
        playable = source.playable()
        result.update(track_id=key, stream_url=playable, query=playable,
                      webpage_url=playable if source.kind == 'provider' else '',
                      video_id=source.value[8:] if source.kind == 'provider' else '',
                      persistent_source=asdict(source), requires_resolution=False)
    return result


def safe_recovery_snapshot(raw):
    """Damaged-session backup must not become a second credential store."""
    try:
        data = json.loads(raw)
        items = data.get('items', [])
        if not isinstance(items, list):
            raise ValueError('InvalidRows')
        rows = []
        for row in items:
            try:
                if isinstance(row, dict):
                    rows.append(durable_track_data(row))
            except (TypeError, ValueError):
                continue
        return json.dumps(dict(version=2, items=rows, recovery=True), ensure_ascii=False)
    except (ValueError, TypeError, AttributeError):
        return json.dumps(dict(diagnostic='UnparseableQueueSnapshot',
                               sha256=hashlib.sha256(raw.encode()).hexdigest()))
