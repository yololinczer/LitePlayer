# NUI-02D0 — Queue Architecture Shootout

Дата: 2026-11-05. Research / experimental engineering. **Production migration не выполнялась.**

## 1. Executive Summary

Исследование разделяет выбор логической структуры порядка и изменение source lifetime.
Результат второго вопроса нельзя вывести из скорости первого. Production cap остаётся 256,
единственный authoritative order принадлежит `QueueReducer`, source authorization и PCM oracles сохранены.

Экспериментальные кандидаты и raw results находятся в `reports/rust_core/nui02d0/`.
Это не production certificate на 100k. **Общий выбор: INCONCLUSIVE / MEDIUM** из-за source-lifetime/Previous/Undo gates. Для одного логического порядка предпочтителен Thin Vec; runner-up — chunked 1024. Старые 895 файлов сохранены побайтно, 68/68 прежних native PCM cases прошли.

## 2. Initial Repository State

HEAD: `f7485adf555afee10539ead88284c1425353504c`, рабочая ветка `fix/eof-auto-01`. Origin remote отсутствует.
Working tree содержит незакоммиченные NUI-01/NUI-02/B1/C и другие прежние изменения.
Из 895 файлов, полученных `git ls-files --cached --others --exclude-standard`, создан
`baseline.tar.gz`, затем все файлы распакованы в `reports/rust_core/nui02d0/isolated/`
и проверены SHA-256. SHA-256 архива: `ac7f2078047f1458ec489da7e52e247e960369bfb7a508fa23dc083721448363`.
HEAD, index, staged/unstaged binary diffs и hashes сохранены до экспериментов.
`AGENTS.md` в проекте и родительском каталоге не обнаружен.

Graphify вызван первым для поиска repository context. `list_repositories` вернул
`no_workspace`, `list_workspaces` — `[]`. Подключение не предоставляет ни одного
доступного workspace/repository. Поэтому **Graphify impact graph недоступен**;
никакие graph-derived coverage/risk numbers не заявляются. Зависимости ниже проверены
по актуальным локальным файлам, включая dirty baseline, через поиск определений и callers.

Изолированный runtime сначала не нашёл ignored inspector fixtures; sealed qualification
также отвергла output вне compile-time разрешённых roots. Добавлены только fixture/evidence
symlinks, перечисленные в `fixture-links.json`; проверки authority не редактировались.
Исходные неудачные запуски сохранены. Сборка с default parallel example linking вызвала
swap pressure и была остановлена до итоговых измерений; дальнейшие сборки — `-j 1`,
runtime tests — `--lib`. Это отражено в `aborted-concurrent-build.json`.

## 3. Existing Contract Inventory

| Контракт | Authority / storage | Последствия замены order/source lifetime |
| --- | --- | --- |
| Occurrence identity | `liteplayer-queue/src/types.rs`: 128-bit `QueueEntryId` | Нельзя сократить до `u64` без отдельного contract change; duplicates относятся к media, а не occurrence |
| Canonical/selected/representation | 16 / 32 / 32 bytes; local path или remote revision | Compact source handle требует точной внешней identity table |
| Atomic edits/revision/counters | `QueueReducer::apply` | Storage error/rejection не должен частично менять order, IDs, revision или continuation |
| Provenance | `QueueEdits::origins`, immutable insertion origins | Handle в thin entry не заменяет содержимое provenance |
| Undo | 8 inverse records / 64 KiB conservative payload charge | Не RSS limit; source-restoring inverse удерживает оригинальный `SessionSource` |
| Strict playback fence | accepted tuple, pending tuple, native generation/epoch, exits | Next, Previous, EOF, PlayNow и другие boundaries инвалидируют Undo даже без изменения order revision |
| Previous/history | Reducer, bounded live occurrence history | Не вводить другую очередь/history authority и не подменять источник по пути |
| Library access | `LibraryReader::authorize` → `open_beneath` → `PinnedLocalFile::verify` | Root anchor, FD stamp, full digest, cancellation и library revision обязательны |
| Runtime bindings | `ApplicationOwner::bound_local` / `remote` | `ResolvedLocalSource` проверяет полное entry и digest; legacy Local — другой класс источников |
| Native preparation | owner `Grant`, prepared/control/engine protocols | expected authority, target identity, revision, preparation/plan token, epoch/generation |
| EOF | reducer acceptance + native terminal/commit guards | Нельзя дважды продвигать logical cursor или принимать stale completion |
| UI lifecycle | owner продолжает работу без Slint UI | Hidden/released не прекращает audio и не становится source/order authority |

```mermaid
flowchart LR
    UI[Slint callbacks / Adapter] --> Reader[LibraryReader authorize]
    Reader --> Root[open beneath authorized root]
    Root --> Pin[PinnedLocalFile: Arc FD + path + digest + stamp]
    Pin --> Resolved[ResolvedLocalSource]
    Resolved --> Handle[SessionHandle bounded ingress]
    Handle --> Owner[ApplicationOwner]
    Owner --> Reducer[Single QueueReducer]
    Owner --> Undo[QueueEdits: origins / strict-fence inverse]
    Owner --> Native[Control / Prepared / native epochs]
    Owner --> Snapshot[SessionSnapshot order projection]
    Snapshot --> UI
```

Migration fanout: types/reducer → `SessionHandle::sources_with_origins` → owner source maps,
`source_for`/Undo, `open`/prepared grants → session snapshots → Adapter retention/row projection →
Slint model. `LibraryReader` остаётся read/authorization port, не владельцем порядка.

## 4. E0 Resource Attribution

Release software Slint, X11, private owned PipeWire, одинаковый corpus из 256 FLAC
representations с одинаковым PCM и различными fixed-length title tags. Проверены duplicate
counts 0/32/64/128/256 и distinct 32/256. На каждой фазе — 10 `/proc` samples,
FD targets, smaps и product snapshot. При n=0 Playing/Paused недостижимы; соответствующие
passive labels сохраняют Closed transport, что видно в raw snapshots.

