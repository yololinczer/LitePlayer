"""Offline provider conformance/legacy equivalence; no real API credentials."""
import ast
from dataclasses import FrozenInstanceError, fields, replace
import gc
import importlib.abc
import json
import logging
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
import weakref

import pytest

from core.canonical_tracks import Provider, ProviderIdentity
from core.search_contracts import (
    AlbumSearchResult, ArtistSearchResult, PlaylistSearchResult,
    ProviderSearchEvidence, SearchError, SearchErrorCode, SearchKind,
    SearchProvider, SearchRequest, SearchResponse, TrackSearchResult,
)
from integrations.ytmusic_search_adapter import (
    YTMusicSearchProvider, convert_ytmusic_results, to_legacy_ytmusic_results,
)
from integrations.local_search_adapter import LocalSearchProvider

ROOT = Path(__file__).resolve().parents[1]


def bundle():
    return [
        {'resultType': 'song', 'videoType': 'MUSIC_VIDEO_TYPE_ATV', 'isAvailable': False,
         'videoId': 'A', 'title': 'Song (Official Audio)', 'artists': [{'name': 'A, B'}, {'name': '第二 артист'}],
         'album': {'name': 'Album'}, 'duration_seconds': '222', 'isExplicit': True,
         'thumbnails': [{'url': 'small'}, {'url': 'https://fixture/cover'}],
         'unneeded_raw_payload': {'thousands_of_fields': ['do not retain']}},
        {'resultType': 'song', 'videoId': 'A', 'title': 'duplicate'},
        {'resultType': 'artist', 'browseId': 'UC1', 'name': 'Artist', 'thumbnails': [{'url': 'artist-cover'}]},
        {'resultType': 'single', 'browseId': 'MPRE1', 'title': 'Single', 'year': '2024', 'artists': [{'name': 'Artist'}]},
        {'resultType': 'playlist', 'browseId': 'PL1', 'title': 'Playlist', 'year': '2025'},
        {'resultType': 'artist', 'name': 'Ephemeral'},
        {'resultType': 'album', 'title': 'Ephemeral album'},
        {'resultType': 'video', 'videoId': 'B', 'title': 'Видео live', 'duration_seconds': -1, 'thumbnails': [42]},
        {'resultType': 'song', 'title': 'no video ID'}, None, 42,
    ]


class FakeClient:
    def __init__(self, mixed=None, artists=None, albums=None, failure=None):
        self.groups = [bundle() if mixed is None else mixed, [] if artists is None else artists, [] if albums is None else albums]
        self.calls = []
        self.failure = failure

    def search(self, query, **kwargs):
        self.calls.append((query, kwargs))
        if self.failure is not None:
            raise self.failure
        index = 1 if kwargs.get('filter') == 'artists' else 2 if kwargs.get('filter') == 'albums' else 0
        value = self.groups[index]
        if isinstance(value, Exception):
            raise value
        return value


class FakeSearchProvider:
    """Third-provider fixture only: no production capability claim for YOUTUBE."""
    provider = Provider.YOUTUBE
    supported_kinds = frozenset((SearchKind.ALL, SearchKind.TRACK))

    def __init__(self, results=(), error=None):
        self.results, self.error, self.calls = tuple(results), error, []

    def search(self, request):
        self.calls.append(request)
        if request.kind not in self.supported_kinds:
            return SearchResponse(self.provider, request, error=SearchError(
                self.provider, SearchErrorCode.UNSUPPORTED_KIND, 'Unsupported kind'))
        if not request.query.strip():
            return SearchResponse(self.provider, request)
        return SearchResponse(self.provider, request, self.results[:request.limit] if self.error is None else (), self.error)


@pytest.mark.parametrize('limit', [0, -1, 1001, True, 1.2, '20', None])
def test_request_rejects_invalid_limit(limit):
    with pytest.raises(ValueError):
        SearchRequest('query', limit=limit)


