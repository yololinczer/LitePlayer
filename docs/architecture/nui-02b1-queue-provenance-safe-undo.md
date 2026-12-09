# NUI-02B1 REPORT — Queue Provenance & Safe Undo

**PASS_NUI_02B1.** Реализованы occurrence provenance и bounded strict-fence Undo v1. Финальные проверки: 283 обычных Rust tests и 11 doctests, 3 live native race tests, 68 native PCM cases, 6 новых Undo UI runs и 6 прежних lifecycle runs — PASS. Это результат этапа B1, не production qualification certificate всего проигрывателя.

Дата задания: 2026-11-04. Основание: `docs/architecture/nui-02-queue-domain-contracts.md`, PASS_NUI_02A и утверждённая семантика B1. Исходный/итоговый HEAD: `f7485adf555afee10539ead88284c1425353504c`. Все результаты ниже получены на фактическом коде; skipped/ignored проверки не объявляются исполненными.

## 1. Изменения по файлам и границы

| Файл | Изменение B1 |
|---|---|
| `native/liteplayer-runtime/src/queue_edits.rs` (новый) | Типы origin/activation/conflicts, playback fence, owner-side metadata, bounded inverse records, 14 unit tests |
| `native/liteplayer-runtime/src/lib.rs` | Подключение private модуля |
| `native/liteplayer-runtime/src/application.rs` | Readonly snapshot fields; origin-aware replacement/insertion и revision/token Undo API; typed Edit rejection |
| `native/liteplayer-runtime/src/application_owner.rs` | Согласованная публикация bindings/origins; запись/проверка/исполнение inverse; invalidation и native activation cause |
| `native/liteplayer-queue/src/reducer.rs` | Два узких атомарных inverse primitives для waiting reinsertion и удаления insertion group, включая detached continuation |
| `native/liteplayer-app/src/adapter.rs` | Origin manual actions и resolved context; Undo bridge; retention metadata только для owner-retained IDs |
| `native/liteplayer-app/src/ui.rs` | Readonly origin/waiting/availability; Undo callback с показанными revision/token; 1 новый Slint contract test |
| `native/liteplayer-app/src/main.rs` | Управляющий Undo intent и diagnostic readonly fields для интеграции |
| `native/liteplayer-runtime/src/qualification/queue_edits_cases.rs` (новый) | 23 application/native сценария, реальный AlbumId и source-retention probe |
| `native/liteplayer-runtime/src/qualification/application_tests.rs` | Подключение новых cases/ожидаемых identity sequences; прежний PCM save oracle побайтно сохранён |
| `native/liteplayer-runtime/src/qualification/slint_tests.rs` | Пустой legacy origins в существующем ResolvedQueue fixture |
| `tests/qualification/run_headless_authority.py` | Добавлены 23 case names перед прежними 45; validate oracle побайтно сохранён |
| `tests/qualification/run_queue_undo.py` (новый) | X11/Wayland visible/hidden/released Undo, duplicate, multiple, pause/resume и recreate UI |
| Этот отчёт | Контракты, исполненные проверки, evidence и отдельный patch |

QueueReducer остаётся единственным владельцем order/next/history. Существующие тела reduce/apply/EOF/adopt не переписаны. `MAX_QUEUE=256`, ingress, remote request budget и журнал событий не увеличены. Inverse records не содержат QueueReducer/native snapshots. Нет lazy provider, Redo, playlist subsystem или второго playback state machine. HTML Queue Focus не переносился.

Graphify `list_workspaces` вернул `[]`: graph analysis **UNAVAILABLE**. Выполнен локальный dependency/call-site audit: Slint → Adapter → SessionHandle → ApplicationOwner → QueueReducer/Native → readonly snapshot. Источники изменений и затронутые тесты проверены по коду. Данные проекта в Graphify не загружались. Ponytail ограничен локальной повторно используемой выборкой next occurrence после подтверждения функциональности; архитектурные guards и контракты ради сокращения кода не удалялись. Сравнительное ускорение не заявляется.

## 2. Provenance contract

`QueueEntryId` идентифицирует occurrence, даже если canonical/selected ItemId и representation совпадают. `InsertionOrigin` хранится в authoritative owner metadata по этому ID: `UnspecifiedLegacy`, `PlayNow`, `PlayNext`, `Append`, `Drop`, `Album { album_id, library_revision }`. Album identity относится к выбранной native Library; положительный ID и неотрицательная revision проверяются. Membership/context должен сообщать авторизованный resolver, а не UI label.

