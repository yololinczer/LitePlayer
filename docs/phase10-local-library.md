# Phase 10 — локальная библиотека LitePlayer

## Baseline

До изменений: **353 passed / 0 failed**, 14 subtests; compileall и git diff --check — PASS.
Предыдущие изменения рабочего дерева сохранены. Diff этого этапа сравнивается с копиями перед Phase 10, а не со всем накопленным git diff.

## Existing local support

- Playback: `MainWindow._local_source` → `_request_playback` создаёт StreamInfo для файла → существующий `_on_track_found` → AudioEngine. Нет вызова yt-dlp для локального файла.
- Metadata: MainWindow до этого использовал входной payload или filename stem; локального индексатора/автоматического чтения тегов не было.
- Identity: существующий `utils.track_identity.track_id` поддерживает `local:` с resolved absolute path и normcase; symlink файла и target имеют одинаковую identity.
- Queue: общий `_metadata_from_data` → существующий PlaylistManager; путь сохраняется как stream_url, canonical ID и metadata — в Phase 9B snapshot.
- Lyrics: `_fetch_lyrics_for_current_track` передаёт local path, title, artist, duration и canonical ID в прежний LyricsManager. Provider order не менялся.
- Stats: `_record_started_track` записывает только подтверждённый source generation. PlayStatsStore/favorites уже поддерживают local canonical ID.

## Library architecture

```text
Folders UI → LibraryService config worker → existing SQLite
Rescan → one scan worker → filesystem/stat/Mutagen/artwork → per-folder batch transaction
       → queued Qt result → snapshot query/grouping worker → Library model/view
Search text → index query worker → generation + current-query validation → Local section
Library/Search Play/Next/Add → MainWindow adapter → Phase 9B queue → existing playback
```

- Folders: настройки в `library_folders`, без второго JSON/QSettings списка.
- Scanner: LibraryScanner; один scan pool с maxThreadCount=1. Отдельный query/config pool также ограничен одним потоком.
- Store: LibraryStore использует тот же `DatabaseManager.db_path`, отдельные library tables. Соединения принадлежат выполняющему worker и создаются через существующий `utils.sqlite_store.connection`.
- Metadata reader: Mutagen, только на new/changed/error-retry; QImage для подготовки новых уникальных обложек, без QWidget/QPixmap в scan worker.
- UI model: QAbstractTableModel треков, QAbstractListModel групп альбомов и артистов. Это read-only representation snapshot, а не отдельный изменяемый store.
- Search: SQL index query, без filesystem scan; ввод локального фильтра Library работает по уже загруженному index snapshot.
- Startup: загрузка индекса в фоне, без обязательного полного scan. Watcher и auto-rescan не добавлены.

## Formats