@pytest.mark.parametrize('query', [None, 1, [], {}])
def test_request_rejects_non_text(query):
    with pytest.raises(TypeError):
        SearchRequest(query)


def test_request_preserves_user_unicode_and_is_immutable():
    request = SearchRequest('  Кириллица  LIVE (feat. X) \t')
    assert request.query == '  Кириллица  LIVE (feat. X) \t'
    with pytest.raises(TypeError):
        SearchRequest('q', kind='track')
    with pytest.raises(FrozenInstanceError):
        request.limit = 2


@pytest.mark.parametrize('kind,cls,key', [
    (SearchKind.TRACK, TrackSearchResult, 'title'),
    (SearchKind.ARTIST, ArtistSearchResult, 'name'),
    (SearchKind.ALBUM, AlbumSearchResult, 'title'),
    (SearchKind.PLAYLIST, PlaylistSearchResult, 'title'),
])
def test_variants_identity_and_immutability(kind, cls, key):
    identity = ProviderIdentity(Provider.YTMUSIC, 'entity', kind.value)
    result = cls(Provider.YTMUSIC, identity, 'Unicode — музыка')
    assert result.kind == kind and result.identity == identity
    with pytest.raises(FrozenInstanceError):
        setattr(result, key, 'changed')
    with pytest.raises(ValueError):
        cls(Provider.LOCAL, identity, 'wrong provider')
    wrong = ProviderIdentity(Provider.YTMUSIC, 'entity', 'playlist' if kind != SearchKind.PLAYLIST else 'track')
    with pytest.raises(ValueError):
        cls(Provider.YTMUSIC, wrong, 'wrong entity type')


@pytest.mark.parametrize('duration', [0, -1, True, '222000', 2**63])
def test_track_duration_is_milliseconds_or_unknown(duration):
    with pytest.raises(ValueError):
        TrackSearchResult(Provider.LOCAL, None, '', duration_ms=duration)
    result = TrackSearchResult(Provider.LOCAL, None, '', artists=['Artist'], duration_ms=222000)
    assert result.artists == ('Artist',) and result.duration_ms == 222000


@pytest.mark.parametrize('entries', [(('raw', {}),), (('raw', []),), (('a', 1), ('a', 2)), (('', True),)])
def test_evidence_rejects_mutable_raw_payload_and_duplicate_keys(entries):
    with pytest.raises((TypeError, ValueError)):
        ProviderSearchEvidence(entries)


def test_response_distinguishes_empty_failure_and_partial_warning():
    request = SearchRequest('q')
    error = SearchError(Provider.YTMUSIC, SearchErrorCode.NETWORK, 'safe')
    assert SearchResponse(Provider.YTMUSIC, request).error is None
    assert SearchResponse(Provider.YTMUSIC, request, error=error).results == ()
    result = TrackSearchResult(Provider.YTMUSIC, None, 'same title')
    response = SearchResponse(Provider.YTMUSIC, request, [result], warnings=[error])
    assert response.results == (result,) and response.warnings == (error,)
    with pytest.raises(ValueError):
        SearchResponse(Provider.YTMUSIC, request, [result], error=error)
    with pytest.raises(ValueError):
        SearchResponse(Provider.LOCAL, request, [result])
    with pytest.raises(ValueError):
        SearchResponse(Provider.YTMUSIC, SearchRequest('q', limit=1), [result, result])
    with pytest.raises(ValueError):
        SearchResponse(Provider.YTMUSIC, SearchRequest('q', SearchKind.ARTIST), [result])


@pytest.mark.parametrize('kind', list(SearchKind))
def test_ytmusic_category_translation_preserves_current_three_requests(kind):
    client = FakeClient()
    response = YTMusicSearchProvider(lambda: client).search(SearchRequest('q', kind))
    assert response.error is None
    assert all(item.kind == kind for item in response.results) if kind != SearchKind.ALL else True
    assert client.calls == [('q', {'limit': 20}), ('q', {'filter': 'artists', 'limit': 5}), ('q', {'filter': 'albums', 'limit': 5})]


