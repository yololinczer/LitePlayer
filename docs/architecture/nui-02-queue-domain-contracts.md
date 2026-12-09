# NUI-02 — Queue Domain Contracts, Provenance, Undo & Scalability

## 1. Executive Summary

**PASS_NUI_02A. NUI-02B: NOT STARTED — DESIGN DECISION REQUIRED.**

Аудит и воспроизводимые эксперименты завершены. Production QueueReducer/ApplicationOwner/Slint не изменены. Подготовлены точные предлагаемые контракты, но provenance, Undo, Redo и большой context provider **не реализованы**. Их поведение требует перечисленных в разделе 14 продуктовых решений; отсутствие реализации не объявляется успешной проверкой функции.

Ключевые выводы:

- 256 — программный safety bound **всей материализованной очереди**, включая уже сыгранные, но ещё живые occurrences, а не только waiting/manual queue. История использует ту же константу; journal=64 и ingress=32 — отдельные ограничения. Обоснования оптимальности числа 256 измерениями в истории репозитория нет.
- Воспроизведение не удаляет сыгранные записи из order. Поэтому пользователь может исчерпать лимит даже при пустом waiting tail. Повышение константы откладывает проблему, но не определяет lifetime/eviction/history контракт.
- EOF/Next/Previous меняют playback без обязательного изменения queue revision. Undo, проверяющий только revision, небезопасен. History — bounded navigation stack, а не неизменяемый журнал физических активаций.
- В существующей модели нет фактов insertion origin/context/activation cause. Media identity и album label их не заменяют. Для provenance нужен новый минимальный authoritative metadata contract; второй порядок не нужен.
- При 256 измеренные изменения занимают десятки микросекунд в синтетическом reducer workload. При 10 000 полные Reorder/Replace уже занимают десятки/сотню миллисекунд, при 100 000 — секунды. Поэтому лимит нельзя просто поднять для всего pipeline.
- Реальный Slint читает корпус из 100 000 записей страницами по 100, не помещая его в очередь. Это проверка Library pagination, а не воспроизведения очереди из 100 000 источников.

Дата: 2026-11-04. Исходный и итоговый HEAD: `f7485adf555afee10539ead88284c1425353504c`. Дерево изначально dirty: сохранены status, полный patch, копии и SHA256 всех исходных modified/untracked файлов в `reports/rust_core/nui02/`. Evidence UX-Q01.2 и NUI-01 найдены в `reports/rust_core/rcg07-native-slint/` и `reports/rust_core/nui01/`. Никаких checkout/reset/clean/rebase/staging/commit не выполнялось.

Graphify `list_workspaces` снова вернул пустой список: graph analysis **UNAVAILABLE**, локальный source/call-site audit выполнен. Ponytail не применялся для сокращения проверенных контрактов; production refactoring не выполнялся.

## 2. Current Queue Architecture

```mermaid
sequenceDiagram
    participant UI as Slint
    participant A as Adapter / library worker
    participant H as SessionHandle / ingress 32
    participant O as ApplicationOwner
    participant Q as QueueReducer
    participant N as Native Control / audio
    participant P as Hub / Projection
    UI->>A: intent, displayed revision, occurrence IDs
    A->>A: asynchronous authorization / metadata binding
    A->>H: revision-checked SessionCommand / ReplaceSources
    H->>O: serialized command + receipt ID
    O->>N: revoke prepared successor where required
    O->>Q: apply on validation clone
    Q-->>O: reduction / rejection; monotonic queue revision
    O->>N: Open / Pause / Stop only if reduction requires it
    N-->>O: matched native activation / EOF / gapless commit
    O->>Q: activate / ended / adopt with identity guards
    O-->>P: SessionSnapshot + bounded events / receipt outcome
    P-->>A: authoritative state
    A-->>UI: immutable metadata projection; visible refresh / immediate show
```

Фактические зависимости: `liteplayer-library → liteplayer-queue`; runtime зависит от queue/core/audio и принимает авторизованные source bindings; app зависит от runtime/library/core/Slint. Queue не может импортировать library::AlbumId без обратной зависимости/цикла. Provenance нельзя добавлять через скрытую зависимость queue → library.

`QueueReducer` хранит `Vec<QueueEntry>`, accepted/pending, history IDs, revision, intent, detached_next, exit deduplication. `ApplicationOwner` хранит source bindings и prepared grant, выполняет owner-side commands на том же native control thread. Adapter хранит occurrence → metadata и bindings, но не выбирает EOF successor. Slint хранит projection и локальные selection/search/focus/drag/scrub состояния.

Play Now существующей occurrence на уровне adapter переставляет её сразу после accepted и затем играет; новый Play Now вставляется туда же. Play Next использует существующий consecutive streak после accepted, Append — конец order. `Previous` при позиции >3 s выполняет seek-to-zero; иначе вызывает reducer navigation history. Эти semantics не изменены.