Кандидаты совпадают с существующим local-path contract: mp3/flac/m4a/aac/ogg/opus/wav/wma.
Для VLC используется этот список стандартных форматов. Для Qt расширения дополнительно фильтруются по runtime `QMediaFormat` Decode containers/codecs; список показывается в Library.
В этой среде Qt API объявил AAC/FLAC/M4A/WAV/WMA, но не MP3/Vorbis/Opus. Это результат capability query, а не доказательство звучания всех файлов. Расширение контейнера не гарантирует поддержку каждой возможной codec edition.
Реальное воспроизведение VLC и каждого варианта codec требует ручной проверки.
Подход runtime capability query соответствует [Qt QMediaFormat](https://doc.qt.io/qt-6/qmediaformat.html); используемые tagging APIs описаны в [Mutagen](https://mutagen.readthedocs.io/en/latest/index.html), [MP4](https://mutagen.readthedocs.io/en/latest/api/mp4.html) и [FLAC](https://mutagen.readthedocs.io/en/latest/api/flac.html).

## Index schema

- `library_schema`: version.
- `library_folders`: canonical path (PK), unique scan revision, status, warning.
- `library_tracks`: canonical path (PK), size, mtime_ns, title, artist, album, album_artist, duration, track_no, disc_no, year, genre, cover_url, availability, error, search_key, indexed_at.
- `library_members`: folder/path composite PK и foreign keys ON DELETE CASCADE.

Path одновременно является normalized physical identity; отдельные дублирующие id/normalized_path колонки не нужны.
Индексы: members.path, album_artist/album/disc/track, artist, search_key/path. Foreign keys включаются существующим connection helper.
Library schema version = 1, отдельно от общего PRAGMA user_version. Existing migration не изменялась.
Неизвестная будущая schema/ошибка открытия index отключает Library с понятным сообщением; окно и остальные функции продолжают работать. Автоматического destructive rebuild нет.

## Scan contract

| Случай | Результат |
|---|---|
| New | Stat, чтение metadata, insert и membership. |
| Unchanged | Одинаковые canonical path/size/mtime_ns: теги не читаются; indexed_at и metadata остаются прежними. |
| Changed | Теги перечитываются, index обновляется без изменения accepted playback/очереди. |
| Missing | Запись остаётся с MISSING и playable=false. Возврат того же файла восстанавливает availability. |
| Moved | Новый путь — новый ID; старый остаётся missing. Без content hashing и fuzzy merging. |
| Corrupt metadata/media | ERROR с безопасными fallback полями; остальные файлы продолжают scan. Ошибочные записи можно повторно проверить Rescan. |
| Permission error | Пропущенное subtree помечает известные записи UNAVAILABLE, а не ошибочно MISSING; warning виден. |
| Unsupported after backend change | Известная запись остаётся UNSUPPORTED; существующий файл не объявляется удалённым. Новые неподдерживаемые расширения не добавляются. |
| Removed folder | Удаляется membership; unreferenced index rows удаляются. Музыка, favorites, history и queue не удаляются. |

Пересекающиеся папки сохраняют общую запись, пока остаётся хотя бы один membership.
File symlinks нормализуются; directory symlinks внутри walk не обходятся, чтобы избежать циклов. Symlink-root можно добавить как отдельную папку — он нормализуется к target.
Один плохой filename/symlink loop/Unicode tag не прерывает пакет.
Cancellation кооперативная: между файлами и перед/внутри batch transaction. Старый revision не может записать результат для удалённой или повторно добавленной папки. Конфигурация папок и ожидание SQLite выполняются вне GUI.

## Metadata / artwork

Title/artist/album/album artist, track/disc number, duration, year, genre читаются из ID3, Vorbis/FLAC, MP4 и ASF conventions.
Fallback: filename stem / Unknown Artist / Unknown Album.
Artwork: APIC, FLAC pictures, MP4 covr, Vorbis metadata_block_picture.
Публикуется file:// reference на атомарно записанный PNG в существующем covers cache directory.
Encoded input ограничен 10 MB, изображение — 16 million pixels, итоговая обложка — до 512 px. Library artwork files ограничены бюджетом 128 MiB: при заполнении новые обложки пропускаются, metadata/audio остаются доступны.
Decoded pixmaps принадлежат прежнему CoverLoader; нового pixmap/network cache нет. В UI максимум 32 QIcon representations, как в queue model.
Изменения cover callbacks прежних widgets/CoverLoader не делались; новая model callback использует weakref и isdeleted.

## Findings

Ниже — подтверждённые дефекты, обнаруженные и исправленные при реализации Phase 10; отсутствие прежнего индексатора само по себе не объявлено багом.

### [F-01] HIGH — удалённая и повторно добавленная папка могла принять старый scan
Evidence: числовой revision начинался заново после re-add; scanner проверял только path/revision.
Root cause: повторное использование revision для новой membership конфигурации.
Impact: stale результат мог восстановить удалённые index rows.
Fix: уникальный UUID revision + cancellation + проверка в transaction.
Status: FIXED; отдельные remove/re-add и stale scan tests.

### [F-02] HIGH — filesystem/metadata ошибка могла оборвать пакет
Evidence: Path.resolve на symlink loop, invalid Unicode при SQLite binding; batch содержал несколько файлов.
Root cause: ошибка пути/одной metadata строки выходила за per-file boundary.
Impact: валидные файлы той же папки не публиковались.
Fix: изоляция resolve/stat/read errors, безопасные tag strings и ERROR fallback.
Status: FIXED; corrupt file, symlink loop и Unicode tests.

### [F-03] MEDIUM — missing drive смешивался с permission denied
Evidence: os.walk onerror одинаково трактовал FileNotFoundError и PermissionError.
Root cause: один failed-prefix путь для разных типов ошибок.
Impact: неверная availability и непонятное состояние библиотеки.
Fix: MISSING для отсутствия, UNAVAILABLE для отсутствия доступа, отдельные warnings.
Status: FIXED.

### [F-04] MEDIUM — публикация больших групп блокировала GUI
Evidence: первая реализация группировала 50k tracks и создавала QListWidgetItem в GUI; замер около 244 ms.
Root cause: работа с группами оставалась в UI callback.
Impact: заметная пауза после scan/index load.
Fix: grouping/sorting в snapshot worker, albums/artists model/view; итоговый UI publication около 5 ms.
Status: FIXED.

### [F-05] MEDIUM — empty remote response скрывал смысл Local результатов
Evidence: прежний статус «Ничего не найдено» при уже показанной Local секции.
Root cause: статус remote-only использовался для unified Search.
Impact: противоречивое сообщение при успешном локальном поиске.
Fix: отдельная формулировка отсутствия remote results; Local остаётся при remote error/empty.
Status: FIXED; completion/error/stale tests.

## Library UI

Открывается кнопкой «Библиотека» на главном Search screen; существующая sidebar не переполнена новой кнопкой.
Tracks: cover, title, artist, album, duration, availability; tooltip с полными metadata/path.
Albums: album artist + album; внутри disc/track/title/path order.
Artists: artist groups. Small local albums и artists открывают прежние AlbumView/ArtistView, без remote fetch.
Существующие ArtistView limits сохранены: top tracks 10, album cards 20; все индексированные треки доступны в Library.
Albums >200 tracks открываются в virtualized Library table вместо сотен QWidget. Все строки доступны, действия применяются к выбранному треку; общий album batch UI остаётся на обычной AlbumView.
Folders: add/remove/rescan, persisted list и warnings.
Actions: Play, Play Next, Add to Queue, Favorite, keyboard activation/context menu. Отдельный фильтр показывает no-results.
Loading, scanning/progress, empty library, no folders, scan/index errors и missing/permission status различаются.
Внешний вид дополнительно просмотрен на offscreen screenshot при 1100×680 с Unicode/длинными названиями. Это не проверка настоящего desktop rendering.

## Search integration

Local: NFKC + casefold + whitespace normalization, literal substring по title/artist/album search_key; до 20 результатов.
Remote: прежний YouTube Music, Enter-triggered request, прежние generation/cancellation/error guards.
Unified: отдельная Local tab и Local section перед remote Top Results. В All показаны до 5 local results; remote ranking не меняется.
Dedup: local physical path; local и remote editions не скрываются по похожим title/artist/duration.
Stale handling: отдельные local generations, текущий query MainWindow и coalescing latest pending query. Empty query не читает store и не вызывает бессмысленный remote search.
Ошибки local query отличаются от empty result и допускают retry; remote failure не стирает Local.
Единый search history остаётся прежним: запись при существующей команде unified Search, без истории на каждый введённый символ.

## Queue integration

Play/Next/Add вызывают прежние MainWindow adapter/Phase 9B operations. Resolve remote audio не вызывается для local path.
Сохраняются canonical ID, source path, title/artist/album/duration/cover reference; source=local выводится из ID, без изменения TrackMetadata/snapshot schema.
Restore без autoplay. Missing local queue sources проверяются в worker и показываются как недоступные; play attempt использует прежний безопасный error path.
Удаление folder/обновление metadata не останавливает и не перезапускает accepted source. Уже созданная очередь сохраняет свой payload; Library refresh не переписывает её metadata автоматически.
Confirmed local plays записываются тем же PlayStatsStore ровно один раз на source generation. Favorites — прежняя таблица. Local lyrics получают тот же path; provider order прежний.

## Identity

`local:` + normcase(resolved absolute path). Unicode и .. нормализуются существующим physical identity contract; title/artist не являются ID.
Namespaces local:/youtube:/url:/query: не смешиваются. Файл после move получает новый physical ID; history/favorites старого пути не удаляются автоматически.

## Persistence

Store — существующая SQLite, library schema version 1. Folder config, membership, metadata, availability и first indexed_at сохраняются транзакционно.
Library загружается из index; manual Rescan обновляет наличие и metadata. Watcher/auto-rescan сознательно не введены.
Missing rows сохраняются, пока папка индексируется. Remove folder удаляет только index membership и не затрагивает файлы/другие пользовательские записи.
Physical SQLite corruption не восстанавливается автоматически.

## Performance

Измерено на temporary 1-byte files с fake metadata reader, offscreen Qt, 100 artist groups и альбомами по 10 треков. Первичный/повторный scan — один замер; snapshot/search — медиана трёх; UI — initial model publication/render. Реального аудио/embedded artwork на 50k в этом измерении нет.

| Tracks | Initial scan | Unchanged rescan | Full snapshot + grouping | Search | UI publication | QWidget |
|---:|---:|---:|---:|---:|---:|---:|
| 1k | 45.52 ms | 34.69 ms | 7.79 ms | 0.41 ms | 6.65 ms | 56 |
| 10k | 446.38 ms | 332.61 ms | 77.78 ms | 2.02 ms | 5.02 ms | 56 |
| 50k | 2391.24 ms | 1727.63 ms | 517.00 ms | 8.25 ms | 5.09 ms | 56 |

Unchanged rescan: **0 metadata parses** для всех трёх размеров. Snapshot/grouping и scan происходят вне GUI. Rendering не создаёт QWidget на каждый track/album/artist.

## Files changed

- core/local_library.py — schema/store, path/search normalization, payload и grouping.
- services/library_service.py — metadata/artwork, scan/config/query workers, revisions/cancellation/shutdown и capability filter.
- ui/library_view.py — tracks/albums/artists models, folders, filter/status/actions.
- ui/main_window.py — Library wiring, Local Search, reuse страниц, queue availability и shutdown hook.
- ui/spotify_search_widget.py — Local tab/section, без изменения cover methods.
- ui/queue_view.py — read-only unavailable keys для local queue rows, без изменения queue core.
- tests/test_library_scenarios.py — 63 regression cases.
- docs/phase10-local-library.md — этот отчёт.

## Tests added

Initial/incremental/new/changed/mtime-only/missing/restored/moved; corrupt metadata, Unicode, symlink/loop, overlap folders, folder removal/re-add revision, permissions/drive absence; title/artist/album Unicode search; schema/bad row/future schema isolation; WAV metadata and ID3/FLAC/MP4/Vorbis/ASF tags; artwork bounds/scaling/shared-loader local reply/deleted model; worker thread, latest query, bounded pending tasks, active shutdown/config cancellation; local+remote coexist/error/empty; queue Play/Next/Add/restore missing; Favorites, confirmed stats once, lyrics path and accepted source preservation; reused local Album/Artist pages.
Все данные временные. В тестах нет живого YouTube Music/LRCLIB/Genius; QNetworkReply artwork test читает только temporary file://.

## Validation

| Проверка | Результат |
|---|---:|
| Phase 10 | 63 passed |
| Phase 9B | 53 passed |
| Phase 8 | 31 passed |
| Phase 7 | 19 passed |
| Stats/recommendations | 39 passed |
| Lyrics | 48 passed |
| Search | 26 passed |
| Playback | 26 passed |
| Cover lifecycle | 6 passed |
| Migration | 9 passed |
| Full pytest | 416 passed / 0 failed, 14 subtests |
| compileall | PASS |
| git diff --check | PASS |
| HiDPI 200%, Phase 10 + 9B + 8 | 147 passed |

AST diff подтверждает неизменность PlaylistManager, playback request/EOF/Next, confirmed stats, lyrics fetch и прежних cover methods. Audio engine, recommendation scoring, providers, remote Streamer generations и migration не менялись.

## Remaining risks / manual test required

- Large real library: disk/network-mount latency и настоящая стоимость Mutagen/artwork не измерялись synthetic benchmark.
- Cooperative cancellation не прерывает уже выполняющийся blocking OS read. При зависшем network mount полный выход может ждать возврата worker; unsafe thread termination не используется.
- Runtime Qt capability filter консервативен; нужны проверки конкретных container/codec editions и сравнение со списком на реальной установке VLC/Qt.
- Бюджет local artwork сохраняет старые references и не делает aggressive eviction; после заполнения новые covers пропускаются. Общий legacy covers disk cache этим бюджетом не ограничен.
- Missing detection/metadata freshness обновляются по Rescan. Без watcher изменение файла не отражается мгновенно.
- Нужна ручная проверка removable drive, реальных permissions, metadata variety, embedded artwork, live playback во время scan/remove, slow disk и визуального HiDPI.

## Product decisions

None. Безопасные first-pass policies зафиксированы: manual rescan, без watcher; missing retention пока configured folder остаётся; move создаёт новый ID; local/remote editions показываются отдельно. Файлы не удаляются и теги не редактируются.

## Diff summary

Подсчёт только Phase 10 относительно копий baseline, включая новые файлы: **8 files changed, +1564 / -6 lines**.