@pytest.mark.parametrize('query', ['', '   \t\n'])
def test_empty_query_constructs_no_remote_client(query):
    provider = YTMusicSearchProvider(lambda: pytest.fail('Empty query must not create client'))
    assert provider.search(SearchRequest(query)).results == ()


def test_primitive_conversion_metadata_identity_order_and_compact_provenance():
    results = convert_ytmusic_results(bundle())
    assert [r.kind for r in results] == [SearchKind.TRACK, SearchKind.ARTIST, SearchKind.ALBUM,
        SearchKind.PLAYLIST, SearchKind.ARTIST, SearchKind.ALBUM, SearchKind.TRACK]
    track = results[0]
    assert track.identity == ProviderIdentity(Provider.YTMUSIC, 'A')
    assert track.title == 'Song (Official Audio)' and track.artists == ('A, B', '第二 артист')
    assert track.duration_ms == 222000 and track.album == 'Album' and track.isrc is None
    assert track.artwork_url == 'https://fixture/cover'
    evidence = dict(track.evidence.attributes)
    assert evidence['isAvailable'] is False and evidence['videoType'] == 'MUSIC_VIDEO_TYPE_ATV'
    assert 'unneeded_raw_payload' not in evidence
    assert results[2].release_type == 'Single' and results[2].artists == ('Artist',)
    assert results[4].identity is None and results[5].identity is None
    legacy = to_legacy_ytmusic_results(SearchResponse(Provider.YTMUSIC, SearchRequest('q'), results))
    assert legacy[0].duration == '3:42'
    assert legacy[-1].duration == '-1:59' and results[-1].duration_ms is None
    assert legacy[0].source_context.identity == track.identity
    from core.playback_source_resolver import SourceAvailability
    assert legacy[0].source_context.availability == SourceAvailability.UNAVAILABLE


def old_helper():
    """Exact pre-phase function from audit snapshot, not a mirrored implementation."""
    path = ROOT/'tests/artifacts/phase15_1/before-source/services/streamer.py'
    tree = ast.parse(path.read_text())
    node = next(n for n in tree.body if getattr(n, 'name', '') == 'extract_ytmusic_search')
    from core.cache import YTMusicTrack, YTMusicAlbum, YTMusicArtist
    from utils.network_errors import raise_if_certificate_error
    namespace = dict(Any=object, YTMusicTrack=YTMusicTrack, YTMusicAlbum=YTMusicAlbum,
        YTMusicArtist=YTMusicArtist, logger=logging.getLogger(__name__), raise_if_certificate_error=raise_if_certificate_error)
    exec(compile(ast.Module(body=[node], type_ignores=[]),str(path),'exec'),namespace)
    return namespace['extract_ytmusic_search']


def test_exact_pre_phase_legacy_number_order_types_fields_context_and_network_equivalence():
    artists = [{'browseId': 'UC1', 'name': 'duplicate'}, {'browseId': 'UC2', 'name': 'same name'}, {'name': 'no id'}]
    albums = [{'browseId': 'MPRE1', 'title': 'duplicate'}, {'browseId': 'MPRE2', 'title': 'other', 'resultType': 'album'}]
    first = FakeClient(artists=artists, albums=albums)
    second = FakeClient(artists=artists, albums=albums)
    with patch('core.playback_orchestration.time.monotonic',return_value=42), patch('ytmusicapi.YTMusic', return_value=first):
        before = old_helper()('query')
    from services.streamer import extract_ytmusic_search
    with patch('core.playback_orchestration.time.monotonic',return_value=42), patch('ytmusicapi.YTMusic', return_value=second):
        after = extract_ytmusic_search('query')
    # STAB2 deliberately corrects the old missing→False loss of provenance.
    before = [replace(row, is_explicit=None) if hasattr(row, 'is_explicit')
              and row.is_explicit is False else row for row in before]
    assert next(row for row in after if getattr(row, 'video_id', '') == 'B').is_explicit is None
    assert before == after
    assert first.calls == second.calls and len(second.calls) == 3
    from integrations.search_integration import SearchCategorizer, convert_to_spotify_format
    left = SearchCategorizer(); right = SearchCategorizer()
    def ui_snapshot(categorizer, results):
        payload = convert_to_spotify_format(categorizer.categorize_ytmusic_results(results))
        for values in payload.values():
            for value in values:
                context = value['source_context']
                # A new observation naturally has another monotonic timestamp.
                if context is not None:
                    value['source_context'] = (context.identity, context.trust, context.availability)
        return payload
    assert ui_snapshot(left, before) == ui_snapshot(right, after)
    assert left.get_top_artist() == right.get_top_artist()