## 3. Existing Invariants

| Область | Фактический контракт |
|---|---|
| Occurrence identity | QueueEntryId адресует экземпляр; одинаковые canonical/selected/representation допустимы при разных occurrence IDs |
| Media identity | У живой/accepted/pending occurrence нельзя незаметно заменить QueueEntry payload; это IdentityReuse |
| Lifetime identity | Полного tombstone ledger нет: удалённый ID, который уже не accepted/pending/live, сам reducer не резервирует навсегда. Обычный adapter allocator IDs не переиспользует |
| Revisions | Replace/Remove/Reorder/PlayOccurrence проверяют expected_revision; успешные queue edits увеличивают revision. Playback transition не обязан её увеличивать |
| Atomicity | apply работает на clone и публикует его только при успехе; invalid identity/order/capacity/revision/counter errors не меняют reducer |
| Open/accept | Pending intent/generation связываются с native acceptance, stale facts не усыновляются |
| EOF/gapless | generation/media epoch/accepted tuple/revision/next_candidate и exit deduplication сохраняются; stale/duplicate commit/EOF не дают двойного advancement |
| History | Navigation stack до 256 IDs; Previous pop, bounded eviction и отсутствующие IDs не позволяют использовать его как durable consumption ledger |
| Detachment | Remove accepted сохраняет playback и detached_next. Remove pending может отменить open/дать Stop. Reorder после detachment не заменяет сохранённый successor |
| Outcomes/events | Exactly-once receipts; journal 64 требует resync при потере событий. Он не является Undo log |
| UI lifecycle | Hide/close/release не останавливают ApplicationOwner; show читает свежий snapshot. Проекция не принимает playback решения |

Найденный диагностикой нюанс history: Remove сам не обязан очищать history. Если все его targets удалены, Previous возвращает NoPrevious атомарно, в том числе откатывая пробное pruning. Поэтому raw history может содержать уже неразрешимые IDs. Это существующее поведение, не исправлявшееся ради новой трактовки истории.

## 4. Queue Provenance Analysis

### Четыре разных факта

1. **Media Source** уже есть: local/remote, canonical/selected/representation, descriptor/request binding.
2. **Occurrence Identity** уже есть: QueueEntryId; ItemId/название не заменяет его.
3. **Insertion/Playback Origin** отсутствует как сохраняемый факт. LibraryAction кратковременно знает PlayNow/PlayNext/Append/DropAt; после completion информация теряется. ResolvedQueue не сообщает origin.
4. **Context Identity** отсутствует: album title из metadata не означает «запущен альбом». NUI-01 даёт реальные AlbumId/ArtistId через LibraryReader, но нет StartAlbum/StartContext команды или lazy continuation.

Из source path, canonical ID, accepted.command ID либо положения в order нельзя достоверно восстановить origin. AcceptedOccurrence не хранит исходную команду активации; pending.command сообщает ID, но не сохраняет причину после acceptance.

### Предлагаемый минимальный контракт — ещё не код

- Один immutable origin record на occurrence: `UnspecifiedLegacy`, manual action или реальный context reference. Context reference scoped к текущей library/application session и имеет настоящий kind/entity ID/library revision; не выдумывается PlaylistId до появления владельца playlists.
- Отдельный **activation cause** для принятой активации: explicit PlayNow, Next, Previous, auto EOF/gapless continuation, resume/replay. Это нужно, потому что PlayNow уже существующей context occurrence не меняет её insertion origin.
- Рекомендуемое место хранения origin records — `ApplicationOwner`, рядом с source bindings, key=QueueEntryId. Принимаются атомарно с проверенной queue transaction. Такой metadata map не задаёт порядок. Это сохраняет существующую QueueEntry equality/IdentityReuse семантику; добавление mutable origin прямо в QueueEntry сделало бы изменение labels сменой media identity.
- Current origin вычисляется по accepted ID и принятому activation cause; pending origin не замещает current до acceptance. Next origin берётся по authoritative next_occurrence. Optional continuation context — projection первого оставшегося context occurrence, а не отдельный sticky «старый album» state.
- Origin живёт при hidden/released UI; удаление metadata учитывает detached current, raw navigation history и bounded Undo retention. Неопределённый legacy origin остаётся честно unspecified.

Пример единственного order: album `[A1,A2,A3]`, PlayNext(B) → `[A1,B,A2,A3]`. A1 → B: current origin = manual B; next origin = album A/A2. B → A2: current origin = album A. Append(B) по текущему контракту дал бы `[A1,A2,A3,B]`: нельзя незаметно менять Append в приоритетную manual lane.

Два независимых «manual order» и «context order» не предлагаются. Для future lazy context потребуется authoritative cursor/provider contract; наличие origin само по себе его не реализует.