Media identity/binding, insertion origin и `ActivationCause` — отдельные факты. Смена позиции/Play Now существующей occurrence не превращает её insertion origin в PlayNow. Activation cause публикуется после native acceptance/adoption: PlayNow, Next, Previous, AutomaticContinuation, Replay или UnspecifiedLegacy. Pending opening не выдаётся за accepted current.

`current_origin` берётся по accepted occurrence, `next_origin` — по результату существующего authoritative next selection. Waiting projection исключает current/pending/history и не участвует в выборе следующего трека. Origin не выводится из позиции, имени альбома, пути или media ID. Старые API без origins создают явный `UnspecifiedLegacy`. Существующий origin нельзя незаметно заменить; неверный/повторный supplied ID отклоняется.

Пример native test: native Library сканирует три representation и присваивает им один настоящий AlbumId через Album/AlbumArtist overrides. Проверяется разрешение identity/representation. Очередь альбома A получает этот ID; ручной Play Next B использует ту же representation, что один из элементов A, но новый occurrence ID. После A₁ → Manual B → A₂ origin возвращается к Album. Дополнительно Play Now существующей album occurrence меняет activation cause, сохраняя Album insertion origin. Это материализованный контекст, не новый StartAlbum screen или lazy continuation.

Source bindings и origins сначала валидируются и подготавливаются; публикуются только после успешной reducer mutation. Для удалённой waiting occurrence inverse хранит её точный origin и прежний разрешённый binding. При Undo они возвращаются вместе. Исторические/detached accepted origins сохраняются, пока нужны существующей navigation model. Hide/release/show не затрагивает эти данные; сохранение между перезапусками приложения не добавлялось.

## 3. Undo contract и допустимость

Undo адресует последний owner-issued edit token и текущую displayed queue revision. После успешного Undo предыдущая запись становится head при новой revision. Повторное использование consumed token запрещено. Redo не создаётся.

| Операция/событие | Undo v1 |
|---|---|
| Append / Play Next новых waiting occurrences | Inverse удаляет точные inserted IDs; группа применяется атомарно |
| Remove waiting | Inverse возвращает точный payload, source и origin между прежними соседями |
| Reorder waiting | Inverse хранит ID permutation и исходную защищённую границу |
| Перемещение выбранной waiting group | Поддерживается как существующая полная Reorder permutation; отдельного group command/UI не добавлено |
| Remove current/pending/history; произвольный Replace/Drop | Не записывается; успешная queue mutation сбрасывает прежний stack |
| Play Now / Next / Previous / EOF / replay / Stop / Shutdown | Старые tokens инвалидируются |
| Native generation/media epoch/accepted/pending boundary/exit меняются | Старые tokens инвалидируются даже без изменения queue revision |
| Pause/Resume того же accepted boundary | Сохраняет stack; native integration проверена |
| Seek | Stack сбрасывается при принятом owner Seek intent до native landing, в том числе если native затем отклонит Seek |
| Ошибка mutation до reducer commit | Queue/bindings/origin/stack не публикуются как успешная mutation |

Seek выбран консервативно: запрещено успеть применить старое Undo между отправкой seek и новым epoch. Отказ ingress до принятия Seek intent не является playback transition. Successful paused Seek и последующая недоступность Undo выполнены на настоящем native runtime.

Fence включает accepted occurrence/generation/media epoch/source revision, pending occurrence/intent/generation, native generation/epoch и logical exit count. Position, volume, mute и обычный paused state не входят. Проверяются revision, head token, payload identity, waiting admissibility, anchors и source. Для detached current сохраняется прежний continuation cursor; Reorder inverse проверяет исходный movable frontier, а не пытается вычислить его из изменённой перестановки.

## 4. Atomicity и failure handling

ApplicationOwner сериализует intent с существующим prepared successor revoke/commit barrier. Если revoke выигрывает, Undo может изменить waiting queue; если native commit уже выиграл, accepted fence меняется и прежний token отвергается. Undo не вызывает Open/Seek/Pause/Resume и не возвращает старую историю, transport или native generation.