| 256 duplicate occurrences | RSS KiB | PSS KiB | All FD | Media FD |
| --- | ---: | ---: | ---: | ---: |
| Idle | 71888 | 49749 | 31 | 0 |
| Admitted | 75264 | 52905 | 287 | 256 |
| Paused | 77604 | 54636 | 300 | 257 |
| UI released, paused | 74788 | 53228 | 299 | 257 |
| Removed tail retained by Undo | 77624 | 54656 | 300 | 257 |
| Stopped | 76636 | 54070 | 288 | 256 |

Distinct 256: idle 71568 / 50021 KiB RSS/PSS, admitted 76032 / 55679, paused
78144 / 56961, all FD 300 / media FD 257. Независимые добавления одного файла открывают
столько же pinned descriptors, сколько разные файлы. **Измеренный media-FD slope = 1 на
дополнительную независимо авторизованную occurrence**, без учёта decoder/prepared duplicates.

После natural EOF в отдельной двухэлементной очереди осталось ровно 2 media FD;
UI release и Stop их не освободили. Shutdown всех resource workloads завершил owned
process с code 0; `/proc/<pid>` исчез. Undo removal сохраняет media FD при уменьшении order.

| Resource | Owner | Lifetime | Release trigger | Measured cost | Scalability risk |
| --- | --- | --- | --- | --- | --- |
| Local pinned FD | Adapter/source pool, owner map, source-restoring Undo, Arc clones | Пока существует последний lease | Remove/replace без Undo lease; fence/Undo eviction; owner/adapter drop | 1 FD / independent authorization; same file не автоматически shared | Линейно по admitted occurrences |
| Decoder local descriptor | Native media/IO worker | Active decode/prebuffer | EOF retirement / Stop / Shutdown | Paused media count n+1 в этом workload | Отдельно от pinned leases |
| Prepared resources | Grant / native prepared session | Prepare → commit/revoke/retire | Existing protocol cancellation/join | Native PCM traces; отдельный marginal decoder/buffer heap не выделен | Окно ограничивает decoder count, но не queue leases |
| Undo source | `SavedOccurrence.source` | ≤8 records, ≤64 KiB charged payload | Consume / eviction / strict fence / Stop | Removed tail FD сохраняется; actual record/source layout проверен runtime tests | До 8 дополнительных независимых removed-local leases, не общий cap 4 |
| Empty app mappings | Executable, shared libraries, Slint/codec stack | Process | Exit | Idle около 70 MiB RSS / 49 MiB PSS в 256-corpus run | Основная RAM не вызвана queue order |
| Queue/admission/projections | Reducer + owner + Adapter | Live order/snapshots/UI cache | Mutation/drop; allocator may retain pages | Duplicate admission delta 3376 KiB; distinct 4464 KiB @256 | Не размер одной Rust структуры; includes authorization/UI allocations |
| UI buffer | Software renderer / display mapping | Visible/hidden UI | UI release | Около 2816 KiB RSS / 1408 KiB PSS освобождается | Не media metadata |
| Library SQLite/system FD | Library reader, UI/event loop, private audio connection | App/worker lifetime | Join/drop/exit | Idle 30–31 FD, media 0 | Отдельный process budget |
| Remote request/connection | Authorized request, HTTP session/worker | DTO может пережить network worker | Cancel/retire/join; request pool removal | 8 live remote cases сохраняют raw process FD samples; отдельной n-grid нет | Credentials/request memory и live sockets — разные lifetimes |

History IDs не образуют отдельный source lease root: adapter sources удерживаются order/Undo, accepted отдельно удерживает row metadata; native active session владеет своими descriptors. Это вывод из ownership predicates, не отдельный heap measurement истории. Не-live historical occurrence не должна получать новый source из metadata/path при Previous.

Smaps duplicate@256: idle executable 14288 KiB RSS, codec libraries 6004, anonymous
2036, heap 1964, UI buffer 2816, остальные mappings 44780. Admitted anonymous 4100,
heap 2356; paused anonymous 4888, heap 2736. Это resident mappings, а не heap allocation
attribution. PSS зависит от разделения страниц с другими процессами. Без heap profiler
нельзя приписать весь прирост отдельному pool. RAM из FD не вычислялась.

## 5. E1 Candidate Implementations

Изолированный crate: `native/research/queue-shootout/`, отдельный Cargo workspace;
нет зависимости от audio engine и production workspace membership. Его lockfile не
меняет production `Cargo.lock`.

* A: `Vec<Entry>`, contiguous order, positional O(1), linear ID lookup.
* B: `Vec<Vec<Entry>>` + cumulative block ends. Binary positional select; mutations
  переиндексируют блоки и локально объединяют их. Это не дерево с гарантией O(log n).
  Sweep 128/256/512/1024 выбрал 1024 по micro move/group/scattered/mixed medians;
  snapshot results сопоставимы. Raw sweep и выбор сохранены отдельно.
* C: отдельное custom order-statistic tree не написано. В рамках этого shootout
  дополнительная tree implementation не оправдана; B проверяет выигрыш от локального
  перемещения, сохраняя явную linear-by-block-count стоимость индекса.
* D: реальный SQLite файл, WAL, synchronous FULL, requested 2 MiB cache. Таблица
  `q(rank INTEGER PRIMARY KEY, id BLOB UNIQUE, source INTEGER, origin INTEGER)`.
  Rank gap 2^32, midpoint/batch subdivision. При исчерпании gap — одна transaction
  с indexed temporary ID/rank map и двухфазной collision-free compaction.
  Каждая edit, включая remove+insert move, имеет одну outer transaction.
  `OFFSET`, `count(rank < target_rank)` и compaction не названы O(log n).

SQLite durable commits обеспечивают более сильное persistence свойство, чем RAM stores;
сравнение явно включает эту стоимость. Результат не переносится на in-memory SQLite,
NORMAL/off synchronization или другой positional-key design без отдельного замера.
Это reference implementations, не поиск лучшего возможного кода каждой collection:
Vec move выражен через remove/insert splices, а SQLite materialization выделяет Vec для
каждого 16-byte ID. Специализированный slice rotation и borrowed-blob decoding не измерены.
Выводы относятся к этим реализациям и не доказывают превосходство над всеми tree/DB designs.