## 5. Undo Alternatives

### Сравнение

| Подход | Допустимость / достоинства | Цена / риск |
|---|---|---|
| Full state snapshot | Прост в записи | Восстанавливает accepted/pending/generation/history и физически устаревшее состояние; запрещён |
| Order-only snapshot + playback fence | При неизменной playback boundary возможен, проще для больших групповых moves | O(n) IDs/metadata/source retention на edit; без fence после Next может поставить unplayed entries перед current |
| Inverse operations | Remove хранит только удалённый payload и anchors; insert — новые IDs; move — старые identity anchors/group order | Нужны head/revision/fence validation и источник для reinsertion; исчезнувшие anchors — conflict, а не угадывание индекса |
| Transactional/event-based Undo | Разделяет edits и playback facts, годится для сложного rebase | Нужен отдельный retained log, reconciliation/compaction/leases; existing journal=64 для этого непригоден. Сейчас неоправданно сложен |

Рекомендация для первого согласуемого Undo: **bounded inverse records + strict playback fence**, без event-sourcing framework. Order-only inverse разрешён для reorder/group move, если он дешевле/понятнее сложного anchor record. Нельзя восстанавливать reducer целиком.

### Точный кандидат strict-контракта

Undo подаётся как свежая revision-checked команда к тому же ApplicationOwner. UI передаёт token edit ID и текущую displayed revision, а не полный старый state. На owner проверяются:

- token относится к текущей application session и вершине edit lineage;
- expected queue revision актуальна;
- playback fence не изменился: accepted identity/generation/media epoch, pending intent/generation и logical_exits. Последний нужен и для final EOF, когда accepted ID сохраняется;
- target occurrences всё ещё имеют ожидаемый immutable payload, не current/pending и находятся в допустимом waiting segment;
- сохранённые identity anchors существуют; restoring Remove укладывается в capacity и имеет допустимый source binding/authorization;
- inverse применяется атомарно через reducer; revision **увеличивается**, history/accepted/pending/native state/position не откатываются.

Pause/Resume без смены boundary могут сохранять token. Seek с новым media epoch при таком консервативном fence инвалидирует его; это явная часть выбора D1. EOF/Next/Previous/PlayNow/replay/open/Stop инвалидируют outstanding Undo/Redo. Это безопасное, но ограничивающее поведение, а не уже принятое продуктовое решение.

Несколько пользовательских edits образуют bounded owner-side стек. Undo вершины создаёт новую revision; владелец обновляет собственный ожидаемый head для следующего inverse. Нельзя сравнивать второй Undo со старой сохранённой revision либо автоматически rebasing любой UI token. Exogenous ReplaceSources нарушает lineage и инвалидирует стек. Ошибочный Undo не меняет queue/stack. Размер стека, byte/source-lease budget и поведение Redo требуется согласовать; initially no Redo — рекомендуемый минимальный вариант.

### Альтернатива: waiting-only rebase после playback

Для `[A,B,C,D]`, current A, Remove C → EOF B:

- strict: `UndoInvalidatedByPlayback`, остаётся `[A,B,D]`, current B, history `[A]`, next D;
- rebase: восстановить **ту же ещё не потреблённую occurrence C** между B и D, current B/history `[A]` неизменны, next C. A не становится pending/current заново.

Rebase требует надёжной consumed/activation eligibility после edit и проверки anchors. History для этого недостаточно: он pop/evict/skip. При исчезнувшем anchor, уже активированной/завершённой target либо перестановке, которая помещает unplayed entries перед новым current, команда должна вернуть typed conflict. Автоматический partial Undo/выбор ближайшего индекса не предлагается без решения продукта.

### Семантика по операциям (кандидат, не реализованная функция)

| Операция | Возможный inverse | После advancement |
|---|---|---|
| Append | Удалить ровно созданные waiting IDs | Strict invalidation; rebase только для ещё не принятых occurrences |
| Play Next | Аналогично Append; сохранить остальные IDs/order | То же; не возвращать автоматически старый streak |
| Remove waiting | Вставить прежний immutable occurrence/source у прежних anchors | Strict reject либо согласованный waiting-only rebase |
| Remove current/pending/history | Не предлагать Undo v1 | Может затрагивать detach/open/history semantics; отдельное решение |
| Reorder | Вернуть прежние относительные позиции waiting IDs | Strict reject; rebase требует доказать, что targets не ушли за frontier |
| Move selected group | Один атомарный Reorder с сохранением внутреннего порядка группы | Те же правила; выборка адресуется IDs, не текущими UI индексами |
| Clear waiting | Один атомарный edit, вернуть только удалённый waiting set | После advancement конфликт/strict invalidation; не восстанавливать played prefix |
| Play Now | По рекомендации не Undoable | Навигация назад — Previous, не откат активации. Undo только queue placement — отдельная опция D2 |
| EOF / Next / Previous | Не пользовательские queue edits, в Undo stack не входят | Инвалидируют strict tokens; никогда не «отменяются» Undo |
| Duplicate ItemId | Оперировать только occurrence IDs | Удаление/возврат одного экземпляра не объединяет остальные |
| Stale revision | Typed rejection, state/stack неизменны | Не подменять revision на свежую в adapter ради прохождения |
| Несколько Undo / Redo | Owner lineage и свежие tokens; новый edit очищает Redo | Не обходят fence и consumed eligibility |