Inverse primitives используют краткоживущий validation clone, публикуемый только при успехе. Это существующий atomic reduction подход, а не retained Undo snapshot. Restore проверяет соседство обоих anchors без приблизительного fallback. Group removal целиком валидируется, включая counter exhaustion и duplicate IDs. Revision монотонна: single edit/reorder повышает её на один; inverse удаления insertion group может повысить на число внутренних removals, с одной внешней публикацией. Queue capacity остаётся 256.

`CommandRejection::Edit(EditRejection)` различает StaleRevision, TokenNotCurrent, PlaybackChanged, InvalidAnchor, MissingOccurrence, NotWaiting, Capacity, MissingSource, IdentityChanged, InvalidProvenance, RetentionBudget и Unknown. Reducer errors также остаются типизированными Queue rejections. При ошибке нет частично восстановленных order/source/origin/history. Fence invalidation может освободить устаревшие inverse leases и обновить availability, не изменяя queue.

Сохраняются уже авторизованные BoundLocal/Remote bindings; UI/owner Undo не выполняет новое filesystem/network разрешение. Legacy automatic local сохраняет прежнюю политику проверки при последующем open. Remote occurrence без binding даёт MissingSource. Remote source payload при восстановлении дополнительно проверяется против существующего общего request budget. Binding expiry/network доступность на будущей активации подчиняются прежней native policy.

## 5. Unit/application проверки

Сначала выполнены inverse unit tests, затем native/application и UI проверки. Финальный повтор выполнен на собранных текущих binaries.

| Проверка | Результат / evidence |
|---|---|
| Core/Audio/Engine/Library/Queue | 171 обычный test + 11 doctests PASS; `reports/rust_core/nui02b1/logs/*core-final.log` |
| App/Slint contracts, включая прежние NUI-01 | 27 PASS; `logs/*app-final.log` |
| Runtime ordinary | 85 PASS, 24 ignored; `runtime-sealed/ordinary/tests.txt` |
| QueueEdits subset (входит в 85) | 14 PASS; `logs/*unit-sealed.log` |
| Предыдущий NUI-02A reducer audit example | 32 PASS: повтор 22 queue tests + 10 audit cases; `logs/*audit-regression.log` |
| 3 live native race tests отдельно | finite terminal races, pause races, pause failure policy PASS; `runtime-sealed/results.json` |
| Product build / runtime all-features tests compile | PASS; `logs/*product-sealed.log`, `logs/*all-features-check.log` |
| Python syntax / whitespace / task patch applicability | PASS; `verification.json` |

14 inverse unit tests покрывают immutable/legacy origins, duplicates, group insertion/reorder, multiple Undo, stale/non-head/repeated token, missing anchor/source/occurrence, capacity, changed payload, nonwaiting edits, bounded leases/bytes, shared projection, detached continuation и atomic duplicate/counter errors. Missing anchor/capacity/vanished target defensive cases моделируют несогласованное состояние в unit tests: обычный strict owner lineage часто инвалидирует token раньше. Они не выдаются за публичные native операции с невозможным interleaving.

Всего без повторов: **283 обычных tests + 11 doctests** в перечисленных пакетах. 24 ignored runtime cases не объявляются целиком исполненными: отдельно выполнены только три названных races и headless_authority в 68 процессах.

## 6. Native PCM, EOF/gapless и UI regression

Финальный native evidence: `reports/rust_core_migration_gate_review/rcg01/runs/rcg02-20261104T212705-d0e736/`. Test binary SHA256: `02f57fbaa36f17dd7201783b632e065d4cf4c75936ebec9bf5aba0a0995a3cdb`.

**68/68 PASS_CASE**, из них все 45 прежних cases и 23 новых. Прежний accepted/reference PCM oracle не изменён: во всех случаях `different_frames=0`, accepted bytes совпадают с независимым reference, overflow отсутствует. Проверены generation/epoch identity, receipts, EOF, gapless adoption, Previous/history, Stop/Shutdown и FD/task bounds. Реальное Undo во время Playing сохраняет generation/history и монотонную позицию, после него A → B → C завершается с полным PCM совпадением. Restored pinned source действительно воспроизводится; не ограничились сравнением проекции.