@pytest.mark.parametrize('state', [None, True, False, 'invalid', 1, [], {}])
def test_structural_availability_and_conflict_survive_compatibility(state):
    raw = {'resultType':'song','videoId':'A','isAvailable':state,'videoType':'MUSIC_VIDEO_TYPE_UGC'}
    result = convert_ytmusic_results([raw])
    response = SearchResponse(Provider.YTMUSIC, SearchRequest('q'), result)
    actual = to_legacy_ytmusic_results(response)[0].source_context
    from core.playback_orchestration import live_ytmusic_context
    expected = live_ytmusic_context(raw)
    assert actual.trust == expected.trust and actual.availability == expected.availability


@pytest.mark.parametrize('failure,code', [
    (TimeoutError('secret signed url'),SearchErrorCode.TIMEOUT),
    (ConnectionError('credentials'),SearchErrorCode.NETWORK),
    (RuntimeError('untrusted error text'),SearchErrorCode.UNKNOWN),
])
def test_provider_error_is_scoped_safe_and_not_empty_success(failure,code,caplog):
    client = FakeClient(failure=failure)
    caplog.set_level(logging.DEBUG)
    response = YTMusicSearchProvider(lambda: client).search(SearchRequest('q'))
    assert response.error.provider == Provider.YTMUSIC and response.error.code == code
    assert str(failure) not in response.error.message and str(failure) not in caplog.text
    assert len(client.calls) == 3
    with pytest.raises(RuntimeError):
        to_legacy_ytmusic_results(response)


@pytest.mark.parametrize('status,code', [(401,SearchErrorCode.AUTHENTICATION),(403,SearchErrorCode.AUTHENTICATION),
                                        (429,SearchErrorCode.RATE_LIMIT),(500,SearchErrorCode.UNAVAILABLE)])
def test_structured_http_status_translation(status,code):
    class Error(Exception):
        response = SimpleNamespace(status_code=status)
    result = YTMusicSearchProvider(lambda: FakeClient(failure=Error('secret'))).search(SearchRequest('q'))
    assert result.error.code == code


def test_installed_ytmusic_server_error_prefix_classification():
    from ytmusicapi.exceptions import YTMusicServerError
    client = FakeClient(failure=YTMusicServerError('Server returned HTTP 429: Too Many Requests.\nsecret'))
    response = YTMusicSearchProvider(lambda: client).search(SearchRequest('q'))
    assert response.error.code == SearchErrorCode.RATE_LIMIT and 'secret' not in response.error.message


def test_partial_success_empty_invalid_body_retry_and_tls_no_fanout():
    client = FakeClient(mixed=TimeoutError(),artists=[{'browseId':'UC','name':'Artist'}],albums=[])
    response = YTMusicSearchProvider(lambda: client).search(SearchRequest('q'))
    assert response.error is None and len(response.results) == 1 and len(response.warnings) == 1
    assert YTMusicSearchProvider(lambda: FakeClient(mixed=[])).search(SearchRequest('q')).error is None
    bad = YTMusicSearchProvider(lambda: FakeClient(mixed={'invalid':'body'}, artists={'invalid':1}, albums={'invalid':2}))
    assert bad.search(SearchRequest('q')).error.code == SearchErrorCode.INVALID_RESPONSE
    client = FakeClient(failure=TimeoutError())
    provider = YTMusicSearchProvider(lambda: client)
    assert provider.search(SearchRequest('A')).error
    client.failure = None
    assert provider.search(SearchRequest('B')).results
    client = FakeClient(failure=RuntimeError('certificate verify failed'))
    response = YTMusicSearchProvider(lambda:client).search(SearchRequest('q'))
    assert response.error.code == SearchErrorCode.NETWORK and len(client.calls) == 1


