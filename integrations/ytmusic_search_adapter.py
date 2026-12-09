"""Existing three-call YT Music search, exposed as provider-neutral candidates.

No client exists before search(). A fresh default client belongs to that call,
just as in the legacy helper. An injected factory controls its own ownership.
No scheduling, matching, persistence, new HTTP requests or playback decisions.
"""
import logging
import re
from collections.abc import Callable

from core.canonical_tracks import Provider, ProviderIdentity
from core.search_contracts import (
    AlbumSearchResult, ArtistSearchResult, PlaylistSearchResult,
    ProviderSearchEvidence, SearchError, SearchErrorCode, SearchKind,
    SearchRequest, SearchResponse, TrackSearchResult,
)

logger = logging.getLogger(__name__)


def _new_client():
    from ytmusicapi import YTMusic
    return YTMusic()


def _identity(value, kind):
    value = str(value or "")
    if not value.strip():
        return None  # Existing artist/album rows remain displayable, ephemeral.
    if value.lower().startswith(('http://', 'https://')):
        raise ValueError("Native ID required")
    return ProviderIdentity(Provider.YTMUSIC, value, kind.value)


def _thumbnail(item):
    values = item.get('thumbnails') or []
    try:
        return str((values[-1] or {}).get('url', '') or '') if values else ''
    except (IndexError, KeyError, TypeError, AttributeError):
        return ''


def _artists(item):
    values = []
    for raw in item.get('artists') or []:
        name = raw.get('name') if isinstance(raw, dict) else raw
        if name:
            values.append(str(name))
    return tuple(values)


def _evidence(item, **extra):
    entries = []
    for key in ('resultType', 'videoType', 'isAvailable'):
        if key in item:
            value = item[key]
            # Preserve invalid structural types as an explicit invalid scalar,
            # keeping the unchanged trust adapter's conflict/unknown behavior.
            if type(value) not in (str, int, float, bool, type(None)):
                value = '<invalid>'
            entries.append((key, value))
    entries.extend(extra.items())
    return ProviderSearchEvidence(tuple(entries))


def convert_ytmusic_results(raw_mixed, raw_artists=(), raw_albums=()):
    """Primitive conversion only; preserve existing order and exact-ID dedup."""
    out = []
    seen_artists, seen_albums, seen_songs = set(), set(), set()
    for item in raw_mixed:
        if not isinstance(item, dict):
            continue
        kind = str(item.get('resultType') or '').lower()
        try:
            if kind in ('song', 'video'):
                video = str(item.get('videoId') or '')
                if not video or video in seen_songs:
                    continue
                seen_songs.add(video)
                identity = _identity(video, SearchKind.TRACK)
                if identity is None:
                    continue
                try:
                    seconds = int(item.get('duration_seconds', 0) or 0)
                except (ValueError, TypeError, OverflowError):
                    seconds = 0
                album = item.get('album')
                album = str(album.get('name') or '') if isinstance(album, dict) else ''
                # Only anomalous display values need an opaque compatibility hint.
                value = item.get('isExplicit')
                extra = {'isExplicit': value if type(value) is bool else None}
                if seconds < 0:
                    extra['legacy_duration'] = f'{seconds // 60}:{seconds % 60:02d}'
                if video != identity.provider_id:
                    extra['legacy_id'] = video
                out.append(TrackSearchResult(Provider.YTMUSIC, identity,
                    str(item.get('title') or ''), _artists(item), album,
                    seconds * 1000 if seconds > 0 else None, _thumbnail(item),
                    evidence=_evidence(item, **extra)))
            elif kind == 'artist':
                key = str(item.get('browseId') or '')
                if key and key in seen_artists:
                    continue
                seen_artists.add(key)
                out.append(ArtistSearchResult(Provider.YTMUSIC,
                    _identity(key, SearchKind.ARTIST), str(item.get('name') or ''), _thumbnail(item),
                    evidence=_legacy_id_evidence(key)))
            elif kind in ('album', 'single', 'playlist'):
                key = str(item.get('browseId') or '')
                if key and key in seen_albums:
                    continue
                seen_albums.add(key)
                out.append(_album(item, kind))
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            logger.debug('Skipping malformed search row (%s)', type(exc).__name__)
    for item in raw_artists:
        if not isinstance(item, dict):
            continue
        if (item.get('resultType') and item['resultType'] != 'artist') or not item.get('name'):
            continue
        key = str(item.get('browseId') or '')
        if key and key in seen_artists:
            continue
        seen_artists.add(key)
        try:
            out.append(ArtistSearchResult(Provider.YTMUSIC,
                _identity(key, SearchKind.ARTIST), str(item.get('name') or ''), _thumbnail(item),
                    evidence=_legacy_id_evidence(key)))
        except (ValueError, TypeError, AttributeError) as exc:
            logger.debug('Skipping malformed artist (%s)', type(exc).__name__)
    for item in raw_albums:
        if not isinstance(item, dict):
            continue
        if (item.get('resultType') and item['resultType'] not in ('album', 'single')) or not item.get('title'):
            continue
        key = str(item.get('browseId') or '')
        if key and key in seen_albums:
            continue
        seen_albums.add(key)
        try:
            out.append(_album(item, str(item.get('resultType') or 'album').lower()))
        except (ValueError, TypeError, AttributeError) as exc:
            logger.debug('Skipping malformed album (%s)', type(exc).__name__)
    return tuple(out)


def _legacy_id_evidence(key):
    return ProviderSearchEvidence((('legacy_id', key),)) if key.strip() != key else ProviderSearchEvidence()


