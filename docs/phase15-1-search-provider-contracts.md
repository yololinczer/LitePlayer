# Phase 15.1 — Search provider contracts

Слой кандидатов поиска. Никакой canonical identity, persistence, multi-provider orchestration или UI redesign в этой фазе нет.

## Current production flow

```text
MainWindow Enter
  → Streamer.search (existing normalization/generation)
  → _ResolveTask (existing worker)
  → extract_ytmusic_search (stable compatibility entry point)
  → SearchRequest
  → YTMusicSearchProvider.search
  → SearchResponse with typed provider candidates
  → to_legacy_ytmusic_results
  → existing SearchCategorizer / UI dictionaries
  → existing UI / queue / artist / album handlers
```

При вводе Local search уже работал через LibraryService/LibraryStore. Его текущий worker, query coalescing и добавление секции Local к remote results сохранены. LocalSearchProvider доступен opt-in, но этот путь пока не переключён на него. Новое orchestration/fan-out не реализовано.

## Contract

`core.search_contracts` импортирует только stdlib и существующие Provider/ProviderIdentity. Result — ephemeral provider candidate, не CanonicalTrack и не PlaybackSource.

```python
class SearchProvider(Protocol):
    @property
    def provider(self) -> Provider: ...
    @property
    def supported_kinds(self) -> frozenset[SearchKind]: ...
    def search(self, request: SearchRequest) -> SearchResponse: ...
```

- SearchRequest: `query: str`, `kind: SearchKind = ALL`, `limit: int = 30`; предел 1..1000, bool не принимается. Core сохраняет исходный query; adapter выполняет только whitespace normalization. Никакого semantic title normalization/transliteration.
- SearchKind: ALL, TRACK, ARTIST, ALBUM, PLAYLIST. Genres & Moods — существующий UI placeholder, не подтверждённый provider result kind.
- SearchResponse: provider, исходный request, immutable tuple results, optional error, tuple warnings. Ошибка не совместима с nonempty results; empty successful response имеет error=None. Ответ не превышает request.limit. Pagination отсутствует в текущем UI/API wrapper, cursor subsystem не создан. SDK может внутренне использовать continuations для filtered search; те же search options сохранены, поэтому это поведение SDK также не меняется.
- TrackSearchResult: provider, optional identity, title, tuple artists, album, duration_ms, artwork_url, optional ISRC, evidence.
- ArtistSearchResult: provider, optional identity, name, artwork_url, evidence.
- AlbumSearchResult: provider, optional identity, title, tuple artists, year, release_type, artwork_url, evidence.
- PlaylistSearchResult: provider, optional identity, title, optional creator/count, year, artwork_url, evidence.

All models frozen/slots. Result kind задаётся variant, entity_type используется из существующего ProviderIdentity. Duration — положительные миллисекунды или None, никакого generic playable boolean. Equality — snapshot equality; не matching по названию. Candidate identity определяется только native provider ID. Без ID результат явно ephemeral; не используется title hash или URL как фальшивый ID.

## Provider evidence

ProviderSearchEvidence хранит tuple именованных scalar attributes, не raw JSON или giant dict. Core проверяет immutable форму, но не читает provider keys. YT adapter сохраняет resultType/videoType/isAvailable и explicit display metadata. Только compatibility boundary передаёт эти поля неизменному live_ytmusic_context для прежней trust/availability preparation. SearchProvider.search не вызывает classifier/matcher/mapping. Таким образом, новая typed search API не назначает trust. В legacy UI source context сохраняется как прежде.

Nested malformed evidence заменяется invalid scalar: прежний trust adapter по-прежнему видит conflict/unknown. Для аномальных negative duration/native-ID whitespace сохранены маленькие legacy display hints, чтобы не менять старые подписи. Неизвестный ISRC остаётся None. Artwork — только URL/reference; conversion не скачивает изображение.

## Existing YTMusic behavior

One fresh default YTMusic client per invocation; injectable factory for tests. No hidden shared client, authentication changes, additional requests or retries.

Каждый nonempty request сохраняет прежний bundle:

1. mixed unfiltered search, limit20;
2. artists, limit5;
3. albums, limit5.

