# NUI-01 REPORT — Native UI Foundation & Contract Verification

**Итог: PARTIAL** для полного набора будущих UI-контрактов. Playback/Queue/Tracks foundation и выполненные регрессии проходят; недостающие Library/Undo/provenance контракты перечислены ниже и не подменены UI-логикой.

Дата: 2026-11-04. Репозиторий: LitePlayer. Дизайн Queue Focus, Now Playing и Library не переносился; новых экранов нет.

## Исходное состояние и границы

HEAD перед работой: `f7485adf555afee10539ead88284c1425353504c`.
Исходный dirty status и patch сохранены в `reports/rust_core/nui01/initial-status.txt` и `pre-existing.patch`; побайтовые копии изменённых/неотслеживаемых файлов — `/tmp/liteplayer-nui01-baseline/files`.

До NUI-01 уже изменены README/adapter/main/ui приложения, reducer/types очереди, application_owner/application_tests runtime и run_headless_authority; уже существовали неотслеживаемые UX-Q01.2 report/runner, HTML-прототип, MP3 fixtures и probes. Эти изменения не являются результатом NUI-01. Reset/clean/checkout/rebase/staging/commit не выполнялись.

Graphify был вызван по просьбе пользователя: `list_repositories` вернул `403 no_workspace`, `list_workspaces` — пустой список. Поэтому graph-derived impact/coverage **NOT AVAILABLE**. Фактические зависимости и все места использования изменяемых типов проверялись локальным поиском и компиляцией. Настройки подключения не менялись. Ponytail ограничен локальными изменениями; архитектурные контракты не сокращались ради размера кода.

## Фактическая схема и владельцы состояния

```mermaid
flowchart LR
    Slint[Slint callbacks / local selection and focus] --> Bridge[Bridge: bounded intent channel]
    Bridge --> Adapter[Application worker: authorization and metadata projection]
    Adapter --> Owner[ApplicationOwner: same native control thread]
    Owner --> Reducer[QueueReducer: order / identity / history / revisions]
    Owner --> Native[PlaybackRuntime / Control: generation / transport / EOF / gain]
    Native --> Audio[Engine / FFmpeg / PipeWire]
    Native --> Owner
    Reducer --> Owner
    Owner --> Hub[Hub: SessionSnapshot + bounded event journal]
    Hub --> Adapter
    Adapter --> Projection[Bridge latest Projection]
    Projection --> Refresh[UI refresh: 25 ms while visible / immediate on show]
    Refresh --> Slint
    SQLite[Native SQLite: WAL / bounded keyset pages / FTS] --> LibraryWorker[Separate library worker / SearchService]
    LibraryWorker --> Projection
    Adapter --> LibraryWorker
```

- `QueueReducer` — единственный владелец occurrence order, accepted/pending, history, detached continuation, revision и проверок stale identity/revision. Повторные треки различаются `QueueEntryId`; track/item ID не заменяет occurrence ID. Ёмкость очереди и истории — 256.
- `PlaybackRuntime::Control` — владелец playback state, native generation/media epoch, presentation position, duration/capabilities, failure, volume/muted и EOF. `ApplicationOwner` связывает эти факты с accepted occurrence; устаревшие generation/media epoch не публикуются как текущая позиция.
- `ApplicationOwner` работает на том же native owner thread. Команды получают receipts с exactly-once outcome; события имеют sequence, журнал ограничен 64 событиями, переполнение требует `ResyncRequired`, а `ack` не равен чтению.
- `Application` — worker с очередью команд 32; `Bridge::send` использует `try_send`, UI не ждёт receipt. Adapter хранит occurrence → metadata/source binding, выполняет существующие политики Play Now/Next и Previous, отправляет операции владельцам. Это не вторая очередь.
- `LibraryReader` и `SearchService` выполняются на отдельных workers; SQLite-запросов в Slint callback нет. Первичная проверка/создание БД в `main` происходит до запуска UI event loop, scan — на отдельном потоке.
- UI хранит только проекцию, поиск/выделение/фокус/drag feedback/scrub preview и измерения. Присвоение Slint properties не вызывает пользовательские callbacks. Progress и transport читаются из snapshot, а не рассчитываются UI.