Новые cases: playing Undo; 8-record/FD budget; detached cursor; album origin/PlayNow; pinned binding restore; Previous/replay invalidation; commit-wins rejection; album/manual gapless continuation; remove; reorder; group; multiple; duplicate; EOF; Next; pause/resume; Seek; stale revision; PlayNow; Stop; missing remote binding; prepared-revoke Undo.

Обёртка `run_headless_authority.py --binary` штатно записывает `PARTIAL_DEVELOPMENT_RUN`, `production_certificate=false`: этот режим пропускает build/isolation certification branch. Это сохранённый статус обёртки при 68 успешных cases, а не выдаваемый здесь production certificate.

| Backend | Новый Undo runner | Прежний lifecycle runner |
|---|---|---|
| X11 | visible/hidden/released PASS | visible/hidden/released PASS, по 10 hide/show циклов |
| Wayland | visible/hidden/released PASS | visible/hidden/released PASS, по 10 hide/show циклов |

UI evidence: `reports/rust_core/rcg07-native-slint/nui02b1-{undo,lifecycle}-{x11,wayland}-sealed/`. Undo runner проверяет readonly origin/availability, показанный token/revision, Remove/Undo, несколько Undo, duplicate occurrence и отмену Append, Pause/Resume. В hidden/released Undo выполнен во время Playing; отдельно token переживает release → recreate → Slint Undo callback. Старый lifecycle runner сохранён побайтно и повторно проверяет EOF/replay/history, levels, stale hidden Remove. UI не хранит origin map/Undo stack: только текущую owner projection и callback parameters.

Основные команды воспроизведения (из корня проекта):

```sh
cargo test --manifest-path native/Cargo.toml -p liteplayer-core -p liteplayer-audio -p liteplayer-engine -p liteplayer-library -p liteplayer-queue
cargo test --manifest-path native/Cargo.toml -p liteplayer-queue --example nui02_audit
SLINT_STYLE=fluent cargo test --manifest-path native/Cargo.toml -p liteplayer-app --features rcg07-tests
cargo test --manifest-path native/Cargo.toml -p liteplayer-runtime --features diagnostics --no-run --message-format=json
cargo check --manifest-path native/Cargo.toml -p liteplayer-runtime --all-features --tests
SLINT_STYLE=fluent cargo build --manifest-path native/Cargo.toml -p liteplayer-app --features rcg07-tests
python3 tests/qualification/run_headless_authority.py --binary native/target/debug/deps/liteplayer_runtime-dda0c680792b58d7
SLINT_STYLE=fluent python3 tests/qualification/run_queue_undo.py --binary native/target/debug/liteplayer-app --platform x11 --label nui02b1-undo-x11-sealed
SLINT_STYLE=fluent python3 tests/qualification/run_queue_undo.py --binary native/target/debug/liteplayer-app --platform wayland --label nui02b1-undo-wayland-sealed
SLINT_STYLE=fluent python3 tests/qualification/run_playback_lifecycle.py --binary native/target/debug/liteplayer-app --platform x11 --label nui02b1-lifecycle-x11-sealed
SLINT_STYLE=fluent python3 tests/qualification/run_playback_lifecycle.py --binary native/target/debug/liteplayer-app --platform wayland --label nui02b1-lifecycle-wayland-sealed
```

Runtime ordinary и три live races запускаются с `--test-threads=1` в существующем private `isolated_pipewire.Server`; точные commands/hash/returncode сохранены в `runtime-sealed/results.json`. Cargo-generated executable suffix зависит от feature set/toolchain; при пересборке следует брать путь из compiler-artifact JSON. При запуске native wrapper путь копируется в content-addressed cache и проверяется SHA256.

## 7. Performance/RAM и source-retention budget

Выбран лимит **8 inverse records и 64 KiB charged record/source payload**. Запись поверх лимита по одному record не удерживается; успешный edit остаётся успешным, Undo недоступен с RetentionBudget. При суммарном переполнении вытесняются самые старые records. Stop/Shutdown/fence invalidation освобождают удержание.

Измерения на текущей сборке: `size_of<Record>=56`, `SavedOccurrence=704`, `QueueEntry=136` bytes; 8 синтетических local removal records charged 10 720 bytes. Native pinned-source probe: 9 независимых FD leases после вставки, **8** после девятого Remove/eviction, **0** после Stop; 8 records charged **11 608** bytes. Нельзя сохранять более восьми удалённых source leases. Source retention тестирует настоящие pinned descriptors, не только счётчик записей.