## 6. Memory Layout and Allocations

`Entry { id: [u8;16], source: u32, origin: u32 }`: 24 bytes, сохраняет полный occurrence ID.
Source и provenance — handles, не урезанные production values. Source table, local root/stamp/
path, remote request/credentials, canonical/selected/representation metadata, history, UI rows
и playback leases в order microbench не входят. Нельзя рекламировать 24 bytes как полную
стоимость source-bound occurrence.

Rust counting allocator измеряет requested live/peak/allocated bytes и allocation calls.
SQLite C memory учитывается отдельно через `sqlite3_status64`, не попадает в Rust counts.
Total C allocation-call count не измерен: SQLite status даёт live/peak bytes,
а Rust allocator — только Rust allocation calls.
Измерение counters фиксируется до построения JSON. Отдельный executable без counting
allocator даёт timing data. Allocator fragmentation, kernel FD memory и filesystem page
cache не равны requested Rust bytes; RSS/PSS опубликованы отдельно.
Self-sampled research FD counts включают один transient proc-directory FD;
source-lifetime deltas его сокращают. Native product FD grid измеряет child извне.

## 7. Benchmark Methodology

Масштабы: 256, 1000, 10000, 100000, 500000, 1000000. В каждой cell — отдельный process.
Seed shuffle `0x02d0`; source handles повторяются через 97, provenance через 7.
Все кандидаты получают одинаковые identities/операции. Reset к исходному logical order и
очистка journal исключены из timing/counters. Для обычных mutations используются local
inverse resets; shuffle/mixed — full reset. SQLite physical rank gaps/cache/WAL могут
эволюционировать между samples, что является частью repeated-edit workload.

Операции: create, append 1/10/100/10000, remove single/100 scattered, adjacent/far/end moves,
group of 8, positional/ID lookup, windows 50/500, snapshot, shuffle, restore, Undo, 256 mixed moves.
Far source position — min(50000,n−1), target — min(20,n−1); результаты малых n не называются
Move(50000→20). Shuffle выполняет permutation всего текущего order, включая 100k case.

`micro`: структура + одинаковое построение operation input; SQLite transactions включены.
`contract`: **research cost proxy**, revision/counter validation, immutable identity/provenance
checks, full validation snapshots, bounded inverse payload 8/64KiB. Fence содержит accepted
occurrence/generation/epoch/source revision, pending occurrence/intent/generation, native
generation/epoch, exits. Далёкий edit может принять order, но сбросить Undo при превышении budget.
Это не production `QueueEdits`: нет waiting classification, source-restoring leases,
history, native preparation tokens или owner publication. Native qualification опубликована отдельно.
Proxy сохраняет inverse изменённого span с Entry payload; production B1 Reorder хранит
полный ID order. Поэтому availability/charge для короткого reorder большой очереди могут
различаться. Эти цифры нельзя выдавать за exact B1 contract bench или применять его Undo
модель в production. Это отдельное ограничение полноты E1.
Micro Undo использует тот же research journal, поскольку pure order storage не имеет Undo.

Дополнительная сетка mixed-check заранее генерирует один и тот же поток append 1/10,
remove 1/10, replacement occurrence, move single/group 8. Проверяет полный order после
каждой операции. 1000 steps для 256/1000/10000, 256 для 100k, 128 для 500k, 64 для 1M.
Per-step verification/reference work исключены из operation timing/allocation counters;
execution wall time включает их. Сумма latency зависимого потока не является p99.
Этот дополнительный режим добавлен после основной сетки; исходный код измеренных
primary binaries сохранён отдельно в `measured-sources/`, смешивания source hashes нет.

Результаты serial/warm, не isolated-host/hardware qualification. CPU load и source/binary
hashes сохранены. Reset/creation, allocation instrumentation и process RSS не смешиваются
с latency измеряемой операции. CPU hardware counters не измерялись.

## 8. Raw Timing Results

Полная таблица всех operations/scales: `reports/rust_core/nui02d0/comparison-tables.md`.
Машиночитаемые значения: `comparison.json`, `comparison.csv`; первичные samples:
`timing-final/*.jsonl`, execution commands/return codes/watchdogs: `timing-final/executions.json`.
Allocation samples: `alloc-final/`. Незавершённые/failed cells не интерполируются.
Multitype mixed streams: `mixed-timing/`, `mixed-alloc/`, отдельная comparative table;
исходный `mixed` row основной сетки остаётся именно 256 moves, без переименования задним числом.

Повтор старого current-reducer harness @10000: Reorder 2.951 ms, Replace 1.959 ms,
Append 3.291 ms (21 warm samples). Прежние 2.35/1.52/2.54 ms не воспроизведены как
тождественные числа; подтверждён их порядок величины на этом host/build.
Это synthetic isolated elevated-cap reducer path, не native admission @10000.

| Operation @100k | Vec p50 ms | Chunk 1024 p50 ms | SQLite p50 ms | Samples V/C/S |
| --- | ---: | ---: | ---: | --- |
| Append 1 / micro | 0.000040 | 0.000201 | 9.692878 | 31 / 31 / 31 |
| Remove 100 scattered / micro | 1.671942 | 0.038162 | 317.515178 | 31 / 31 / 31 |
| Move 50000→20 / micro | 0.046458 | 0.000972 | 8.014212 | 1001 / 1001 / 1001 |
| Move 50000→20 / contract proxy | 15.445520 | 16.523265 | 90.860643 | 1001 / 1001 / 1001 |
| Snapshot / micro | 0.047239 | 0.363253 | 15.616872 | 31 / 31 / 31 |
| Find ID → position / micro | 0.044073 | 0.047679 | 20.265309 | 31 / 31 / 31 |
| Shuffle / micro | 0.091832 | 0.099126 | 680.271337 | 31 / 31 / 11 |