## 6. Scalability Analysis

| Стратегия | Order/Reorder/Undo | Next/Previous/random access | Projection/lifecycle/determinism | Сложность/совместимость |
|---|---|---|---|---|
| A. Larger materialized | Единственный Vec order, полный Reorder и inverse естественны | Next/Previous текущие; ID lookup сейчас O(n), index random access O(1) | Hide/show детерминирован, но snapshots O(n), adapter maintenance O(n²) | Ближе всего к текущему reducer. Требует измеренного cap, source/FD budget и устранения quadratic paths перед большим ростом |
| B. Bounded manual + lazy context | Один authoritative merge/insertion contract; глобальный reorder невыпущенного контекста ограничен | Next требует async refill до drain/preparation deadline; Previous требует retained identity/source policy; random access от provider | Независим от UI, но cursor/context revision должны сохраняться на owner. Deterministic только с явной frozen/live policy | Хорош для очень большой Library, но такого provider сейчас нет. Новые late-result/cancel/EOF barriers обязательны |
| C. Paged queue | Paging чтения сам по себе не уменьшает owner order; настоящий paged backend требует новых mutation/transaction API | Random access и Previous зависят от backing store; duplicate IDs должны быть стабильны между страницами | Read projection дешевле; owner всё равно остаётся authoritative | Только UI paging — локально совместим. Перенос order в backing store — существенное изменение reducer |
| D. Hybrid window + full context descriptor | Требует разграничить window edits и logical context edits/Undo | Сложные frontier/refill/history/random access правила | Нужно атомарное восстановление window/cursor/overrides после lifecycle | Максимум новых состояний и конфликтов. Не рекомендуется как универсальный первый шаг |

Рекомендация: сохранить текущую материализованную модель и bound до решения D4. Для очередей порядка 1 000 начать с конкретного resource/cap qualification, а не hybrid rewrite. Переход к 10 000 требует сначала убрать quadratic work и проверить source authorization/FD footprint. Контекст Library 100 000+ лучше исследовать отдельно как bounded lazy continuation (B), если продукту действительно нужно «играть весь view», а не один выбранный трек. Это следующий контракт, не скрытый fallback на первых 256.

## 7. Capacity 256 Root Cause

Git history содержит ввод native queue/runtime в checkpoint `f7485adf5`; отдельной измеренной причины выбора именно 256 не найдено. Доказано назначение safety bound, но не его необходимость как пользовательского музыкального лимита.

| Проверка / структура | Реальное ограничение |
|---|---|
| queue/types.rs MAX_QUEUE | 256; ReplaceQueue в reducer и SessionCommand::resources_bounded |
| runtime/application.rs MAX_QUEUE | Отдельная дублирующая константа 256; replace_sources ingress |
| Bridge::send ResolvedQueue | sources/rows ≤256 и bounded metadata text |
| Adapter authorization completion | append/new insert при len≥256 → видимая ошибка `Queue capacity is 256 occurrences` |
| History | Тот же MAX_QUEUE, отбрасывает oldest IDs независимо от len текущей очереди |
| Ingress / journal | 32 outstanding commands / 64 events, не связаны с queue cap; terminal shutdown отдельно |
| Remote sources | Дополнительно total resolved request bytes ≤256 KiB; повышение item cap этого не отменяет |

Полностью материализуются order, QueueEntry/path payloads, источники, metadata maps; Reorder передаёт полную permutation. Каждый `QueueReducer::apply`, включая обычные transport commands, делает state clone O(n+h) для atomic errors. ReplaceQueue проверяет каждый новый entry через линейный `entry(id)` старого Vec: O(m·n), затем клонирует entries. Reorder дважды делает повторный ID lookup через Vec: O(n²), плюс BTreeSet O(n log n).

Owner pruning source maps проверяет membership линейным поиском entries. Adapter **каждые 10 ms**, даже при unchanged order, делает rows/sources retain с `order.contains`: O(n²). Project_queue сравнивает metadata в authoritative order через BTreeMap; NUI-01 уже устранил повторный deep clone QueueRow, но не эти membership обходы. SessionSnapshot order/history IDs клонируются; Slint VecModel пересоздаётся только при queue/current change, визуальные ListView delegates виртуализированы. Hidden UI не устраняет backend quadratic maintenance.