Charged budget консервативно учитывает record/vector capacity, payload/path/request lengths и source structs; это не точный allocator/RSS cap и не размер открытого media файла. Adapter cache ограничен живой очередью 256 + максимум 8 retained removed IDs + detached accepted (до 265), без второго Undo stack. Origins/waiting projections immutable Arc; progress ticks переиспользуют их, не перестраивают queue model. Полный Reorder остаётся bounded permutation до 256, как ранее; прежние quadratic validation paths не скрывались увеличением capacity.

В коротких GUI сценариях FD/thread count до/после одинаков: X11 46–47 FD/12 threads, Wayland 49–50 FD/11 threads. RSS delta в этих samples +8…+696 KiB; PSS зависит от shared mappings. Подробные before/after samples, timestamp и CPU ticks: `metrics.json`. Сравнительный latency/CPU benchmark старой/новой сборки не выполнялся; ускорение, уменьшение RAM и отсутствие любых долгосрочных allocator effects не заявляются. Локальное Ponytail упрощение убрало повторный lookup одного и того же next occurrence; регрессии поведения/ресурсных bounds не выявлены.

## 8. Остаточные риски и пределы

- История Undo session-local; перезапуск приложения не восстанавливает её или provenance. History navigation по прежнему контракту не является event log.
- Внешний resolver обязан выдавать стабильные свежие occurrence IDs. Существующая система не имеет глобального tombstone ledger; обычный adapter использует монотонный allocator. Payload/fence/lineage guards защищают Undo от применения к другой живой occurrence.
- Реальные AlbumId доступны в origin-aware resolved context API; отдельного album-start UI в этом этапе нет. Resolver отвечает за истинность заявленного контекста.
- Remote missing-binding и request-budget guards проверены; live credential expiry/network renewal при Undo, GPU rendering, акустика и multi-hour soak не выполнялись. Native PCM и software Slint X11/Wayland выполнены.
- Defensive missing-anchor/capacity unit tests не заменяют отдельную qualification всех remote/device workloads. Сравнительный performance benchmark и повторный 100k Library pagination audit B1 не проводились; library pagination не менялась.
- Групповое перемещение поддерживается существующим domain permutation API; новый multi-selection drag UI не добавлен.

## 9. Безопасный Git patch и сохранность

`reports/rust_core/nui02b1/nui02b1-only.patch` содержит только B1 delta относительно сохранённого исходного **dirty** дерева, включая этот отчёт. Он не заменяет прежние изменения полным HEAD diff. `hunks.json` отмечает файлы со смешанными изменениями и точные hunk ranges. Для применения на другой checkout сначала нужен тот же исходный baseline; patch не предназначен для чистого HEAD без прежних этапов.

В `reports/rust_core/nui02b1/` сохранены initial status/HEAD, `pre-existing.patch`, SHA256 и baseline copies. 17 исходных файлов, которых B1 не касался, остались побайтно прежними, включая NUI-01/NUI-02A/UX reports, HTML, library changes, Queue types, app README, старые runners/probes/fixtures. В 8 исходно изменённых файлах добавлена B1 delta; два прежде чистых tracked файла и три новых implementation/test files перечислены в patch. PCM `save` и Python `validate` тела совпадают побайтно; прежние 45 native cases сохранены в прежнем порядке. Доказательство: `preservation.json`.

`git apply --reverse --check` проверяет task patch против текущего дерева без применения; `git diff --check` проверяет whitespace. Никаких reset/clean/checkout/rebase/staging/commit не выполнялось. Нельзя использовать `git add .` либо целиком staging смешанных файлов как изолированный B1 commit.

## 10. Статус и evidence index

**PASS_NUI_02B1** в утверждённом объёме: правдивое occurrence provenance, bounded inverse Undo waiting edits, strict fence и typed conflicts, readonly UI, native/PCM/lifecycle regression. Непроведённые проверки и пределы qualification перечислены выше.

Машинный индекс: `reports/rust_core/nui02b1/summary.json`; проверки — `tests.json`, `verification.json`; метрики — `metrics.json`; сохранность — `preservation.json`; hashes — `final-hashes.json`; Graphify — `graphify.json`; финальные logs — `logs/`; native/runtime/UI evidence paths также записаны в `tests.json`.
