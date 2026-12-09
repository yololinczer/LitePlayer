"""Opt-in readonly adapter over the existing local index; no scan or playback.

The injected store owns its database/configuration. This adapter doesn't create
stores or touch files; availability is indexed evidence, not a runtime probe.
Current LibraryService/UI remain intact until a separate orchestration phase.
"""
import logging
from pathlib import Path

from core.canonical_tracks import Provider, ProviderIdentity
from core.search_contracts import (
    ProviderSearchEvidence, SearchError, SearchErrorCode, SearchKind,
    SearchRequest, SearchResponse, TrackSearchResult,
)


logger = logging.getLogger(__name__)


class LocalSearchProvider:
    provider = Provider.LOCAL
    supported_kinds = frozenset((SearchKind.ALL, SearchKind.TRACK))
    __slots__ = ('_store',)

    def __init__(self, store):
        self._store = store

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
            rows = self._store.tracks(query, limit=request.limit)
            results = []
            for row in rows:
                path = row.get('file_path') or row.get('path')
                if not isinstance(path, str) or not Path(path).is_absolute():
                    continue  # URL/relative path is not a normalized local ID.
                try:
                    duration = row.get('duration_ms')
                    duration = duration if type(duration) is int and duration > 0 else None
                    artist = str(row.get('artist') or '')
                    identity = ProviderIdentity(self.provider, path)
                    evidence = [('availability', str(row.get('availability') or 'UNKNOWN'))]
                    if identity.provider_id != path:
                        # Shared ProviderIdentity trims strings; never identify a
                        # different local file when its actual name ends in spaces.
                        identity = None
                        evidence.append(('file_path', path))
                    results.append(TrackSearchResult(self.provider,
                        identity, str(row.get('title') or ''),
                        (artist,) if artist else (), str(row.get('album') or ''), duration,
                        str(row.get('cover_url') or ''), evidence=ProviderSearchEvidence(tuple(evidence))))
                except (ValueError, TypeError):
                    continue  # One malformed index row doesn't break the rest.
            return SearchResponse(self.provider, request, tuple(results[:request.limit]))
        except Exception as exc:
            logger.debug('Local search failed (%s)', type(exc).__name__)
            return SearchResponse(self.provider, request, error=SearchError(
                self.provider, SearchErrorCode.UNAVAILABLE, 'Локальный индекс недоступен'))