## Уже существовавшие контракты

### Playback

`SessionSnapshot` уже передавал accepted/pending occurrence, native generation, queue revision, transport, position, DurationKnowledge, can_seek, failure/unknown, remote phase и retirement. `QueueRow::item` содержит title/artist/album/duration/artwork availability; `current` находится по accepted occurrence и сохраняется при detached current. Источник различим через реальную `QueueEntry` (local/remote и canonical/selected/representation identity). Происхождение уровня album/playlist context отдельно не моделируется.

`playback_label` проверяет unknown/failure/pending и совпадение accepted/native generation. Ошибка native playback — `session.failure`; `Projection.error` — отдельная последняя ошибка команды/адаптера, она не является playback state machine.

UI visibility не выдаётся за факт ядра: visible читается из окна, released — из отсутствия окна. Hide/close не отправляет Stop; release уничтожает окно, сохраняя Application/SessionHost. Show сначала создаёт/обновляет окно из свежего Bridge snapshot, затем показывает его. Hidden UI не получает периодические refresh, но owner и библиотечные workers продолжают работать.

### Queue

Identity-addressed Replace/Play/Remove/Reorder, queue revision и stale rejection уже есть в SessionCommand/QueueReducer. Drag формирует только intent и identity anchors; полная permutation строится адаптером и принимается владельцем. Current, previous entries и waiting entries хранятся в одной authoritative order; история не выводится из позиции строки.