Observed maximum Move @100k / micro: vec 0.093 ms, chunk1024 0.018 ms, sqlite 410.483 ms. Это не qualified p99.

| Initial order / micro | Rust requested retained bytes | SQLite C live bytes | Whole process RSS / PSS KiB |
| --- | ---: | ---: | ---: |
| vec / 100000 | 2400000 | 0 | 7632 / 5427 |
| chunk1024 / 100000 | 2403376 | 0 | 7848 / 5445 |
| sqlite / 100000 | 308 | 2230216 | 9344 / 6485 |
| vec / 1000000 | 24000000 | 0 | 49936 / 47662 |
| chunk1024 / 1000000 | 24031640 | 0 | 50108 / 47700 |
| sqlite / 1000000 | 308 | 2230272 | 30680 / 27764 |

Whole-process values включают generator input (2400000 / 24000000 bytes) и runtime/library mappings; source/provenance tables отсутствуют. Не складывать эти RSS с baseline приложения как независимые budgets.

Первый append @100k увеличивает retained Rust bytes Vec на **2400000** (order capacity становится 4800000 bytes, ≈4.58 MiB), chunk на **18480**. Initial Vec 2.29 MiB проходит ориентир 4 MiB, mutated capacity — уже нет. Snapshot @100k: Vec 1 Rust allocation / 2400000 peak extra requested bytes; chunk 8 / 3145728; SQLite 100017 / 3145744 плюс C allocator. C/Rust allocation counts не взаимозаменяемы.

Все 36 allocation cells завершились. Основная timing grid: 35/36 completed и 1 watchdog (SQLite @1M / contract). В последней cell завершены create и 19 операций; только 256-move stream не завершился за 300 s общего cell wall time. Setup/reset входят в watchdog, но не operation latency. Это не per-edit deadline и не свидетельство невозможности SQLite хранить 1M. Failed cell/raw samples сохранены.

Multitype mixed stream (сумма **operation** timings; verification excluded):

| N / steps / suite | Vec ms | Chunk ms | SQLite ms |
| --- | ---: | ---: | ---: |
| 100000 / 256 / micro | 4.172 | 0.543 | 9920.772 |
| 100000 / 256 / contract | 3113.950 | 3354.972 | 24647.115 |
| 1000000 / 64 / micro | 55.699 | 0.677 | 9448.899 |
| 1000000 / 64 / contract | 25401.780 | 25192.482 | 46380.385 |

Все 36 mixed timing и 36 mixed allocation cells — PASS, с проверкой состояния после каждой правки. Полные таблицы: `mixed-comparison.md` / JSON. Primary grid, multitype stream и production callback costs — разные типы evidence.

## 9. Tail Latency

Публикуются raw samples, p50 и observed maximum. У far-move @100k есть 1001 warm sample,
но одна process run на cell; repeated inverses не возвращают SQLite к идентичным physical
ranks/cache/WAL. Поэтому qualified p95/p99 по независимым полным запускам **не заявлены**.
Большие bulk/durable/mixed operations имеют меньше samples; counts сохранены в каждой row.
Цель native Move p99 ≤1 ms не квалифицирована. Максимум synthetic structure operation
не заменяет callback-to-snapshot или native audio deadline.

## 10. OrderStore Correctness

6 configurations (Vec, четыре block sizes, SQLite) × 3 seeds (`0x02d0`, `0xcafe`, `0xfeed`)
× 3000 sequential operations = 54000 differential steps. После каждого шага сравниваются
полный order с source/provenance handles, length, positions/ID/window, revision rejection и
неизменность rejected state. Reference — отдельная простая VecDeque/BTreeSet model,
не использующая candidate internals или contract planner. Включены duplicates, inserts,
removes, range moves, shuffle, invalid range, identity reuse, stale revision и recent Undo.
Дополнительная mixed grid даёт 20688 проверок полного состояния после каждого шага; allocator replay повторяет те же workloads и не считается независимыми новыми сценариями.
Отдельно проверены token rejection, fence changes, counter exhaustion, bounded journal,
SQLite gap exhaustion/compaction, rollback, orderly close/reopen recovery. Отдельный SIGKILL внутри незакоммиченного native-candidate DELETE @100k сохранил точный order hash и integrity_check=ok. Это не power-cut test.
Каждая benchmark operation дополнительно заканчивается проверкой точного baseline reset.
Это не доказательство production waiting/provenance/Previous semantics на 1M.

## 11. Source Authorization Findings

Использован настоящий `LibraryReader::authorize`, не альтернативная authorization system.
`resolve` проверяет revision/location stamp; authorize проверяет root anchor, открывает
компоненты O_NOFOLLOW beneath root, проверяет stamp **на открытом FD**, полный SHA-256,
cancellation и revision после проверки. Простого `stat(path)` нет в роли новой authority.

**Критический migration hazard:** в `ApplicationOwner::open` отсутствие записи в `bound_local` для local QueueEntry ведёт в `SourceSpec::AutomaticLocal(path)`; `source_for` при том же отсутствии создаёт `SessionSource::Local`. Сейчас invariant «library-bound live occurrence присутствует в bound_local» удерживается production admission/retention. Просто удалить cold bindings и оставить QueueEntry означает потерять также классификацию авторизации и попасть в legacy path reopen/legacy Undo source. Это не безопасное source decoupling и отмечено **REJECTED_WITH_EVIDENCE**, без реализации такого обхода. BoundLocal / LegacyLocal / Remote identity-policy reference должен сохраняться независимо от наличия открытого lease; будущая неготовность bound source не должна трактоваться как разрешение legacy fallback.

Важное уточнение baseline: `PinnedLocalFile::check` проверяет **и path, и исходный FD**
по dev/inode/length/mtime/ctime. Pinned FD не обещает воспроизводить удалённый файл.
Он также не является immutable encoded-file snapshot.

* Неизменённый файл: reauthorize даёт equivalent pin и то же QueueEntry; после drop всех
  старых leases повторное открытие существующей authority успешно.
* Delete / other bytes / identical bytes with new inode / final-component symlink:
  old pin check и existing authorize отвергают источник.