Индекс используется для Vec insert/remove, UI row lookup, позиции accepted/streak и полной permutation. Команды и anchors на границах используют QueueEntryId; ревизия отвергает stale permutation, но не делает старую playback position актуальной. `detached_next` — настоящий owner fact, а не угадываемый UI индекс.

Library authorization pin-ит descriptor и проверяет содержимое; repeated Append создаёт отдельную authorization для каждого экземпляра. Arc clones binding не означают clone нового descriptor, но каждый independently authorized item может держать свой FD. Большой cap требует отдельного FD/IO/retention budget. В исследовательском окружении soft FD limit=524288; это не гарантированный бюджет других машин. Синтетические QueueEntry paths этого расхода не измеряют.

## 8. Performance Measurements

Все строки ниже — **synthetic CPU/memory workload**, не audio playback. Применяется настоящий source QueueReducer, `rustc -O`, отдельный процесс на operation/size. Production cap=256. Experimental cap=100000 задан **только в скопированном types.rs в temporary directory**; revision/identity/capacity validation не выключаются. Main checkout и runtime cap не меняются. Source snapshots, build hashes, rustc/kernel/CPU/loadavg и сырые samples сохранены в `reports/rust_core/nui02/measurements-authoritative/`.

CPU: 	: AMD Ryzen 5 5600X 6-Core Processor. Повторы: 31 при 256, 11 при 1000, 3 при 10000, **1 при 100000**; admission — одиночный sample. Представлены медианы wall time, ms. Reset clone исключён, apply validation clone включён. Построение команды измерено отдельно. Filesystem cache/desktop load не фиксировались; это исследование сложности, не сертификация latency.

| Операция | 256 production | 1 000 experimental | 10 000 experimental | 100 000 research |
|---|---:|---:|---:|---:|
| Reducer clone | 0.005450 | 0.074991 | 0.702971 | 7.884674 |
| Snapshot order IDs | 0.000191 | 0.000691 | 0.013466 | 0.498817 |
| Lookup последнего ID | 0.000190 | 0.000702 | 0.016902 | 0.538021 |
| Remove | 0.005931 | 0.072857 | 0.719553 | 8.262824 |
| Reorder | 0.042109 | 0.782822 | 102.241427 | >10 s watchdog (1 sample) |
| Replace existing | 0.038412 | 0.497936 | 50.063451 | 5494.320275 |
| Append apply (n−1→n) | 0.037791 | 0.421102 | 52.140386 | 5071.751124 |
| PlayNext-style insert apply (n−1→n) | 0.039444 | 0.433785 | 51.804194 | 5485.298494 |
| Adapter membership equivalent | 0.015409 | 0.230703 | 21.749440 | 2290.533677 |

Append/PlayNext-style insert измеряют применение уже построенного ReplaceQueue; это существующий primitive, **не вызов полного adapter/authorization**. Отдельный command construction включает Vec clone/insert; источники не открываются.

| Construction Append / insert | 256 | 1 000 | 10 000 | 100 000 |
|---|---:|---:|---:|---:|
| append (ms) | 0.003557 | 0.012594 | 0.146706 | 14.471817 |
| play_next_insert (ms) | 0.003957 | 0.013736 | 0.225233 | 13.145704 |

Production admission 257 проверен diagnostic test; 1 000/10 000/100 000 benchmark requests отвергнуты `Capacity` атомарно, resources_bounded=false. Создание oversized request вне reducer timing не скрывает caller allocation: в 100000 rejection workload whole-process RSS уже около 20 MiB.

| Whole-process VmHWM, KiB | 256 | 1 000 | 10 000 | 100 000 |
|---|---:|---:|---:|---:|
| clone | 2292 | 2652 | 7492 | 56128 |
| remove | 2360 | 2540 | 7344 | 55844 |
| replace_existing | 2512 | 3132 | 11564 | 95676 |

VmHWM включает весь child setup/reset/command и runtime allocator, не peak allocations одной операции. Allocation/clone counters **NOT MEASURED**. `snapshot_ids` — фактическая expression owner order materialization, не полный SessionSnapshot/Slint projection. `adapter_membership_equivalent` повторяет membership algorithm на IDs, а не исполняет adapter worker; rows/source-map double retain, metadata/text costs и authorization не включены. Все synthetic entries имеют разные occurrence IDs, одинаковую media identity и короткий path. Remote/local source handling не квалифицируется этими числами.

| Реальный Slint / Library corpus | X11 | Wayland |
|---|---:|---:|
| Размер БД | 100000 | 100000 |
| Уникальных rows просмотрено | 2100 | 2100 |
| Максимум rows в model | 100 | 100 |
| Материализованная queue | 0 | 0 |
| Page callback → model observed, median ms | 90.442 | 93.939 |
| Whole-process peak RSS KiB | 96168 | 98788 |