def _album(item, kind):
    title, year, art = str(item.get('title') or ''), str(item.get('year') or ''), _thumbnail(item)
    key = str(item.get('browseId') or '')
    entity = SearchKind.PLAYLIST if kind == 'playlist' else SearchKind.ALBUM
    identity, evidence = _identity(key, entity), _legacy_id_evidence(key)
    if entity == SearchKind.PLAYLIST:
        return PlaylistSearchResult(Provider.YTMUSIC, identity, title, year=year,
                                    artwork_url=art, evidence=evidence)
    return AlbumSearchResult(Provider.YTMUSIC, identity, title, _artists(item), year=year,
                             release_type=kind.capitalize(), artwork_url=art, evidence=evidence)


def _error(exc):
    """Known structured status/type only; never publish raw exception payload."""
    code = SearchErrorCode.UNKNOWN
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None)
    # Installed ytmusicapi exposes HTTP errors only in this fixed prefix.
    if status is None and type(exc).__module__.startswith('ytmusicapi'):
        match = re.match(r'^Server returned HTTP (\d{3}):', str(exc))
        status = int(match[1]) if match else None
    names = {base.__name__ for base in type(exc).__mro__}
    if status in (401, 403):
        code = SearchErrorCode.AUTHENTICATION
    elif status == 429:
        code = SearchErrorCode.RATE_LIMIT
    elif isinstance(status, int) and status >= 500:
        code = SearchErrorCode.UNAVAILABLE
    elif names & {'Timeout', 'ReadTimeout', 'ConnectTimeout', 'TimeoutError'}:
        code = SearchErrorCode.TIMEOUT
    elif names & {'ConnectionError', 'SSLError', 'OSError'}:
        code = SearchErrorCode.NETWORK
    elif isinstance(exc, ValueError):
        code = SearchErrorCode.INVALID_RESPONSE
    elif 'YTMusicUserError' in names:
        code = SearchErrorCode.INVALID_REQUEST
    elif 'YTMusicServerError' in names:
        code = SearchErrorCode.UNAVAILABLE
    return SearchError(Provider.YTMUSIC, code, 'Сервис поиска недоступен (' + code.value + ')')


class YTMusicSearchProvider:
    provider = Provider.YTMUSIC
    supported_kinds = frozenset(SearchKind)
    __slots__ = ('_client_factory',)

    def __init__(self, client_factory: Callable | None = None):
        self._client_factory = client_factory if client_factory is not None else _new_client

    def search(self, request: SearchRequest) -> SearchResponse:
        if not isinstance(request, SearchRequest):
            raise TypeError('Expected SearchRequest')
        if request.kind not in self.supported_kinds:
            return SearchResponse(self.provider, request, error=SearchError(
                self.provider, SearchErrorCode.UNSUPPORTED_KIND, 'Категория поиска не поддерживается'))
        query = ' '.join(request.query.split())
        if not query:
            return SearchResponse(self.provider, request)
        try:
            client = self._client_factory()
        except Exception as exc:
            logger.debug('Search client initialization failed (%s)', type(exc).__name__)
            return SearchResponse(self.provider, request, error=_error(exc))
        groups, errors = [], []
        from utils.network_errors import certificate_error, describe_network_error
        for options in ({'limit': 20}, {'filter': 'artists', 'limit': 5}, {'filter': 'albums', 'limit': 5}):
            try:
                values = client.search(query, **options)
                if not isinstance(values, (list, tuple)):
                    raise ValueError('Invalid search response')
                groups.append(values)
            except Exception as exc:
                logger.debug('Search category failed (%s)', type(exc).__name__)
                if certificate_error(exc):
                    return SearchResponse(self.provider, request, error=SearchError(
                        self.provider, SearchErrorCode.NETWORK, describe_network_error(exc)))
                errors.append(_error(exc))
                groups.append(())
        results = convert_ytmusic_results(*groups)
        if not results and errors:
            return SearchResponse(self.provider, request, error=errors[0], warnings=tuple(errors[1:]))
        if request.kind != SearchKind.ALL:
            results = tuple(value for value in results if value.kind == request.kind)
        return SearchResponse(self.provider, request, results[:request.limit], warnings=tuple(errors))


def to_legacy_ytmusic_results(response: SearchResponse):
    """Explicit compatibility edge; core never imports legacy UI/cache models.

    Retain current source-context preparation at this existing worker boundary.
    No matching, canonical creation or source selection is performed.
    """
    from core.cache import YTMusicTrack, YTMusicArtist, YTMusicAlbum
    from core.playback_orchestration import live_ytmusic_context
    if response.provider != Provider.YTMUSIC:
        raise ValueError('YTM compatibility accepts YTM responses only')
    if response.error is not None:
        raise RuntimeError(response.error.message)
    out = []
    for item in response.results:
        key = dict(item.evidence.attributes).get('legacy_id', item.identity.provider_id if item.identity else '')
        if isinstance(item, TrackSearchResult):
            evidence = dict(item.evidence.attributes)
            key = evidence.pop('legacy_id', key)
            seconds = (item.duration_ms or 0) // 1000
            duration = evidence.pop('legacy_duration', f'{seconds // 60}:{seconds % 60:02d}' if seconds else '')
            out.append(YTMusicTrack(key, item.title, list(item.artists), item.album or '', duration,
                item.artwork_url, evidence.get('isExplicit'),
                source_context=live_ytmusic_context(dict(evidence, videoId=key))))
        elif isinstance(item, ArtistSearchResult):
            out.append(YTMusicArtist(key, item.name, item.artwork_url))
        else:
            release = 'Playlist' if isinstance(item, PlaylistSearchResult) else item.release_type
            out.append(YTMusicAlbum(key, item.title, release, item.year, item.artwork_url))
    return out