* Path + прежний digest + новый `PinnedLocalFile::verify` принимает identical bytes/new inode,
  но pin не equivalent оригиналу; настоящая Library authority его отвергла.
  Такой обход **REJECTED_WITH_EVIDENCE** и не внедрён.
* После metadata revision old pin остаётся valid; authorize с old revision получает
  StaleRevision, с current revision даёт тот же QueueEntry. Нужна явная renewal policy,
  нельзя тихо принять другую representation после rescan.
* После rename authorized root + symlink на тот же original directory old pin check
  проходит, existing reauthorize отвергает root anchor. Это **различие доступности**:
  более строгий отказ безопасен, но не поведенчески эквивалентен старому lease.

## 12. FD / Source Lifetime Results

Source-lifetime PoC скопирован только в examples изолированной library workspace.
100000 `queue_source` от одной `AuthorizedLibrarySource` сохраняют различные occurrence IDs,
одинаковую representation и **один** media FD: Arc sharing уже существует. В этом debug
process VmRSS 94968 KiB, anonymous 54088 KiB — heavy production DTO tuples, не thin order.
256 независимых authorizations одного файла: +256 FD; 256 distinct sources: +256 FD;
после drop leases count возвращается к исходному.

Debug authorization одного 60-second FLAC: first 19.823 ms, unchanged reopen 18.610 ms.
Это два отдельных observations, не latency distribution и не release/native deadline.

Ответ E2: **не доказана fully compatible source-bound queue @100k с size-independent
общим media FD budget**. Для одного уже авторизованного duplicate source sharing доказан;
для unchanged root/file существующая reauthorization работает. Для arbitrary distinct
sources, exact Undo restoration, revision/root/path changes и remote authorization lifetime
универсальная drop/reopen эквивалентность отсутствует. Ветка general lease eviction остановлена
как `NEEDS_DESIGN_DECISION`; независимый order-store эксперимент продолжен.

Legacy `SessionSource::Local` уже разрешает automatic path open по собственному контракту;
это не authority-equivalent замена library `BoundLocal`. Переклассифицировать pinned library
entries в legacy Local ради FD результата запрещено и здесь не делалось. Удалённые/изменённые
local sources не поддерживаются benign-reopen proof; arbitrary distinct pins не shared;
remote authorization нельзя восстановить из одного logical ID/URL без сохранённой policy.

Remote authorization хранит owned/redacted URL/header/trust/entity evidence вне logical
order; inactive DTO не равен streaming connection. Existing refresh — single-flight,
generation/revision/source guarded, bounded/cancellable. Замена request на один URL теряет
credentials/renewal policy и не является решением. 8 live remote regressions проверили
expired/refresh, changed ETag/entity, cancellation, recovery mutation и request budget.
Длительная real credential pause и 100k independent remote requests не квалифицированы.

## 13. Previous / Undo Compatibility

Previous выбирает history occurrence в authoritative reducer и использует её original bound
source. Для unchanged/deleted/replaced file результаты old pin и existing authorize сопоставлены
выше: unchanged accepted, deletion/replacement rejected, без подмены. Root-symlink и unrelated
library revision обнаружили дополнительные renewal-availability distinctions.

Undo reinsert восстанавливает saved QueueEntry, origin и исходный `SessionSource`, без I/O
reauthorization в restore. Освободить этот exact source и обещать тот же Undo нельзя по
одной лишь reference/path. Предпочтительная совместимая граница — **отдельный bounded
Undo lease pool**, не общий decoder window. До 8 removed sources могут удерживать отдельные FD.
Новые source leases не делят PlaybackFence/order revision authority.

Playback FD budget и process FD budget различаются: current+prepared требует decoder/prebuffer
resources, Undo/history/queue bindings/remote/Library/UI/audio descriptors добавляются отдельно.
Production measurement paused@256: 257 media / 300 total; никакого process cap 3–4 не заявлено.

Дополнительный native probe использует **обычные public SessionHost/Library APIs**, исходный runtime и три реальные BoundLocal occurrences. После A→B удаляется waiting C: order содержит A/B, а Undo сохраняет C и как минимум один его media FD. Затем выполняются source mutation, Previous и Undo. Все 5 cases — PASS (`previous-undo-native/`); ранний двухэлементный вариант также сохранён в `previous-native/`.

| Источник A перед Previous | Old bound pin check | Fresh Library authorize | Actual native Previous |
| --- | --- | --- | --- |
| Unchanged | PASS | PASS | Playing A |
| Deleted | FAIL | FAIL | Rejected Native(LocalSource(SourceChanged)) |
| Replaced bytes/inode | FAIL | FAIL | Такой же typed rejection |
| Identical bytes, new inode | FAIL | FAIL | Такой же typed rejection |
| Root renamed, symlink to original root | PASS | FAIL | **Playing A** |

Это реальное отличие воспроизведения, не только различие low-level проверок. При неудачном Previous baseline переходит Playing→Failed, native generation 2→3 и logical exits 1→2, при неизменной queue revision **2**. Проверять один order revision недостаточно. Во всех пяти cases последующий Undo отвергнут как PlaybackChanged, а FD удалённого C освобождён (0 после fence). Raw snapshots фиксируют accepted/pending, native generation, media epoch принятой occurrence, failure, history, origins и Undo. Проверка нового источника до отправки Previous может изменить также failure/fence timing; её нельзя тихо объявить эквивалентной старому bound open.

Это mechanism/source-lifetime evidence на n=3, **не новый PCM oracle, не bounded-window implementation и не native100k qualification**.

## 14. Gapless / Race Findings

E2 не прошёл универсальный behavioral compatibility gate. Поэтому новая playback-window state
machine не создана. Сценарий с 100k, late X authorization, stale B completion, Previous, Undo,
UI release и asynchronous EOF **не квалифицирован**; synthetic journal не выдаётся за его proof.

