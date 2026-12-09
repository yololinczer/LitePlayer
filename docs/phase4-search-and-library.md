# Phase 4 — библиотека и поиск

## Baseline и границы

До изменений: 137 passed / 0 failed, compileall PASS. Рабочая копия уже содержала изменения Phase 1–3 и их тесты; они сохранены.
После изменений: 163 passed / 0 failed, compileall PASS, git diff --check PASS.
Проверки выполнялись в .venv с QT_QPA_PLATFORM=offscreen и LITEPLAYER_DATA_DIR=/tmp/liteplayer-phase4-tests. Новые тесты используют временные файлы и подменённые API; реальные запросы не выполнялись.

В репозитории нет индексатора локальных папок, filesystem watcher и Spotify API client. SpotifySearchWidget — Spotify-style интерфейс YouTube Music. Локальные пути поддерживаются транспортом, очередью и сохранёнными записями, но не локальным полнотекстовым поиском. Эти отсутствующие возможности нельзя объявлять стабилизированными.

## Actual search map

QLineEdit.textChanged → MainWindow._on_search_text_changed → нормализация пробелов, инвалидация старого поиска, подсказки из SQLite.
QLineEdit.returnPressed → MainWindow._on_search_triggered → Streamer.search → отдельное поколение search → _ResolveTask в QThreadPool → extract_ytmusic_search → ytmusicapi.YTMusic.search.
Провайдер последовательно запрашивает mixed (limit=20), artists (limit=5), albums (limit=5). Порядок: mixed, затем дополнительные артисты, затем альбомы; стабильные ID удаляют повторы, первый результат сохраняется.
_Bridge.search_ok → QueuedConnection → Streamer._on_search_completed с проверкой поколения → MainWindow._on_search_completed_with_categorization → SearchCategorizer → convert_to_spotify_format → SpotifySearchWidget.set_search_results → карточки/строки.
SearchResultItemWidget.play_requested → SpotifySearchWidget.track_selected → MainWindow._on_spotify_track_selected → _play_track_from_data → _metadata_from_data → PlaylistManager.add_track / play_at_index → _play_queue_item → _request_playback → локальный путь либо Streamer.resolve.
Кнопка добавления отправляет add_to_playlist_requested в выбор сохранённого плейлиста. Это не отдельная кнопка добавления в текущую очередь. Выбор для воспроизведения использует существующий API очереди Phase 3.
URL в строке сохраняет прежний прямой путь к воспроизведению.

## Owner и состояние

MainWindow владеет строкой, _active_search_query, _search_loading и статусом. Streamer владеет поколением search и задачами. Categorizer формирует категории, SpotifySearchWidget хранит отображаемые _search_results / _search_raw_results и текущую вкладку. Отдельного выбранного результата в поиске нет: клик передаёт данные, текущий трек принадлежит очереди.
Глобальный busy_changed отражает все задачи и больше не переопределяет состояние загрузки поиска.
Нового SearchManager, модели хранения, БД или подсистемы кэширования не добавлено.

## Findings

### [F-01] HIGH — поздняя выдача после изменения строки

Evidence: прежний _on_search_text_changed только обновлял подсказки; очистка строки не увеличивала generation. Поколение защищало A→B после отправки B, но не при редактировании до Enter.
Root cause: состояние ввода не инвалидировало состояние worker.
Impact: результат A отображался при введённом B или пустой строке. Enter с пустой строкой мог запускать воспроизведение.
Fix: cancel_search инвалидирует только search; edit/clear сбрасывают результаты и статус. Пустой Enter не воспроизводит трек.
Status: FIXED; регрессионные проверки A/B, edit-before-submit и empty API/UI.

### [F-02] HIGH — сетевой сбой выдавался за отсутствие результатов