20 следующих страниц после первой: IDs без пересечений, каждое окно ≤100. Поиск/смена generation проверены на bounded results. Использована private copy существующего metadata corpus; исходная БД не изменяется. Page timing включает control polling/25 ms UI refresh/SQLite и не является physical render latency или чистым SQLite benchmark. Аудио не запускалось. Ни улучшения RSS, ни отсутствие performance regression после изменения production не заявляются: production изменений нет.

## 9. Recommended Minimal Architecture

1. QueueReducer остаётся единственным order/identity/history authority. Native Control остаётся playback authority. Не объединять Library и Queue в нового владельца.
2. Добавлять provenance только после выбора D3: immutable occurrence metadata в ApplicationOwner, атомарно с validated bindings; current/next/continuation — read projections. Причина активации отдельно от insertion origin. Legacy данные unspecified.
3. Для первого Undo после D1/D2 — bounded inverse metadata на том же owner, строгий playback fence и свежий revision. Никаких whole-reducer restore, UI undo stack, журналов поверх event subscriber или implicit replay.
4. Не повышать cap по результату синтетики. Сначала D4 и квалификация полного pipeline, разделение materialized/history retention policy, source budget; затем локальные indexes/read sharing только там, где требуется измерениями. Эти рекомендации не являются изменением текущей семантики.
5. Вне решения о масштабе можно позже свести дублирующие capacity constants в один источник, но это не должно маскировать необходимость независимого history/active-window budget. В этом этапе production diff отсутствует.

## 10. Compatibility / Migration Plan

Обратносовместимы при отдельной реализации: optional legacy origin, readonly provenance projection, owner-side token availability/rejection reasons, диагностические тесты, derived per-command lookup index с сохранённым atomic validation. Новые optional payloads не могут менять QueueEntry media equality.

Требуют явного решения/новой версии контракта: Undo through playback, Undo PlayNow, frozen/live context mutation policy, manual lane priority, discarded/past occurrence eviction, повышение cap и lifetime identity reservation, group/clear semantics, Redo. На сегодняшний день этого API нет — нельзя объявлять его backward-compatible только из-за добавления enum variant.

Порядок миграции:

1. Согласовать D1–D4 и критерии ресурсов; зафиксировать truth tables.
2. Добавить provenance envelope/owner storage и exact-ID tests, сохранив legacy unspecified.
3. Добавить fenced waiting-only inverse edits и owner-side stack bounds. Сначала unit atomicity/lineage/source failure, затем настоящие native scenarios.
4. Квалифицировать larger materialized capacity только с source bindings и hidden playback; отдельно спроектировать lazy context, если выбран.
5. Прогнать PCM/EOF/gapless/history/X11/Wayland и comparative measurements до подключения Queue Focus. Визуальная реализация в NUI-02 не входит.

## 11. Required Regression Tests

Выполнено сейчас:

- Обычные Rust regressions: app 26, library 23, queue 22, core/audio/engine 126; дополнительно 11 doctests. Runtime: 71 обычный lib test, 24 ignored не объявлены исполненными. Отдельно 3 live terminal/pause race tests.
- Новый diagnostic example: **32 PASS = 10 новых probes + 22 существующих reducer tests**, не 32 новых теста. Probes доказывают capacity rejection, revision≠playback fence, unsafe whole-state restore, допустимый waiting reinsertion primitive, group inverse stranding, duplicate identity/reuse boundary, history bound/dangling navigation IDs, manual insertion→continuation order, stale inverse primitive rejection.
- **45/45 native PCM cases** повторно исполнены с существующим independent oracle, включая natural, ended/history/replay, duplicates-remove-reorder, pending/stale/successor mutation и gapless commit/revoke. Wrapper при supplied binary сохраняет `PARTIAL_DEVELOPMENT_RUN`; новый production certificate не заявляется.
- X11 и Wayland: visible / hidden / released, 10 hide/show cycles каждого режима, stale Remove из hidden projection. Library paging 100 000 — отдельный UI workload без аудио.