68/68 unchanged native PCM cases прошли: exact accepted PCM против independent oracle,
natural/prepared handoff, duplicate occurrences, pending/prepared remove/reorder, commit/revoke,
Previous/replay, strict-fence Undo, source failure, Stop/Shutdown и cleanup. Дополнительно
ordinary runtime, finite terminal races, pause races и pause failure — PASS на private PipeWire.
Все raw event/native lifecycle traces сохранены в `native-pcm-raw/` и `runtime-checks-final/`.

| Future window | Возможная польза | Неизмеренная цена / gate |
| --- | --- | --- |
| current + successor | Один подготовленный next | Остаются Undo leases и source identity/reacquisition policy |
| + optional previous | Меньше Previous authorization latency | Дополнительный lease/decoder policy, не решает arbitrary history |
| current + 2 successors | Больше preparation lead time | Дополнительный decoder/PCM memory; existing protocol expansion требует design |

Таблица — design analysis, не measured decoder/window comparison.
Strict order при late Play Next может дать controlled gap; locked successor требует явного
изменения видимого next/order и уведомления. Silent clamp не допустим. По текущим условиям
не выбирается новая product policy. После подготовки физического deadline абсолютный gapless
невозможен по одному обещанию; уже отданный PCM не откатывается.

## 15. Native Feasibility

**NATIVE_100K_NOT_QUALIFIED.** Нет bypass admission, увеличения глобального MAX_QUEUE,
второго authoritative order или source-unsafe native prototype. Pure order memory/time
и 100k source-sharing DTO experiment не смешиваются с production certificate.
68 PCM cases проверяют прежний bounded runtime. Wrapper сообщает PARTIAL_DEVELOPMENT_RUN
из-за явного `--binary`; это ожидаемый статус development evidence, а не failed PCM case.

## 16. UI Integration Implications

Adapter сохраняет queue-row Arc при ordinary progress, но owner `SessionSnapshot` продолжает
собирать полный `Vec<QueueEntryId>` и handle snapshot копирует order/history. На 100k это
линейная publication/copy стоимость независимо от выбранного OrderStore. Полный Slint queue
model refresh и source/provenance maps также нельзя считать бесплатными.

Нужны revision-keyed immutable projections и bounded windows поверх того же owner; UI не
должен хранить вторую authority. Это отдельный migration step с existing callback tests.
Прежние software UI tests и реальные visible/hidden/released resource workloads прошли.
GPU, hardware latency и 100k UI publication не квалифицированы.

## 17. CPU / RSS / PSS / FD Comparison

Evidence разделено: pure order latency (`timing-final`), allocator (`alloc-final`), real app
resources (`e0-final`, `e0-eof`), correctness/native PCM, source-lifetime experiment и расчёты.
Все operation tables и memory grid опубликованы отдельно. Process RSS включает generator
baseline/input и allocator retention; это не production RAM @100k.

0.45-second product sampling windows дают слишком грубые CPU ticks для надёжного calibrated
CPU comparison. Owner coordination, snapshot publication, source resolution, decoder/prebuffer,
Slint refresh и background maintenance не измерены в полном новом native path. Microbench
не доказывает ни экономию RAM приложения, ни system p99, ни попадание в 50–70 MiB RSS.

Отдельный persistence diagnostic (`persistence/result.json`) подтвердил exact recovery после SIGKILL внутри незакоммиченного DELETE @100k: before/after order SHA-256 совпали, integrity_check=ok. На другом workload — 100 moves в один сужающийся rank gap — выполнены 3 compactions: kernel-accounted write_bytes **126390272**, WAL file growth **10938632**, database page bytes **10428416** при 2400 bytes логически перемещённых Entry payload. Это отдельный Python/SQLite I/O experiment с теми же schema/rank/durability правилами; не Rust latency sample, не SSD wear factor и не средняя стоимость произвольного Move. EXPLAIN QUERY PLAN positional query: SCAN q.

Requested 2 MiB SQLite cache не включает filesystem page cache; последний не приписан process RSS/PSS и отдельно не профилирован. Rust requested-live peak также не видит внутренний overlap старого/нового allocation внутри System.realloc; это не абсолютный physical temporary RAM bound.

## 18. Complexity and Maintenance Cost

| Area | Thin Vec | Chunked | SQLite-backed live order |
| --- | --- | --- | --- |
| Queue storage/reducer | Compact projection + source/provenance tables; preserve IDs/validations | То же + block splits/merge/index invariants | То же + transaction/error/recovery semantics |
| Snapshots | Contiguous cheap copy; publication остаётся O(n) | Flatten/window API, block-copy behavior | Query/materialization/cache coherency |
| Undo | Existing bounded inverses/fence/source restoration сохраняются | То же + cross-block edits | То же + native/DB atomicity failure boundary |
| Library/source auth | On-demand policy gate нужен независимо от store | То же | DB persistence не заменяет authorization |
| Native/prepared | Сохранить current control/epoch authority | То же | Disk I/O не должен попасть в native audio thread |
| UI/lifecycle | Revision-keyed projections и windows | То же | Дополнительный cancellation/loading path |
| Operational burden | Малый дополнительный state surface | Block tuning/fragmentation/index correctness | Schema, ranks, compaction, WAL, migration, durability и recovery |

Любая из трёх архитектур требует больше, чем замены одной collection. Отдельное дерево
добавило бы ещё balancing/index invariants и не отменило бы источники/snapshots/fences.
Количество строк не использовалось как критерий correctness или migration difficulty.

## 19. Rejected Hypotheses

* «Pinned FD позволяет Previous после удаления файла» — неверно для этого baseline: path check
  отвергает удаление. Это не основание выбросить pin или stamp checks.
* «Cold binding можно удалить из owner map без других изменений» — неверно: map presence сейчас участвует в выборе BoundLocal/legacy path и source-restoring Undo.
* «Path + digest полностью эквивалентны previously authorized source» — опровергнуто same-bytes/new-inode.
* «Реавторизация всегда сохраняет прежнюю доступность» — опровергнуто root-symlink/revision cases.
* «100k duplicates требуют 100k независимых descriptors по типовой модели» — неверно:
  `AuthorizedLibrarySource::queue_source` уже умеет Arc sharing. Текущий UI всё ещё авторизует независимо.