Evidence: extract_ytmusic_search перехватывал ошибки всех трёх обращений и возвращал []; MainWindow видел успешное завершение. list(dict-response) также превращал неверный ответ в бессмысленную последовательность ключей.
Root cause: отсутствие различия empty/error и отдельного сигнала ошибки поиска.
Impact: неверный пустой экран, недостаточная информация о сбое; общий busy зависел от чужих задач.
Fix: проверка типа ответа; при отсутствии результатов и наличии ошибки — ошибка поиска; частично успешная выдача сохраняется. search_failed принимается только актуальным поколением и завершает _search_loading.
Status: FIXED; fake timeout/401/403/429/5xx/offline, invalid/empty/partial responses, stale error и retry.

### [F-03] MEDIUM — карточки альбомов без идентификатора альбома

Evidence: categorize_ytmusic_results строил Albums из track.album, подставляя video_id песни; fetch_album_tracks отвергает video ID как ID альбома. Station/profile также ошибочно превращались в YTMusicAlbum.
Root cause: смешение типов и display metadata с navigation identity.
Impact: карточка выглядит открываемой, но ведёт к ошибке другого типа источника.
Fix: альбомные карточки строятся из реальных альбомных результатов; название альбома песни остаётся metadata. Station/profile не выдаются за альбом. Дополнительные ответы artists/albums проверяются по типу и обязательному имени/названию.
Status: FIXED.

### [F-04] MEDIUM — потеря metadata и небезопасная дедупликация

Evidence: duration_ms всегда 0 в категоризаторе; album не передавался в UI; add-button заново строил сокращённый payload и терял дополнительные source/identity поля. Без ID дедуп использовал только название/имя. Dict fallback попадал в Songs, но не All.
Root cause: повторная неполная нормализация на нескольких границах.
Impact: потеря длительности и полей, скрытие разных одноимённых результатов, несовпадение вкладок.
Fix: duration_ms из duration, album в payload, сохранение raw source/identity при play/add; дедуп по стабильным ID, без ID результаты не скрываются. Dict fallback имеет одинаковый объект в All/Songs и безопасно обрабатывает неверный thumbnail.
Status: FIXED. Ошибка ×1000 не подтверждена: _metadata_from_data уже корректно обрабатывает миллисекунды Phase 3. Формат duration сохранённых плейлистов сохранён.

### [F-05] MEDIUM — поздний detail-response возвращает пользователя на закрытый экран

Evidence: _on_album_back, _on_artist_back и _navigate_to_page не инвалидировали уже существующие поколения detail-запросов.
Root cause: проверка поколения была только между запросами, а не при уходе с экрана.
Impact: поздний ответ может открыть альбом/артиста после Back или перехода в другой раздел.
Fix: поколения инвалидируются при Back, sidebar-навигации и изменении поиска; существующие guards и cleanup QThread сохранены.
Status: FIXED.

## Search semantics

Empty query: без remote-запроса и autoplay, старая выдача сбрасывается.
Normalization: strip/collapse whitespace; Unicode, регистр, кириллица, специальные символы сохраняются. Transliteration/fuzzy matching нет.
Local search: отсутствует. Подсказки — история запросов SQLite, не файловый индекс.
Remote search: только Enter, три ограниченных запроса YouTube Music. Запросов на каждый символ нет, debounce не требуется.
Cancellation: логическая; прежние задачи помечаются cancelled, поздние result/error подавляются generation. Уже выполняющийся HTTP-запрос не прерывается.
Loading: завершение по актуальному success/error или edit/clear; чужая загрузка аудио не удерживает поисковый индикатор.
Merge: local/remote отсутствует. Mixed/dedicated remote выдачи объединяются в исходном порядке, ranking не меняется.
Deduplication: video_id / browse_id; первый ID выигрывает. Без надёжного ID результаты остаются. Local vs remote не склеиваются по title.
Cache: search-result cache отсутствует. StreamCache хранит разрешённые аудиоисточники, не выдачу поиска. Новый cache не добавлялся.
Error: понятный статус и возможность нового запроса; старые ошибки подавляются. Бесконечного retry нет. Частичная выдача сохраняется; ошибки отдельных категорий остаются в диагностике.

## Library semantics