| Требуемый новый сценарий | Текущий статус |
|---|---|
| Album A → manual B → album continuation с origin | NOT IMPLEMENTED: order primitive проверен; native AlbumContext/metadata contract отсутствует |
| Manual Queue → EOF | Existing flat queue PCM PASS; category-specific provenance NOT IMPLEMENTED |
| Remove → Undo | Primitive Remove/reinsert проверен; product Undo NOT IMPLEMENTED |
| Reorder → Undo / Multi-selection Move → Undo | Existing permutation / inverse risk probes; product Undo/group intent NOT IMPLEMENTED |
| Remove → EOF → Undo | Waiting reinsert primitive сохраняет current/history; выбор reject/rebase и native Undo NOT IMPLEMENTED |
| Reorder → Next → Undo | Риск stranded waiting доказан; безопасный Undo NOT IMPLEMENTED |
| Play Now → Undo | DESIGN DECISION REQUIRED; не симулировался как возврат старого playback state |
| Duplicate ItemId occurrences → Remove → Undo | Canonical-equal occurrence primitive PASS; product Undo NOT IMPLEMENTED |
| Remove → stale revision → Undo | Stale inverse primitive atomic rejection PASS; token/stack API NOT IMPLEMENTED |
| Несколько edits → несколько Undo / Redo | NOT IMPLEMENTED; owner lineage design описан |
| Hidden UI → Undo / show → Undo | NOT IMPLEMENTED; native lifecycle/mutation PASS не доказывает Undo |
| Reorder → stale revision | Existing reducer/native regressions PASS |
| A → B → C с дубликатами ItemId | Exact triple ItemId scenario NOT RUN; existing duplicate occurrence/native PCM subsets PASS. ItemId не подменяет occurrence |
| Gapless adoption при изменении waiting order | Existing commit/revoke/stale revision PCM regressions PASS |

До PASS_NUI_02B обязательны реальные source-aware runtime tests всех выбранных Undo/provenance сценариев, включая source authorization failure, repeated/duplicate Undo token, invalid anchors, capacity restore, lifecycle и prepared grant races. Их oracle должен по-прежнему сравнивать фактический PCM/native acceptance, а не только UI labels.

## 12. Implementation Status

**PASS_NUI_02A:** фактический аудит, доказательство bound, синтетика/real paging, контракты и варианты, риски и migration plan готовы. Production invariants сохранены; новых domain types/очередей/state machines нет.

**NUI-02B NOT STARTED — DESIGN DECISION REQUIRED:** provenance/Undo/capacity changes не внедрялись. Это сознательная граница полномочий NUI-02A, а не заявление, что эти функции готовы.

Добавлены `native/liteplayer-queue/examples/nui02_audit.rs`, `tests/qualification/run_queue_domain_audit.py`, `tests/qualification/run_queue_domain_ui_audit.py`, этот report. В существующем `run_playback_lifecycle.py` исправлена подтверждённая **fixture race**: runner теперь ждёт scan completion и публикации итоговой Library revision перед первым Add. Core ранее корректно отвергал stale authorization; retry action/ослабление stale checks/изменение PCM oracle не применялись.

Промежуточный X11 failure и ошибки подготовки новых диагностических runner (Rust Unicode path quoting, report root, missing local database variable) сохранены как неуспешные попытки. Финальные результаты используют исправленные orchestration scripts; исходный product runtime не менялся. rustfmt в окружении отсутствует; py_compile, cargo/rustc tests и git diff --check выполнены.

Команды и evidence приведены ниже. 
```sh
SLINT_STYLE=fluent cargo test --manifest-path native/Cargo.toml -p liteplayer-queue -p liteplayer-library -p liteplayer-app -p liteplayer-core -p liteplayer-audio -p liteplayer-engine --features liteplayer-app/rcg07-tests -- --test-threads=1
cargo test --manifest-path native/Cargo.toml -p liteplayer-queue --example nui02_audit -- --test-threads=1
rustc --edition=2024 -O --test native/liteplayer-queue/examples/nui02_audit.rs -o /tmp/liteplayer-nui02-contract-tests
/tmp/liteplayer-nui02-contract-tests --test-threads=1
python3 tests/qualification/run_queue_domain_audit.py --out reports/rust_core/nui02/measurements-authoritative
python3 tests/qualification/run_headless_authority.py --binary native/target/debug/deps/liteplayer_runtime-f979fdb1332bae82
SLINT_STYLE=fluent python3 tests/qualification/run_playback_lifecycle.py --binary native/target/debug/liteplayer-app --platform x11 --label nui02-x11-sealed
SLINT_STYLE=fluent python3 tests/qualification/run_playback_lifecycle.py --binary native/target/debug/liteplayer-app --platform wayland --label nui02-wayland-sealed
SLINT_STYLE=fluent python3 tests/qualification/run_queue_domain_ui_audit.py --binary native/target/debug/liteplayer-app --library reports/rust_core/rcg06-native-library/corpora/native-100000.db --out reports/rust_core/nui02/library-ui-x11-final --platform x11
SLINT_STYLE=fluent python3 tests/qualification/run_queue_domain_ui_audit.py --binary native/target/debug/liteplayer-app --library reports/rust_core/rcg06-native-library/corpora/native-100000.db --out reports/rust_core/nui02/library-ui-wayland-final --platform wayland
python3 -m py_compile tests/qualification/run_queue_domain_audit.py tests/qualification/run_queue_domain_ui_audit.py tests/qualification/run_playback_lifecycle.py
git diff --check
```