* «24-byte thin record означает столько же total source-bound memory» — неверно, исключает supporting tables.
* «Логарифмический позиционный поиск означает логарифмический group edit» — неверно для prefix-indexed chunks.
* «SQLite OFFSET — O(log n)» — не подтверждено и не предполагалось.
* «Победа order microbench разрешает повышение native cap» — неверно.

## 20. Winner and Runner-Up

**Order-only winner этого PoC: THIN_VEC. Runner-up: CHUNKED, block 1024.** Это предпочтение для логического порядка с целевым размером 100k, не победитель сертифицированной source-bound architecture.

Для всей требуемой системы: **RECOMMENDATION = INCONCLUSIVE; CONFIDENCE = MEDIUM.** Полностью совместимый bounded-source native путь на 100k не доказан. Простая замена pins повторным authorize имеет наблюдаемое отличие Previous; exact Undo требует собственных bounded leases. Не выбирать production migration по одному order benchmark.

Vec оставляется исходной точкой следующего дизайна: micro Move @100k p50 ≈0.046 ms, observed max ≈0.093 ms; full snapshot быстрее chunked; multitype contract proxy @100k 3.114 s против 3.355 s у chunked за 256 edits. Дополнительный block/index state пока не оплачен доказанным full-native выигрышем.

Chunked существенно быстрее чистых дальних перемещений, медленнее full snapshot, требует splits/merges/prefix maintenance и имеет выгоднее capacity growth. Если steady-state order budget ≤4 MiB становится жёстким либо edit-heavy 1M workload становится продуктовым требованием, пересмотреть выбор: эту альтернативу результаты не отвергают.

SQLite reference выигрывает bounded C cache при 1M, но имеет дорогие positional operations, durable commits, compaction и materialization. Это основание держать этот вариант вне hot playback path в следующем PoC; не доказательство о любом возможном SQLite design. Отдельное order-statistic tree не квалифицировано.

MEDIUM: три реализации, шесть масштабов, реальные allocator/RSS/PSS/FD observations, differential tests и native baselines есть; independent native tails, exact B1 scalable contract bench, supporting metadata budgets и новая native integration отсутствуют. Для полной миграции confidence недостаточен.

## 21. Reasons for Choosing the Winner

Correctness/security gates имеют приоритет перед ускорением. Предпочтение простому contiguous
order допустимо только при достаточных измеренных edit characteristics; более быстрый local
move сам по себе не отменяет стоимость validation, publication, source policy и миграции.
Разница microstructure и contract proxy показана отдельно, без заявления о полной runtime latency.

## 22. Exact Migration Path

1. Отдельно решить semantics of unmaterialized sources: admission authorization vs play-time
   access, revision renewal, root/path changes, missing/replaced file, remote expiry, Previous.
   По умолчанию сохранить прежний fail-closed behavior и exact bounded Undo leases.
   Безопасные направления для следующего PoC: совместное использование только equivalent
   existing pins для duplicates; либо расширение **существующей** Library authorization
   на frozen candidate identity + retained root capability + проверку вновь открытого FD.
   Второй вариант требует доказать root/path/revision availability equivalence и явную
   revocation policy; root descriptors включаются в отдельный budget. Path+digest fallback
   не является такой альтернативой. Для remote сохранять existing authorized request/renewal
   metadata в source pool, не копировать secrets в logical entries и не придумывать новый transport.
   Deduplication pins не отменяет authorize/revision/cancellation checks для нового admission:
   cached ItemId/path или старый grant не превращается в разрешение новой пользовательской команды.
2. Внутри существующего owner/reducer ввести typed source/provenance references с полными
   128-bit occurrence IDs. Identity table должна хранить все canonical/selected/representation,
   revision/root/stamp policy данные и не переносить secrets в UI/logical order.
   Source kind/access class (BoundLocal / LegacyLocal / Remote) хранить независимо от lease;
   отсутствие materialized bound source не разрешает automatic path fallback в open/source_for.
3. До cap changes измерить supporting tables, metadata cardinality, history, journal, snapshots,
   UI cache и total process RSS/PSS/FD. Не переносить 24-byte order cost на приложение.
4. Сделать immutable revision-keyed session order/provenance projection и bounded UI windows,
   сохранив one-authority snapshots, stale revision rejection и UI-independent playback.
5. Исследовательский live window подключать к существующему Grant/prepare/revoke/commit,
   cancellable off-RT authorization и native epoch/generation. Не создавать новую playback state machine.
6. Выполнить весь delayed-X/stale-B/Previous/Undo/release/EOF trace и сравнить late-edit policies
   только после source design. Записывать revision, accepted/pending, generation/epoch,
   successor/preparation token, leases, Undo и actual native actions по каждому event.
7. Повторить independent PCM suite, source mutation/fault injection, long mixed edits, UI lifecycle,
   full native resource/latency grid 1000/10000/100000, затем отдельно рассматривать cap.
8. Persistence начать с durable snapshots/recovery вне hot playback path; live disk-backed
   order выбирать только при дополнительной продуктовой необходимости и новых измерениях.

## 23. Production Contracts Requiring Approval

В этом research ничего из перечисленного не включено. Отдельного product/architecture решения
потребуют: drop/reopen policy и ее отличия availability; guarantees Previous/history и source-restoring
Undo; played eviction/lazy continuation; remote renewal semantics; strict vs locked late successor;
повышение admission/payload caps; persistence/crash guarantees. Локальная замена order representation
не разрешает ослабить любой из этих контрактов. Прежняя авторизация остаётся единственной.

## 24. Preservation Evidence

Все **895/895** исходных файлов побайтно совпали с initial hashes; HEAD, index, прежний tracked diff и staged diff также совпали. Итоговый
`preservation.json` и `nui02d0-only.patch` отделяют новый research от прежних dirty changes.
Production-файлы и существующие native cases/oracles не редактировались. Новый crate — отдельный
workspace, runtime experiment — только в frozen isolated copy. Ни reset/clean, ни git add, ни
автоматического commit не выполнялось.