def test_provider_order_exact_id_dedup_limits_and_ephemeral_ids():
    raw = [dict(resultType='song',videoId='A',title='same'),dict(resultType='song',videoId='B',title='same'),
           dict(resultType='song',videoId='A',title='duplicate'),dict(resultType='song',videoId='https://wrong/id'),dict(resultType='song',videoId='HTTP://wrong/id')]
    results = YTMusicSearchProvider(lambda: FakeClient(mixed=raw)).search(SearchRequest('q',limit=1)).results
    assert len(results) == 1 and results[0].identity.provider_id == 'A'
    assert [r.identity.provider_id for r in convert_ytmusic_results(raw)] == ['A','B']


@pytest.mark.parametrize('factory', ['local','ytmusic','third'])
def test_reusable_provider_conformance(factory):
    if factory == 'ytmusic':
        provider = YTMusicSearchProvider(lambda:FakeClient(mixed=[{'resultType':'song','videoId':'A','title':'Track'}]))
    elif factory == 'local':
        provider = LocalSearchProvider(SimpleNamespace(tracks=lambda *args,**kwargs:[
            {'file_path':'/fixture/song.wav','title':'Track','duration_ms':123000,'availability':'MISSING'}]))
    else:
        provider = FakeSearchProvider([TrackSearchResult(Provider.YOUTUBE,ProviderIdentity(Provider.YOUTUBE,'A'),'Track',duration_ms=123000)])
    assert isinstance(provider, SearchProvider)
    response = provider.search(SearchRequest('q',SearchKind.TRACK,1))
    assert response.provider == provider.provider and response.request.query == 'q'
    assert response.error is None and len(response.results) == 1
    assert response.results[0].kind == SearchKind.TRACK
    assert provider.search(SearchRequest(' ')).results == ()
    assert provider.supported_kinds <= frozenset(SearchKind)


def test_local_real_index_readonly_order_and_missing_file(tmp_path):
    from core.local_library import LibraryStore
    from utils.sqlite_store import connection
    store = LibraryStore(tmp_path/'library.sqlite')
    with connection(store.db_path) as conn:
        conn.executemany('INSERT INTO library_tracks(path,size,mtime_ns,title,artist,album,duration,availability,search_key) VALUES (?,?,?,?,?,?,?,?,?)',[
            (str(tmp_path/'b.wav'),1,1,'Song B','Artist','Album',123,'MISSING','song b'),
            (str(tmp_path/'a.wav'),1,1,'Song A','Artist','Album',234,'AVAILABLE','song a')])
    before = store.db_path.read_bytes()
    provider = LocalSearchProvider(store)
    response = provider.search(SearchRequest('Song',SearchKind.TRACK,1))
    assert response.results[0].title == 'Song A' and response.results[0].duration_ms == 234000
    assert dict(provider.search(SearchRequest('Song B')).results[0].evidence.attributes)['availability'] == 'MISSING'
    assert provider.search(SearchRequest('q',SearchKind.ALBUM)).error.code == SearchErrorCode.UNSUPPORTED_KIND
    assert store.db_path.read_bytes() == before


def test_local_error_bad_row_and_empty_are_isolated():
    provider = LocalSearchProvider(None)
    assert provider.search(SearchRequest('')).error is None
    assert provider.search(SearchRequest('q')).error.code == SearchErrorCode.UNAVAILABLE
    rows = [{'title':'no path'},{'file_path':'/tmp/a','title':'ok','duration_ms':-1}]
    response = LocalSearchProvider(SimpleNamespace(tracks=lambda *args,**kwargs:rows)).search(SearchRequest('q'))
    assert len(response.results) == 1 and response.results[0].duration_ms is None