Runtime binary исполнен с `--test-threads=1` и отдельно `--exact tests::finite_tests::native_finite_terminal_races`, `tests::native_pause_races`, `tests::native_pause_failure_policy` с `--ignored --nocapture`, каждый раз внутри существующего `isolated_pipewire.Server`, private env и watchdog. Точные argv/returncodes находятся в `runtime/results.json`. Production Rust source hashes и SHA256 runtime executable сверены с NUI-01 evidence перед повторным запуском: production не менялся, новый binary для аудита не выдаётся за пересборку runtime.

Evidence root: `reports/rust_core/nui02/summary.json`, `ordinary-tests.json`/`rust-tests.txt` (208 PASS включая 11 doctests), `runtime/` (71+3 live PASS), `contract-tests-cargo-final.txt` (32 PASS), `measurements-authoritative/`, `library-ui-{x11,wayland}-final/`, `integration-status.json`. Новый synth example дополнительно прогнан Cargo после последней правки.

PCM evidence: `reports/rust_core_migration_gate_review/rcg01/runs/rcg02-20261104T191226-e16aa4/` (45 cases, независимые accepted/reference файлы, resource/results/events). Lifecycle evidence: `reports/rust_core/rcg07-native-slint/nui02-{x11,wayland}-sealed/`. Предварительные и failed attempts не заменяют финальные результаты.


Git: `initial-status.txt`, `initial-HEAD.txt`, `pre-existing.patch`, `initial-hashes.json` и `baseline/` позволяют отделить UX-Q01.2/NUI-01 от NUI-02. `nui02-only.patch`/`hunks.json` содержат task-only diff относительно исходного dirty tree; `preservation.json` — побайтовую проверку предыдущих файлов. Единственный смешанный файл — уже untracked `run_playback_lifecycle.py`; целиком включать его в отдельный NUI-02 commit нельзя. Массовое staging не выполнялось.

## 13. Known Risks

- Strict fence может инвалидировать Undo чаще, чем ожидает пользователь, включая Seek с новой epoch. Rebase без доказанного consumption/identity ledger опасен и не должен опираться на popped history.
- Origin, global context contents, lifespan IDs и allowed move frontier нельзя выводить из label/index/revision. У context revision должны быть явные frozen/live правила, особенно при изменениях Library.
- Сейчас played entries и source bindings остаются в order до удаления. Это одновременно budget/lifetime проблема и часть Previous compatibility.
- Синтетика исключает actual authorization/hash IO/FDs/remote credentials, playback and gapless deadlines; её нельзя превратить в разрешение на очередь 100 000. Структурные O(n²) выводы подтверждены кодом и wall-time growth; абсолютные timings зависят от desktop нагрузки/cache.
- VmHWM — весь процесс, не изолированная аллокация операции. Allocator/clone counters не инструментировались. Watchdog не даёт точного времени/peak RSS незавершённой операции.
- Новый semantic API не реализован/не проверен native PCM; NOT IMPLEMENTED сценарии остаются обязательными до PASS_NUI_02B. Все ignored tests и production isolation certificate этим запуском не квалифицированы.
- Graphify workspace отсутствует; graph-derived transitive risk/linked-test coverage не заявляется.

## 14. Decisions Requiring Product Approval

**D1 — Undo через playback.** Рекомендуемый первый вариант: strict invalidation после смены playback fence, включая EOF/Next/Previous/PlayNow/replay/Stop и seek epoch. Альтернатива: waiting-only rebase, позволяющий вернуть C после Remove C → EOF B; нужны consumed eligibility/anchor conflicts и дополнительные native tests. Утвердить поведение Seek, depth/bytes/source-lease budget и нужен ли Redo.

**D2 — Play Now.** Рекомендация: не Undoable; физическая активация и history сохраняются, назад ведёт Previous. Альтернатива: Undo только queue placement, сохраняя текущую активацию; тогда current может стать detached либо displaced и это требует отдельной UX semantics. Откат старого playback state не является допустимой альтернативой.

**D3 — Origin/continuation.** Утвердить: entry insertion origin неизменен, activation cause отдельный; PlayNext вставляет перед continuation, Append остаётся в конце единого order. Для StartAlbum/context выбрать frozen ID sequence либо live query с revision conflicts. Native playlists не создаются этим решением автоматически.

**D4 — Пользовательский масштаб и retention.** Выбрать проверяемый целевой materialized cap (например, 1 000 либо 10 000) и политику played/history/source eviction либо выделить отдельный lazy context этап для Library 100 000+. Числа — варианты для квалификации, не новая принятая константа. До выбора bound=256 сохраняется с явной capacity error; нельзя молча обрезать длинный контекст до первых 256 или включать hybrid fallback.