Scan/incremental/watch: отсутствуют, поэтому UI-блокировку scan и изоляцию файлов при scan проверить невозможно.
Supported local playback suffixes: mp3/flac/wav/ogg/m4a/aac/opus/wma; абсолютные пути также распознаются. Распознавание пути не гарантирует поддержку формата декодером.
Identity: нормализованный resolved path; symlink и тот же файл дают один ключ, разные пути с одинаковыми tags остаются разными. Content hashing не введён.
Missing/moved file: старый путь остаётся в пользовательской очереди/записях; при воспроизведении проверяется is_file, ошибка не запускает поиск YouTube. Автоматического нахождения нового пути нет.
Corrupt metadata: _MetadataTask ловит ошибку отдельного файла; следующий запрос независим. Проверено реальным повреждённым FLAC и корректным WAV.
Metadata refresh: MetadataExtractor заново читает файл по request, нет индексного tag cache. Повторное чтение изменённого WAV/ID3 проверено. MainWindow не подписан на metadata_ready, поэтому это не доказательство обновления tags в интерфейсе или сохранённых записях.
Covers: существующий дисковый кэш и Phase 1 lifecycle не менялись; обновление embedded artwork после внешнего изменения файла отдельно не подтверждено.

## План и выполненные шаги

1. Инвалидация ввода на существующем generation: низкая сложность, зависит от Streamer. Польза — latest-query-wins. Готовность — старые success/error не меняют UI.
2. Разделение error/empty/loading: низкая сложность, зависит от шага 1. Польза — предсказуемое восстановление. Готовность — empty, offline, stale error и retry проходят.
3. Типы, ID и metadata: низкая сложность, существующий categorizer/payload. Польза — корректная навигация и передача в очередь. Готовность — стабильные ID, duration, album и queue handoff проходят.
4. Инвалидация detail-навигации: низкая сложность, существующие QThread guards. Польза — экран не возвращается сам. Готовность — Back/sidebar suppress stale response.
5. Полная регрессия и diff audit: выполнены. Phase 3 очередь, audio engine, миграции, обложки, lyrics, рекомендации, QSS не изменялись в Phase 4.

## Validation

Новые search/library-boundary тесты: 26 passed.
Playback: 26 passed. Cover lifecycle: 6 passed. Migration: 9 passed.
Full pytest: 163 passed / 0 failed, 14 subtests passed. compileall: PASS. git diff --check: PASS.
Сохранилось прежнее предупреждение pytest: Unknown config option: env. Среда задавалась явно, зависимости не обновлялись.
Настоящий Qt проверен offscreen: result signal из Python worker доставлен в GUI-поток, status QLabel корректно обновляется. Тесты не сертифицируют визуальную удобность и работу живого API.

## Remaining risks / manual test required

Logical cancellation не прерывает текущий HTTP-запрос. QThreadPool ограничивает исполнение двумя потоками; повторные Enter при медленной сети могут накапливать ожидающие отменённые задачи до их завершения. В установленном ytmusicapi default timeout 30s на request, три последовательных обращения могут заметно задержать освобождение worker. Новая cancellation-архитектура не вводилась.
Подсказки SQLite синхронны; заметное торможение на большой истории не измерено, worker не добавлялся без доказанного bottleneck.
UI still содержит совместимый legacy list и второй рендер результатов; глобальная очистка UI не входит в фазу.
Карточка артиста использует существующий placeholder, не полноценную загрузку top tracks/albums; поиск артистов не добавляет этот функционал.
Manual test required: live YouTube Music timeout/rate limits, клики разных категорий и переходы между страницами под задержкой, смена источника при звучащем треке, недоступный диск/permission denied, реальная декодерная ошибка повреждённого файла, визуальная проверка тёмного status UI.

## Product decisions

PRODUCT DECISION REQUIRED для отдельной будущей задачи: нужны ли индекс локальных папок и его правила удаления/refresh, настоящий Spotify API, контракт local/remote merge и обновление tags/artwork в UI. Эти возможности отсутствуют в текущем коде и не добавлены в stabilization pass.