def test_core_contract_import_is_pure_and_never_constructs_clients(tmp_path):
    code = '''
import importlib.abc,sys
class Block(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if name.split('.')[0] in {'PyQt6','requests','socket','sqlite3','ytmusicapi','yt_dlp','ui','services','integrations'} or name in {'core.canonical_store','core.track_matcher','core.mapping_policy','core.mapping_service','core.provider_trust','core.playback_source_resolver'}:
   raise AssertionError('Forbidden core dependency: '+name)
sys.meta_path.insert(0,Block())
from core.search_contracts import SearchRequest,SearchResponse,SearchProvider
from core.canonical_tracks import Provider
assert SearchResponse(Provider.YTMUSIC,SearchRequest('q')).results==()
'''
    result = subprocess.run([sys.executable,'-c',code],cwd=ROOT,capture_output=True,text=True,timeout=10)
    assert result.returncode == 0,result.stderr


def test_search_never_calls_matching_mapping_store_or_playback(monkeypatch):
    import core.track_matcher as matcher
    import core.mapping_policy as policy
    import core.canonical_store as store
    def forbidden(*args,**kwargs):pytest.fail('Search cannot run canonical/playback operation')
    # Block the production entry points, not fake counters disconnected from calls.
    monkeypatch.setattr(store.CanonicalTrackStore,'__init__',forbidden)
    for module in (matcher,policy):
        for name,value in vars(module).copy().items():
            if callable(value) and getattr(value,'__module__',None)==module.__name__ and not isinstance(value,type):
                monkeypatch.setattr(module,name,forbidden)
    assert YTMusicSearchProvider(lambda:FakeClient()).search(SearchRequest('q')).results
    to_legacy_ytmusic_results(YTMusicSearchProvider(lambda:FakeClient()).search(SearchRequest('q')))
    from core.provider_capabilities import get_provider_capabilities,ProviderCapability,CapabilitySupport
    assert get_provider_capabilities(Provider.SPOTIFY).support_for(ProviderCapability.SEARCH)==CapabilitySupport.UNKNOWN
    assert get_provider_capabilities(Provider.YOUTUBE).support_for(ProviderCapability.SEARCH)==CapabilitySupport.UNSUPPORTED


def test_replace_100_times_1000_rows_does_not_retain_raw_payloads():
    class Row(dict):pass
    response = None
    for cycle in range(100):
        rows = [Row(resultType='song',videoId=str(i),title='Track',duration_seconds=1,
                    unused_nested_json={'payload':[cycle]*20}) for i in range(1000)]
        refs = [weakref.ref(r) for r in rows]
        response = SearchResponse(Provider.YTMUSIC,SearchRequest('q',limit=1000),convert_ytmusic_results(rows))
        del rows
        assert all(ref() is None for ref in refs)
    assert len(response.results)==1000
    assert all('unused_nested_json' not in dict(r.evidence.attributes) for r in response.results)


@pytest.mark.parametrize('path', ['http://fixture/song.wav', 'https://fixture/song.wav', 'relative/song.wav'])
def test_local_requires_normalized_absolute_path_not_a_url(path):
    row = {'file_path':path,'title':'wrong identity'}
    response = LocalSearchProvider(SimpleNamespace(tracks=lambda *args,**kwargs:[row])).search(SearchRequest('q'))
    assert response.error is None and response.results == ()


def test_local_trailing_space_filename_never_identifies_different_file(tmp_path):
    path = str(tmp_path/'song.wav ')
    row = {'file_path':path,'title':'keep metadata','availability':'MISSING'}
    result = LocalSearchProvider(SimpleNamespace(tracks=lambda *args,**kwargs:[row])).search(SearchRequest('q')).results[0]
    assert result.identity is None
    assert dict(result.evidence.attributes)['file_path'] == path