Оба существующих списка Slint используют `ListView` с `for` delegate. Видимые строки создаются по viewport, а не на все записи; это штатный контракт [Slint ListView](https://docs.slint.dev/latest/docs/slint/reference/std-widgets/views/listview/), также проверенный по установленному Slint 1.18.1. Число реально созданных визуальных delegates отдельно не измерялось. Увеличение доменной ёмкости свыше 256 этим этапом не разрешалось.

### Library

Native SQLite schema содержит items/artists/albums/effective credits/representations/locations/roots/overrides/FTS, но **не playlists**. Legacy Python backend не подключается к native UI.

- `LibraryReader::page(Sort, limit, cursor)` — до 100 записей, keyset pagination, детерминированный tie-breaker по ID, snapshot transaction, cursor содержит revision/sort; изменившийся revision или sort отвергается.
- Sort: Title, RecentlyAdded, Album(AlbumId), Artist(ArtistId). Album/Artist одновременно задают фильтр.
- `detail(ItemId)` — транзакционно согласованная детализация и artwork reference, без декодирования изображения.
- FTS-поиск учитывает поля/нормализацию/ранжирование, Cancellation и latest generation; его результаты ограничены 100, сквозной pagination поиска нет.
- `artists(prefix, limit)` и `albums(prefix, limit)` дают стабильные IDs и ограниченную выборку, но не cursor pagination.
- Slint хранит одну страницу до 100 summaries через Arc; смена поиска не копирует медиатеку. Stale search publication отбрасывается по generation, UI дополнительно проверяет wanted generation перед выбором/drag.

## Подтверждённые пробелы и исправления

1. **История/continuation не доходили до UI.** В SessionSnapshot добавлены `history` (точная копия ограниченной истории reducer, oldest first) и `next_occurrence` (результат `QueueReducer::next_candidate`, включая detached current). UI не выбирает successor самостоятельно.
2. **Volume/mute отсутствовали в product snapshot.** Добавлены native owner targets `volume` и `muted` из `Control::snapshot`. Они не объявлены фактом применения device gain. Native validation/SetVolume/SetMuted не менялись; новые виджеты или product write-команды громкости не добавлялись. `SessionSnapshot` сохраняет PartialEq, но больше не Eq из-за f32; фиктивного округления/дублирующего volume owner нет.
3. **Displayed revision терялась при queue edit.** Remove и DragQueue передают expected_revision из показанной проекции. Remove проверяется reducer; DragQueue проверяется до построения permutation и повторно reducer. Library DropAt сохраняет revision через асинхронную авторизацию и проверяет её перед mutation. Обычные Append/PlayNext сохраняют существующее действие относительно актуальной очереди.
4. **Исчезнувшая цель drop.** Callback больше не может трактовать отсутствующую строку как append либо panic на нижней половине drop: обе стороны отвергаются до команды.
5. **Повторные копии queue metadata на каждом tick.** Adapter раньше собирал новый Vec с клонами metadata каждые 10 ms; Bridge и displayed projection клонировали его ещё раз, UI форматировал строки для сравнения каждые 25 ms. Теперь rows хранятся в immutable Arc<Vec<QueueRow>>, заменяются только при изменении identities/order/metadata; UI переиспользует Slint model при том же Arc и accepted identity. Сравнение ограничено 256 строками. Order/history ID vectors и scalar current metadata остаются bounded snapshots; специализированных кешей/scheduler/model framework нет.
6. **Track → Album → Artist требовал сопоставлять labels.** `ItemDetail` теперь отдаёт effective album_id/artist_ids/album_artist_id в той же read transaction; `AlbumSummary` содержит artist_id. Overrides меняют ссылки согласованно с effective metadata. Новые музыкальные сущности/миграции не добавлялись.

## Регрессионные проверки

- `adapter::nui01_contract_tests`: duplicate track с разными occurrence IDs, 100 position ticks с тем же Arc, реальное изменение Arc при reorder/metadata update; stale queue revision и устаревшие успешные/ошибочные search publications.
- `ui::ux_q02_drag_and_drop`: displayed revision 42 в Remove/DragQueue/DropAt, отсутствующая цель drop с обеих сторон, отсутствие исходящих команд при обновлении проекции; Slint model identity сохраняется при position tick, playing flag/title меняются при смене accepted occurrence.
- Library: effective links → paginated Album/Artist tracks, album → artist ID, сохранение ItemId и смена ссылок после overrides.
- Существующий native PCM harness усилен проверкой реальных volume/mute targets до открытия аудио (0.25/true, затем восстановление 1.0/false), history после A → B → C/replay/Previous и next occurrence после удаления/reorder detached current. Oracle PCM и gapless assertions сохранены.
- Существующий playback lifecycle runner расширен параметром platform; проверяет history, volume/mute, реальный UI title после восстановления и 10 повторных hide/show циклов в каждом режиме. Сценарии Playing → Paused → Playing, Ended → Play, автоматические A → B → C, Add/PlayNext/PlayNow и late EOF сохранены.

## Проверки и результаты

| Проверка | Фактический результат |
|---|---|
| Baseline до изменений | App 22/22, Library 22/22, QueueReducer 22/22 PASS |
| Slint/application после изменений | 26/26 PASS, включая 4 новых NUI-01 tests |
| Library | 23/23 PASS, включая effective identity navigation |
| QueueReducer | 22/22 PASS; исходный reducer не изменён |
| Core / Audio / Engine | 126/126 PASS (unit + integration) |
| Runtime обычные lib tests | 71 PASS, 24 ignored по существующим annotations |
| Runtime ignored tests, отдельно с private PipeWire | native_finite_terminal_races, native_pause_races, native_pause_failure_policy: 3/3 PASS |
| Native authority PCM | 45/45 cases PASS: независимое accepted/reference сравнение, identity/EOF/history/gapless, receipts/events/resources |
| X11 lifecycle | visible / hidden / released PASS, 10 hide/show циклов в каждом режиме |
| Wayland lifecycle | visible / hidden / released PASS, 10 hide/show циклов в каждом режиме; это исполненная Wayland-проверка, не экстраполяция X11 |
| Stale UI Remove в реальном продукте | PASS в каждом из 6 platform/mode запусков: hidden projection → add → Remove с предыдущей revision → StaleRevision; order/revision остаются после Add |
| Python runner / Git whitespace | py_compile и git diff --check PASS |

Всего обычных Rust tests в перечисленных пакетах: **268 PASS**; отдельно 3 live race tests и 45 PCM cases. 24 ignored в обычном runtime запуске не объявлены исполненными: из них отдельно выполнялись указанные live tests и headless_authority в 45 процессах. Не заявляется полная квалификация всех ignored/remote/device/multi-hour workloads.

PCM запуск использовал заново собранный текущий Rust test executable. Обёртка run_headless_authority при `--binary` намеренно пишет `PARTIAL_DEVELOPMENT_RUN`, даже когда все 45 cases проходят: build/isolation certificate не запускается этой веткой. Это сохранённый статус обёртки, не ошибка PCM; сертификат production не заявляется.

Evidence:

- `reports/rust_core/nui01/rust-tests/results.json` и отдельные test logs (174 PASS без Library/runtime).
- `reports/rust_core/nui01/library-tests.txt` (23 PASS), `runtime-unit/tests.txt` (71 PASS), `runtime-races/results.json` (3 PASS).
- `reports/rust_core_migration_gate_review/rcg01/runs/rcg02-20261104T184458-0d599f/`: executions.json, PCM/reference files, receipts/events и resource results для 45 cases.
- `reports/rust_core/rcg07-native-slint/nui01-x11-final/` и `nui01-wayland-final/`: result.json, application trace/execution/binary hashes для каждого режима. Предварительные nui01-x11/nui01-wayland также прошли, но финальная версия runner добавляет stale Remove regression.
- `reports/rust_core/nui01/summary.json`: сводка проверок и ссылки на evidence. Reports игнорируются Git и не входят автоматически в коммит.

Реально выполненные команды сборки/проверки:

```sh
# Baseline, до правок:
cargo test -p liteplayer-queue -p liteplayer-library -p liteplayer-app --features liteplayer-app/rcg07-tests
# cwd для baseline: native/

cargo check --manifest-path native/Cargo.toml -p liteplayer-app --tests --features rcg07-tests
SLINT_STYLE=fluent cargo test --manifest-path native/Cargo.toml -p liteplayer-app -p liteplayer-library -p liteplayer-queue -p liteplayer-runtime -p liteplayer-core -p liteplayer-audio -p liteplayer-engine --features liteplayer-runtime/diagnostics,liteplayer-app/rcg07-tests --no-run --message-format=json
SLINT_STYLE=fluent cargo build --manifest-path native/Cargo.toml -p liteplayer-app --features rcg07-tests
python3 tests/qualification/run_headless_authority.py --binary native/target/debug/deps/liteplayer_runtime-f979fdb1332bae82
SLINT_STYLE=fluent python3 tests/qualification/run_playback_lifecycle.py --binary native/target/debug/liteplayer-app --platform x11 --label nui01-x11-final
SLINT_STYLE=fluent python3 tests/qualification/run_playback_lifecycle.py --binary native/target/debug/liteplayer-app --platform wayland --label nui01-wayland-final
python3 -m py_compile tests/qualification/run_playback_lifecycle.py
git diff --check
git apply --reverse --check reports/rust_core/nui01/nui01-only.patch
```

Test executables получены из Cargo compiler-artifact JSON и исполнены непосредственно с `--test-threads=1`; точные команды сохранены в rust-tests/results.json. Runtime lib и live race binaries запускались Python orchestration внутри существующего `isolated_pipewire.Server`, с его private env и watchdog. Их команды записаны в runtime-unit/result.json и runtime-races/results.json. Unit Library binary: `native/target/debug/deps/liteplayer_library-990d9b892c4ab3c0 --test-threads=1`.

Один промежуточный build выявил превышение recursion limit существующего большого json! после добавления diagnostic fields. Новые поля добавлены в response после исходного macro; лимит компилятора не увеличивался. Финальные build/test/product runs успешны.

## Performance и пределы доказательства

Новых scheduler/cache/dependencies нет. Удалены подтверждённые повторные deep clones строк очереди при progress tick; тест доказывает переиспользование Arc на 100 ticks и Slint model при неизменном составе. Это проверка аллокационной структуры, **не benchmark ускорения**. Сравнительный latency/CPU/RSS baseline этого этапа не снимался; Отсутствие latency/CPU/RSS регрессии сравнительными измерениями не доказано; длительности тестов не используются как performance benchmark. Понижение latency/RSS не заявляется. Runtime race/PCM resource checks проверяют исходные fd/task/shutdown ограничения.

## Git: точные файлы и hunks для безопасной фиксации

HEAD в конце тот же: `f7485adf555afee10539ead88284c1425353504c`. Список NUI-only hunks с точными диапазонами находится в `reports/rust_core/nui01/hunks.json`; `nui01-only.patch` построен относительно сохранённого исходного dirty tree, а не HEAD. Reverse --check подтверждает соответствие patch текущему дереву без изменения файлов.

| Файл | Только изменения NUI-01 |
|---|---|
| native/liteplayer-app/src/adapter.rs | QueueRow equality/Arc projection, revision-bearing intents/guards, project_queue, 2 contract tests |
| native/liteplayer-app/src/ui.rs | revision в callback, отсутствующая drop target, Arc/model reuse, адаптация существующих patterns к новым полям, 2 contract tests |
| native/liteplayer-app/src/main.rs | диагностические history/next_occurrence/volume/muted/UI title; исходный JSON сохранён |
| native/liteplayer-runtime/src/application.rs | snapshot history/next/levels и defaults; Eq → PartialEq из-за native f32 |
| native/liteplayer-runtime/src/application_owner.rs | только projection полей из reducer/native, без изменения execute/EOF/gapless |
| native/liteplayer-runtime/src/qualification/application_tests.rs | только дополнительные assertions native levels/history/detached continuation |
| native/liteplayer-library/src/identity.rs | effective navigation IDs в существующих read types |
| native/liteplayer-library/src/store.rs | транзакционное чтение ID links и album artist_id |
| native/liteplayer-library/src/tests.rs | 1 navigation/override regression |
| tests/qualification/run_playback_lifecycle.py | platform option, current/history/levels restoration, 10 циклов, stale Remove |
| docs/architecture/nui-01-native-ui-foundation.md | новый NUI-01 report и migration contract |

Application adapter/main/ui, application_owner, application_tests и lifecycle runner уже содержали изменения других этапов. Не использовать `git add .` или полное staging этих файлов для отдельного NUI-коммита. Сначала нужно сохранить отдельным согласованным baseline предыдущие изменения; затем применять/фиксировать task-only patch. Library files, application.rs и этот report до работы не были dirty. Ничего не staged/committed автоматически.

`preserved-pre-existing.json` подтверждает побайтовую сохранность нетронутых исходных файлов: QueueReducer/types, app README, previous report, HTML, MP3 fixtures/probes, EOF probe и run_headless_authority. Смешанные исходные файлы сохранены отдельно и доступны для сравнения через task-only patch.

## Остаточные границы для переноса прототипов

- Compact Queue/Queue Focus могут читать bounded queue projection, accepted/pending/current, history, next occurrence и revision; выделение/фокус остаются локальными. Идентичность — occurrence, а не индекс/название/ItemId.
- Now Playing может читать current metadata/artwork flag, transport, position/duration/can_seek, native level targets, real source identity и playback failure. Изображение artwork, product volume setters и визуальная компоновка не реализованы.
- Undo и происхождение manual inserts/context continuation не моделируются текущим доменом как отдельные сущности; нельзя подменять их независимой UI-моделью. Эти части Queue Focus пока не готовы.
- Library Tracks пригоден для bounded виртуализированных страниц. Полный future Library остаётся ограничен: нет native playlists; нет cursor pagination Albums/Artists/FTS results, общего произвольного sort/filter и album detail-by-ID API. Добавлены только необходимые существующим сущностям identity links. Редактор playlists, новая модель изданий и рекомендации намеренно не создавались согласно заданию.
- Volume/muted — подтверждённые owner targets, а не акустическая/device гарантия. Acoustic/device output и многочасовой endurance этим этапом не квалифицируются.
- Graphify impact/linked-test coverage недоступен из-за пустого списка workspaces. Уменьшение количества строк кода и изменение архитектурных контрактов ради него не выполнялись. Ускорение/RSS improvement без сравнительного benchmark не заявляются.