Provider-native caps не расширяются при generic limit1000. Kinds фильтруют этот bundle локально в adapter, в исходном порядке, затем применяется requested result limit. Default generic limit30 соответствует сумме номинальных budgets20+5+5, а не доказанному hard cap SDK. Existing worker bridge запрашивает max contract limit1000, сохраняя прежние normal bundle rows; UI cap20/category не меняется. Search tabs по-прежнему не запускают дополнительные HTTP calls.

Mixed first → dedicated artists → dedicated albums. Существующая exact-native-ID dedup first-wins сохранена. Cross-provider dedup и ranking не выполняются. Playlist теперь отдельный generic variant; legacy bridge продолжает возвращать YTMusicAlbum(type='Playlist'), поэтому прежние Albums/Playlists UI sections и действия сохранены.

Missing track videoId уже исключался прежним кодом; это осталось. Missing artist/album browseId остаётся ephemeral identity=None и отображается как раньше. URL вместо native ID исключается как malformed; stable ID из title не создаётся.

## Local adapter

Thin injected existing store adapter. Поддерживает ALL/TRACK; вызывает existing `store.tracks(query, limit=request.limit)`. Query normalization, deterministic ordering и indexed availability остаются у store. Empty query не читает store. Missing files не открываются и не проверяются заново: indexed availability сохраняется как evidence. Один malformed row изолирован. URL/relative path не принимается как native LOCAL ID. Если общий ProviderIdentity.strip() изменил бы фактическое имя файла с пробелом в конце, candidate явно ephemeral (identity=None), исходный path сохраняется в compact evidence; ложная identity другого файла не создаётся. Adapter не создаёт store, не запускает scan, не открывает canonical DB, не записывает данные. Другие kinds дают scoped UNSUPPORTED_KIND без запроса к store. Legacy LibraryService/UI пока не менялись.

## Errors and lifetime

SearchErrorCode: NETWORK, TIMEOUT, RATE_LIMIT, AUTHENTICATION, UNAVAILABLE, INVALID_REQUEST, INVALID_RESPONSE, UNSUPPORTED_KIND, UNKNOWN.

Errors provider-scoped, safe fixed messages. Structured HTTP status и известный формат installed ytmusicapi ServerError дают точный code; произвольные RuntimeError messages не угадываются. Provider exceptions/credentials не хранятся в SearchResponse, debug log фиксирует тип причины, не raw text. Успех другой категории сохраняется с warnings. Если bundle пуст и была ошибка, это failure, как прежде. TLS certificate failure немедленно заканчивает bundle, без insecure retries. User-visible fixed UI error message прежний.

Contract synchronous, blocking, worker-call; нет обещания thread safety injected clients. Default call owns fresh client, adapter не сохраняет результаты/клиент. Scheduling и UI generation остаются у Streamer/LibraryService. Running API calls физически не прерываются; stale result publication отбрасывается существующими guards. Models echo request, не canonical ID и не request generation. Pause/seek/queue/playback ничего не знают о новом contract.

## Capabilities and future

supported_kinds уточняет набор сущностей внутри SEARCH operation, не создаёт второй supports_search registry. Существующие LOCAL/YTMUSIC SEARCH SUPPORTED, YOUTUBE SEARCH UNSUPPORTED, SPOTIFY UNKNOWN не изменены. Registry implementations/plugin discovery не созданы.

```text
                UnifiedSearchService [FUTURE 15.2]
                    /             |             \
       LocalSearchProvider  YTMusicSearchProvider  SoundCloudSearchProvider
                                                   [FUTURE / NOT IMPLEMENTED]
                    \             |             /
                           candidates
                               ↓
                    canonical dedup [FUTURE 15.3]
```

Будущий SoundCloud adapter может представлять track, artist/user, playlist/set, album (если API действительно поддерживает), artwork reference и milliseconds через те же variants. Сначала требуется официальный audit и добавление Provider enum/capability descriptor; сейчас SOUNDCLOUD не зарезервирован и не заявлен supported. Уникальные неаудированные concepts отложены; compact evidence остаётся extension boundary. Никаких fictional API fields, HTTP/OAuth clients или SoundCloud playback.

Phase 15.2 сможет запускать несколько SearchProvider.search() в существующей worker модели, держать external generations/timeout policy и принимать provider-scoped partial responses. Это не реализовано здесь. Spotify остаётся PAUSED/POLICY GATE. CanonicalStore writes/TrackMatcher/MappingPolicy calls из нового поиска: 0. Existing legacy context preparation не меняет matching или trust semantics.