Ponytail использован только как заключительная локальная проверка после функциональных
regressions. Архитектурные contracts не сокращались; отдельный simplifying rewrite не сделан,
поскольку измеренный выигрыш и semantic equivalence такого дополнительного изменения не доказаны.
`cargo fmt` недоступен в установленном toolchain; это не скрыто и не объявлено PASS.

## 25. Remaining Risks

Нет доказательства global source FD cap при arbitrary distinct occurrences. Metadata/provenance
cardinality может доминировать thin order; expensive validation/publication остаются O(n).
Warm synthetic timings на обычном desktop host не являются qualified native tails. Нет heap-profiler
attribution, нового window comparison с decoder/PCM costs, полного native100k или 100k Slint UI.
Данные о безопасном benign reopen не доказывают отсутствие всех races файловой системы.
Remote long-pause credential renewal покрыт лишь существующими bounded fixtures/model tests.

## 26. Reproduction Commands

Полная последовательность, hashes и explicit commands — в evidence execution JSON, build logs,
`environment.json`, `fixture-links.json`; benchmark contract описан в crate README.

```sh
# Restore the exact dirty baseline into a fresh directory, not clean HEAD:
mkdir /tmp/liteplayer-nui02d0-baseline
tar -xzf reports/rust_core/nui02d0/baseline.tar.gz -C /tmp/liteplayer-nui02d0-baseline
# Validate against initial-hashes.json; recreate fixture/evidence links per fixture-links.json.

cargo test --manifest-path native/research/queue-shootout/Cargo.toml --locked --offline -j 1
cargo build --manifest-path native/research/queue-shootout/Cargo.toml --locked --offline --release -j 1
# Save the uninstrumented binary, then build and save --features count-alloc separately.
python3 tests/qualification/run_queue_architecture_shootout.py --binary /absolute/path/to/timing-binary --out /tmp/nui02d0-timing --kinds vec,chunk1024,sqlite
python3 tests/qualification/run_queue_architecture_shootout.py --binary /absolute/path/to/allocation-binary --out /tmp/nui02d0-alloc --kinds vec,chunk1024,sqlite --repeats 3
python3 tests/qualification/run_queue_architecture_resources.py --binary /absolute/path/to/frozen-release-app --out /tmp/nui02d0-resources
python3 tests/qualification/run_queue_architecture_resources.py --binary /absolute/path/to/frozen-release-app --out /tmp/nui02d0-eof --eof-only
# Copy queue_architecture_source_lifetime.rs into the frozen library's examples/nui02d0_sources.rs.
# Build with cargo -j 1 --locked --offline, run with absolute output-dir and corpus/000.flac arguments.
python3 tests/qualification/run_queue_scalability_checks.py --binary /absolute/path/to/frozen-runtime-tests --out /tmp/nui02d0-runtime
python3 tests/qualification/run_headless_authority.py --binary /absolute/path/to/frozen-runtime-tests
python3 tests/qualification/run_queue_architecture_shootout.py --binary /absolute/path/to/mixed-timing-binary --out /tmp/nui02d0-mixed-timing --kinds vec,chunk1024,sqlite --mode mixed-check
python3 tests/qualification/run_queue_architecture_shootout.py --binary /absolute/path/to/mixed-allocation-binary --out /tmp/nui02d0-mixed-alloc --kinds vec,chunk1024,sqlite --mode mixed-check
python3 tests/qualification/run_queue_architecture_persistence.py --binary /absolute/path/to/timing-binary --database /absolute/path/to/completed-sqlite-100000-micro.sqlite --out /tmp/nui02d0-persistence
# Copy queue_architecture_previous.rs into frozen runtime examples/nui02d0_previous.rs and build with -j 1.
python3 tests/qualification/run_queue_architecture_previous.py --binary /absolute/path/to/native-previous-example --fixtures /absolute/path/to/corpus --out /tmp/nui02d0-native-previous
python3 tests/qualification/summarize_queue_architecture.py --evidence reports/rust_core/nui02d0
```

Paths embedded by Cargo matter for ignored fixtures and sealed qualification roots. Restoring sources
to a different directory requires recreating authorized evidence/fixture layout, not bypassing validation.
Source-lifetime mutation fixtures live only in owned experiment output. Prior failed experiments,
draft timings and build failures retained; final tables only consume final-grid outputs.

## 27. Final Status

| Status | Result | Основание |
| --- | --- | --- |
| E0_RESOURCE_ATTRIBUTION | **PARTIAL** | Local native grid / FD targets / smaps завершены; нет heap-profiler decomposition и полного remote count grid. |
| E1_ORDERSTORE_SHOOTOUT | **PARTIAL** | Pure structures и differential/mixed checks PASS; один timing watchdog, proxy не exact B1 inverse/waiting/source protocol; supporting tables не измерены. |
| E2_SOURCE_LIFETIME | **PARTIAL** | Duplicate sharing и benign reopen доказаны; native Previous counterexample + exact Undo leases препятствуют общей drop/reopen совместимости. |
| E3_GAPLESS_WINDOW | **PARTIAL** | 68 baseline cases PASS; новый bounded window и полный delayed-X/stale-B/Previous/Undo/release/EOF сценарий не квалифицированы после E2 gate. |
| E4_NATIVE_FEASIBILITY | **NOT_QUALIFIED** | NATIVE_100K_NOT_QUALIFIED; реальные native source-mutation/Undo probes только на трёх occurrences, production cap 256. |
| E5_SYSTEM_COST | **PARTIAL** | Измерены app ≤256, synthetic до 1M, source lifetime и DB I/O; нет полного нового native100k callback/RAM/FD path. |

**RECOMMENDATION = INCONCLUSIVE**

**CONFIDENCE = MEDIUM**

Order-only preference: THIN_VEC; runner-up CHUNKED (1024). Source-aware production migration не выполнена.

Partial/Not-qualified results are intentional stop-gate outcomes, not permission to deploy an
untested source policy. Успех отдельного synthetic candidate не означает production certification.
