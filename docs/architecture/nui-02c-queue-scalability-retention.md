# NUI-02C — Queue scalability, retention and performance qualification

## 1. Executive Summary

NUI-02C устраняет подтверждённые повторные поиски в существующем reducer и его окружении. Единственным владельцем очереди остаётся QueueReducer. Нет нового queue framework, playback state machine, постоянного ID index, Append primitive или lazy provider. Production cap в обоих публичных слоях остаётся **256**.

Алгоритмическое улучшение, synthetic timing, реальные PCM и product resource measurements — разные доказательства. Большие synthetic очереди не квалифицируют native admission. Итоговые значения и статусы приведены в разделах 12–16 и 20; raw evidence находится в `reports/rust_core/nui02c/`.

## 2. Initial HEAD & Git State

Initial HEAD: `f7485adf555afee10539ead88284c1425353504c`. Рабочее дерево содержало незакоммиченные UX/NUI/library изменения. В репозитории и родительском дереве AGENTS.md не найден. Git remotes отсутствуют.

До первой правки сохранены `preservation/status.txt`, `head.txt`, `baseline.patch` (binary diff относительно HEAD), `index.patch`, SHA-256 и `originals.tar.gz` с 31 исходным modified/untracked файлом. Исходный reducer для differential replay взят из **initial dirty tree**, а не из HEAD. Отдельная release baseline сборка восстановлена из этого же снимка поверх копии native source tree; её manifest и binary hash находятся в `baseline-release.json`.

Ничего не staged и не committed. Патч этого этапа следует применять только поверх сохранённого начального дерева. Безопасная последовательность фиксации: сначала отдельно проверить и зафиксировать предыдущие этапы из initial snapshot; затем применить NUI-02C delta и повторить проверки. Не вычленять пересекающиеся этапы посредством `git add .`.

## 3. Current Architecture

Graphify вызван через `list_repositories`, затем `list_workspaces`: авторизованных workspaces нет. Граф и coverage недоступны; `graphify.json` фиксирует отказ. Нельзя выдавать локальный анализ за Graphify impact report. Ни исходники, ни репозиторий в новый remote index не загружались.

Локальная цепочка зависимостей:

```mermaid
flowchart LR
  UI[Slint callbacks] --> Adapter[adapter worker]
  Adapter --> API[SessionHandle ingress]
  API --> Owner[ApplicationOwner on native owner thread]
  Owner --> Reducer[Single QueueReducer]
  Owner --> Edits[QueueEdits provenance / inverse records]
  Owner --> Native[existing native generation / epoch / Prepared protocol]
  Owner --> Snapshot[readonly SessionSnapshot]
  Snapshot --> Adapter
  Adapter --> Projection[Arc queue rows]
  Projection --> UI
```

SessionHandle authorizes ingress bounds; owner validates source identity, provenance, waiting edits and native successor revocation; reducer validates revision/occurrence permutation and commits atomically. Metadata maps and Undo records are secondary retention data, never playback order authorities. Library pagination remains independent of materialized order.

## 4. Measured Hot Paths

Initial optimized reducer runs воспроизвели NUI-02A: на 10 000 entries Reorder около 97 ms, Replace/Append около 50–51 ms, один membership-equivalent около 22 ms. Это не старые цифры из документа, а новые raw samples в `before/`.

Adapter действительно выполнял два `retain` с `order.contains` на каждом 10 ms проходе, включая неизменившуюся очередь: O((rows + sources) × (order + undo)). Проекция строк уже сохраняла Arc, но всё равно сравнивала metadata всех строк каждый tick. Runtime `refresh_waiting` уже имел invalidation key; при его изменении вызывал линейный `waiting` для каждой записи. `project_origins`, source-map pruning и insertion validation содержали дополнительные повторные membership lookups.

Производительность сборки Cargo нигде не используется как performance metric. Время build logs нужно только для воспроизведения сборок. Allocator call counts и peak temporary allocation bytes **NOT MEASURED**; structural allocation analysis не подменяет heap profile.

## 5. Algorithmic Complexity Before/After

n = materialized order, h = history (production h ≤ 256), m = retained maps, k = inverse group. Hash operations имеют ожидаемую, а не worst-case постоянную стоимость.

| Path | До | После | Проходы / временное владение |
|---|---|---|---|
| Replace existing / Append / PlayNext reducer apply | O(n² + n log n) | O(n log n) | validation clone; один borrowed HashMap старых entries; BTreeSet duplicate validation; clone нового order |
| Reorder apply | два набора n линейных ID searches + BTreeSet | ожидаемое O(n) | validation clone; один borrowed HashMap; remove detects duplicates/missing; n entry clones |
| Adapter retention на изменении | O(m(n+h)) | expected O(n+h+m) membership | один временный HashSet IDs, два retain; BTreeMap deletion overhead остаётся |
| Adapter retention без изменения | два полных retain | O(u), u = Undo retained IDs | без индекса и обхода order/maps; comparison bounded inverse leases |
| Adapter queue metadata progress tick | O(n log m) + string equality | O(1) для queue-row reconciliation | flag локальной map replacement + queue revision; current row остаётся небольшой clone |
| Waiting projection при изменении | O(n² + nh) | O(n log n + h) | один reference position, HashSet history, BTreeMap origin reads |
| Waiting projection progress tick | O(1) key | O(1) key | исходный key сохранён |
| Provenance validation/projection | повторные линейные searches | expected O(n+h) membership + BTreeMap O(log n) | только локальные ID sets; Arc::make_mut по реальному изменению |
| Owner source pruning | O(mn), в том числе на Pause | expected O(n+m), только queue mutation | временный HashSet; Undo restoration prune также indexed |
| Remove / Next / Previous | validation clone O(n); Previous worst O(nh) | без изменения | clone и navigation semantics сохранены |
| remove_waiting_insertions inverse | O(kn + kh), k removals | без изменения | bounded Undo payload; не заменён новым transaction framework |
| Runtime SessionSnapshot / handle snapshot | O(n+h) order/history copy | без изменения | origins/waiting Arc reuse; order/history остаются Vec |

Постоянного индекса нет. Временный HashMap/HashSet повышает scratch allocation на queue mutation; этот trade-off не является обещанием нулевой allocation cost. Снимки/validation clone теперь заметнее относительно устранённой квадратичной работы.

## 6. Changes by File

- `native/liteplayer-queue/src/reducer.rs`: локальный previous-entry index для Replace и permutation index для Reorder.
- `native/liteplayer-app/src/adapter.rs`: retention gate, общий temporary membership set, revision/map-dirty queue projection gate; regression и explicit ignored release benchmark.
- `native/liteplayer-runtime/src/application_owner.rs`: source-map pruning по локальному ID set; пропуск pruning для non-queue command.
- `native/liteplayer-runtime/src/queue_edits.rs`: indexed provenance/insertion membership и batch waiting projection; differential predicates и explicit benchmark. Это исходно untracked файл B1; в NUI-02C patch включена только delta к его сохранённому состоянию.
- `native/liteplayer-queue/tests/scalability.rs`, `native/liteplayer-queue/tests/support/reference_reducer.rs`: deterministic replay против frozen initial implementation, включая private continuation state через Debug equality.
- `tests/qualification/run_queue_scalability*.py`: reproducible synthetic, private-runtime и real-product workloads; существующие runners и PCM oracle не изменялись.

## 7. QueueReducer Optimization

Replace сохраняет порядок проверок: stale revision → capacity → per-entry duplicate detection → exact IdentityReuse against live, accepted, pending, в том же порядке fallback → counter bump → commit. Индекс содержит ссылки, не source leases. Reorder требует равной длины; missing/duplicate ID даёт InvalidOrder до bump. HashMap::remove не допускает повторного occurrence; одинаковый ItemId у разных occurrences не схлопывается.

Clone-then-commit **оставлен**. Полная prevalidation без clone требует доказательства всех поздних отказов (counter, begin/history/exit, pending supersession). COW требует смены владения public entries/history; specialized transactions расширяют объём контракта. Ни один из этих вариантов не оправдан текущими измерениями против сохранённой atomic failure guarantee. Native generation/media epoch, EOF deduplication, adopt tuple и detached_next не изменены.

Differential regression: 6 deterministic seeds × 2 000 шагов, проверка полного reducer state и outcome после каждого шага; Append/PlayNext composition, Remove, Reorder, Replace, Next/Previous, EOF, Stop, pending acceptance и inverse primitives. Отдельно проверены stale revisions, invalid permutation, IdentityReuse/duplicate error precedence, capacity и counter exhaustion. Реальные owner Undo budgets, provenance, lease eviction и playback fences проверены существующими runtime/PCM/UI tests.

## 8. Adapter Tick Optimization

Retention gate читает прежний уже опубликованный SessionSnapshot, а не создаёт ещё один cache. Invalidation facts:

| Trigger | Как обнаруживается | Почему достаточно |
|---|---|---|
| Append/Remove/Reorder/Replace/inverse | queue_revision | authoritative order не меняется без revision |
| Local rows/sources replacement после async receipt | maps_changed | даже замена при той же длине и revision требует reconciliation |
| Accepted identity change / Stop / detached current replacement | accepted ID | row текущего detached occurrence удерживается отдельно |
| EOF/native fence, Undo eviction/invalidation/consumption | undo_retained contents | queue revision при EOF может не меняться |
| Failed/stale authorization без публикации maps | нет map change | нечего удерживать/очищать в этих maps |
| Shutdown | выход worker + join/drop | gate не заменяет retirement |

Pending/history/prepared successor сами по себе не добавляют отдельный root в adapter maps: исходный predicate использует order, Undo leases и accepted rows. Если future contract начнёт удерживать их отдельно, нужно расширить gate вместе с predicate. Смена поколения при том же accepted ID не меняет row retention, но изменение Undo leases всё равно проверяется. Metadata update обязан выставлять maps_changed; единственная текущая точка замены обеих maps делает это до projection.

Queue-row equality/rebuild выполняется только при новой revision или замене rows. Ordinary position update меняет SessionSnapshot/current projection, сохраняя Arc queue rows. Slint уже проверяет Arc::ptr_eq для QueueModel. Это не O(1) всего tick: runtime продолжает копировать Vec order/history и считать next_candidate, handle.snapshot также копирует snapshot.

## 9. Source Retention Analysis

Концептуальный lifetime (не новая state machine):

`Queued → Pending → Accepted → Played/Historical → Evicted`

EOF/adopt оставляет played entry в authoritative order; waiting projection исключает entries до reference и navigation history. History хранит ограниченный стек IDs, не неизменяемый consumption ledger. После Previous запись может снова стать доступной впереди по order. Explicit removal/Replace удаляет live binding; detached current продолжает через native ownership, adapter сохраняет его metadata, Undo может удержать отдельную source lease. Pending removal supersedes intent и revokes prepared successor через существующий owner protocol.

Local authorized bindings удерживают Arc descriptor leases; clone не открывает новый FD, но продлевает lifetime. Каждая независимо авторизованная occurrence может открыть собственный FD даже для того же файла. Remote resolved request budget остаётся **256 KiB** на ingress message; Undo charge — **64 KiB / 8 records**, не process RSS limit. Prepared successor имеет свой lifetime и защищён revision/identity/native tuple. Stop очищает active/pending/Undo и native workers, но сохраняет sources живой очереди для дальнейшего воспроизведения. Shutdown/drop освобождает queue/maps вместе с owner/adapter.

## 10. Previous/History Compatibility

| Сценарий | A: full retention (сейчас) | B: bounded prefix | C: separate historical occurrences | D: compact metadata / reopen |
|---|---|---|---|---|
| Previous в пределах navigation history | reopen live ID | может потерять entry | требует нового lookup/admission пути | требует source reacquisition |
| Replay явно выбранной старой occurrence | прежний ID/source | eviction меняет доступность | нужен перенос обратно в order | возможна новая identity/source failure |
| Remote URL уже недоступен | retained request, renewal policy прежняя | доступ может исчезнуть раньше | source lease нужно удерживать отдельно | reacquisition не гарантирован |
| Detached current / prepared / pending | исходные guards | нужны дополнительные roots | новые owner transitions | нельзя восстанавливать по одной metadata |
| Strict-fence Undo | 8/64KiB, source retained | нельзя evict inverse lease | обе стороны должны согласовать identity | source reconstruction может изменить поведение |
| RAM/FD | O(n) live leases + bounded Undo | O(waiting + retained prefix), только при доказанном eviction | O(waiting + history leases), новый контракт | меньше FD, но сетевой/дисковый reopen и identity risks |
| History navigation назад/вперёд | исходное поведение | consumption != navigation, prefix неоднозначен | необходимо отдельное design решение | необходимо отдельное design решение |

**DESIGN DECISION REQUIRED** только для semantic eviction. Рекомендация этого этапа — сохранить A и явно документировать cap/resource cost. Рассматривать B/C отдельно после определения пользовательского retention window и replay semantics; D не является безусловно совместимой оптимизацией. Нельзя использовать history absence как доказательство, что occurrence больше никогда не потребуется.

## 11. Undo/Provenance Compatibility

Не изменены immutable insertion origin, activation cause, owner inverse ownership, revision/token checks, strict playback fence, typed conflicts, 8-record/64KiB charge и отсутствие Undo Play Now/Redo. Waiting optimization сравнивается с исходной `waiting` predicate на 3 deterministic seeds × 1 000 steps, включая pending, detached, reordered reference, EOF и origin retention. Arc identity при неизменившемся key проверяется отдельно. Source retention predicate остаётся прежним; dummy maps regression проверяет разные roots rows/sources и очистку Undo при неизменной queue revision.

## 12. Capacity Benchmarks

Median reducer apply, ms (до → после):

| entries | Reorder | Replace existing | Append | Clone |
|---:|---:|---:|---:|---:|
| 32 | 0.0021 → 0.0030 | 0.0027 → 0.0033 | 0.0027 → 0.0033 | 0.0008 → 0.0008 |
| 128 | 0.0141 → 0.0117 | 0.0150 → 0.0140 | 0.0147 → 0.0136 | 0.0027 → 0.0027 |
| 256 | 0.0427 → 0.0228 | 0.0386 → 0.0292 | 0.0404 → 0.0388 | 0.0054 → 0.0053 |
| 1000 | 0.7775 → 0.2222 | 0.4447 → 0.1535 | 0.4219 → 0.2415 | 0.0709 → 0.0707 |
| 10000 | 96.4483 → 2.3494 | 51.0849 → 1.5200 | 50.5805 → 2.5410 | 0.6859 → 0.6879 |

На 10000 Reorder ускорился примерно в 41 раз, Replace — в 34 раза. На 32 entries временный hash index дороже старого linear lookup примерно на 1 μs: это измеренный constant-factor trade-off, а не равномерное ускорение всех размеров. Отдельного упрощающего rewrite после этих измерений не выполнялось. Remove/Next/Previous не оптимизированы; их raw measurements сохранены, небольшие различия не приписываются смене алгоритма.

Release metadata helpers (median μs, старый → indexed → unchanged gate):

| helper / entries | old | indexed | unchanged gate |
|---|---:|---:|---:|
| adapter_retention / 32 | 1.343 | 2.604 | 0.030 |
| adapter_retention / 256 | 33.002 | 12.223 | 0.020 |
| adapter_retention / 1000 | 442.482 | 47.289 | 0.020 |
| adapter_retention / 10000 | 42181.281 | 521.530 | 0.030 |
| waiting_projection / 256 | 16.441 | 1.102 | 0.020 |

Один старый membership-equivalent и два реальных adapter retain — разные workloads (около 22 и 42 ms на 10000 соответственно). Indexed retention на 32 entries дороже при изменении; на неизменной очереди полные проходы пропускаются. Gate numbers не включают snapshot cloning и не характеризуют весь tick.

Synthetic workloads используют rustc `-O`, reset reducer вне timing, отдельно composition samples, validation clone внутри apply. Raw ns arrays, rustc/kernel/CPU, source copies, binary/type/wrapper hashes и commands сохранены. Samples внутри одного процесса не выдаются за независимые application launches: представлены median/range, без p95/p99. Старый membership-equivalent намеренно остаётся старым контрольным workload и не является измерением нового adapter.

1000/10000 допускаются только в isolated reducer type copy с увеличенным bound. 100000 — отдельный synthetic identity/clone workload; actual Library pagination проверяется отдельно с corpus из 100000 строк. Production bounds не менялись, длинные входы отвергаются Capacity, не обрезаются молча.

## 13. Real Native Playback Results

68/68 существующих cases повторены на заново собранном diagnostics runtime executable. `native-pcm.json` указывает raw directory и сохраняет все execution records. Accepted PCM побайтно равен reference; oracle save/validate bodies и исходные 68 cases не менялись. Покрыты natural A→B→C, duplicate occurrences, pending/prepared reorder/remove, gapless commit/revoke, Previous/replay, strict-fence Undo, source failure, Stop/Shutdown и FD/task convergence. Wrapper отмечает `PARTIAL_DEVELOPMENT_RUN` из-за явного `--binary`: это development correctness evidence, не новый production certificate.

Ordinary runtime tests и 3 live tests выполнены в private `isolated_pipewire.Server`; counts/commands/hash — `runtime-checks/results.json`. Native facts/sealed qualification authority и production source authorization не ослаблены. Большие 1000/10000 materialized queues через реальный native admission **NOT QUALIFIED**.

## 14. CPU/Memory/FD Measurements

Сопоставимые X11 0.7s-FLAC runs: median RSS / PSS, MiB; FD range. Baseline и final запускались последовательно, каждая точка — отдельный свежий process.

| entries | state | baseline RSS / PSS / FD | final RSS / PSS / FD |
|---:|---|---|---|
| 32 | idle-visible | 69.0 / 51.9 / 31–31 | 69.2 / 53.1 / 31–31 |
| 32 | admitted-visible | 70.5 / 54.3 / 63–63 | 70.7 / 54.6 / 63–63 |
| 32 | paused-visible | 72.6 / 55.7 / 76–76 | 72.8 / 55.9 / 76–76 |
| 32 | paused-hidden | 72.6 / 55.7 / 76–76 | 72.8 / 55.9 / 76–76 |
| 32 | paused-released | 69.8 / 54.3 / 75–75 | 70.1 / 54.6 / 75–75 |
| 32 | playing-released-final | 72.0 / 55.4 / 75–75 | 72.2 / 56.7 / 75–75 |
| 32 | stopped-released | 70.4 / 54.2 / 63–63 | 70.6 / 55.5 / 63–63 |
| 128 | idle-visible | 68.6 / 51.5 / 30–30 | 69.2 / 53.1 / 31–31 |
| 128 | admitted-visible | 71.2 / 53.4 / 158–158 | 71.8 / 55.6 / 159–159 |
| 128 | paused-visible | 73.2 / 56.2 / 171–171 | 73.7 / 56.9 / 172–172 |
| 128 | paused-hidden | 73.2 / 56.2 / 171–171 | 73.7 / 56.9 / 172–172 |
| 128 | paused-released | 70.4 / 54.8 / 170–170 | 71.0 / 55.6 / 171–171 |
| 128 | playing-released-final | 72.8 / 57.1 / 170–170 | 73.0 / 57.6 / 171–171 |
| 128 | stopped-released | 71.0 / 55.6 / 158–158 | 71.3 / 56.2 / 159–159 |
| 256 | idle-visible | 68.7 / 52.5 / 31–31 | 69.1 / 52.9 / 31–31 |
| 256 | admitted-visible | 72.0 / 55.7 / 287–287 | 72.5 / 56.2 / 287–287 |
| 256 | paused-visible | 74.2 / 57.2 / 300–300 | 74.7 / 57.7 / 300–300 |
| 256 | paused-hidden | 74.2 / 57.2 / 300–300 | 74.7 / 57.7 / 300–300 |
| 256 | paused-released | 71.4 / 55.8 / 299–299 | 71.9 / 56.3 / 299–299 |
| 256 | playing-released-final | 73.5 / 57.9 / 299–299 | 74.0 / 58.4 / 299–299 |
| 256 | stopped-released | 71.6 / 56.4 / 287–287 | 72.2 / 56.9 / 287–287 |

В final RSS при playing/released 256 около 74 MiB, baseline около 73.5 MiB; broad memory improvement не доказано и RSS немного превышает 70 MiB. PSS около 58 MiB попадает в исходный ориентир. Это не memory PASS по RSS. Малые изменения RSS/PSS не приписываются алгоритмической оптимизации. FD растёт примерно на один дескриптор на independently authorized local occurrence; одинаковый ItemId/файл этого не отменяет. Stop возвращает число FD к admitted-live-order level, а не к пустой очереди.

CPU ticks сохранены для каждого окна; 10 samples за ~0.45 s дают слишком грубую дискретность для надёжного сравнительного CPU claim. Отдельного calibrated CPU PASS нет. `maps-memory-summary.json` / raw `*-smaps.txt` показывают реальную resident decomposition: mapped app executable около 12.6–12.9 MiB в playing-visible small queue, FFmpeg codec/format mappings около 2.5 MiB каждый, anonymous memory около 3.2 MiB, heap около 2 MiB, software X11 buffer около 2.75 MiB, плюс остальные system/graphics/codec mappings. Это измеренные resident mappings, не доказательство, что весь budget расходуется очередью. Несвязанные подсистемы не переписывались.

Steady-state 8s-FLAC visible/hidden/released samples и raw smaps сохранены отдельно в `steady-baseline/` и `steady-final-isolated/`. Промежуточный `steady-final/` частично пересекался с long-run, поэтому не используется для paired PSS claim.

Product release workloads используют свежую owned Library, один повторяемый local FLAC, одинаковые software renderer/platform/scenario, 32/128/256 source-bound occurrences. Baseline compiled из initial snapshot; current compiled из текущего native source tree. PSS/RSS — реальные `/proc/<pid>/smaps_rollup`, FD — `/proc/<pid>/fd`, CPU ticks — `/proc/<pid>/stat`; raw samples и monotonic timestamps сохранены. PSS зависит от разделения library pages с другими процессами, поэтому одна малая разница не доказывает улучшение памяти. Memory target 50–70 MiB относится к лёгкому режиму, а не обещает тот же budget на 100000 sources.

Append timing включает authorization, owner receipt, adapter polling и наблюдение snapshot. Remove/Undo — callback-to-snapshot upper bounds, не isolated reducer cost. Resume-to-Playing snapshot и transition observation intervals не являются аппаратными time-to-first-audio/gapless latency; gapless correctness подтверждается отдельным PCM oracle. Allocator counts, acoustic latency и calibrated hardware CPU budget **NOT MEASURED**.

## 15. X11/Wayland Lifecycle

**PASS:** оба backend (X11 / Wayland), по три production-bound размера; 6 Undo runs (visible/hidden/released × 2 backend) и 6 прежних lifecycle runs. Raw results: `final-product-x11/`, `final-product-wayland/`. Library 100000: заново проверены 20 страниц, 2100 уникальных строк, model ≤ 100, queue = 0 (`library-100000/result.json`). Это Library-context scalability, не 100000 native sources.

Software Slint запускается на доступных X11/Wayland surfaces и private PipeWire, не управляя пользовательским audio server. Tests проверяют visible/hidden/released, restoration, Undo callback после recreation, source/provenance identity и независимое от UI продолжение. Unit regression проверяет сохранение queue Arc на 100 progress ticks, публикацию на reorder и metadata refresh при неизменной revision. Полная визуальная Queue Focus реализация не входит в этот этап; GPU renderer не квалифицирован.

## 16. Long-run Resource Behavior

**PASS bounded workload:** 256 source-bound entries, 300 строго проверенных generation/occurrence активаций, 31 периодическая Remove/Undo пара, released UI, fixture 0.25 s. Observed sequence span 87.6 s (setup/paused edits не отделены из wall interval). History достигла ровно 256 IDs; Previous после насыщения вернул ожидаемую occurrence и уменьшил depth 256 → 255. Stop завершился Closed, Undo retained bytes = 0, shutdown process exit = 0.

Playing/released FD range: 298–299, Stop FD: 287–287 (31 baseline + 256 live bindings). Playing/released RSS range 72.07–74.53 MiB. Линейного накопления FD по transitions не наблюдалось; это не доказательство отсутствия любой возможной memory leak. Полные samples: `long-run-pass/256/result.json`.

Три ранних workload attempts оставлены как **FAILED_WORKLOAD**, а не PASS: (1) Undo ошибочно ожидался для исторической occurrence, (2) повторный replay intent отправлялся до async acceptance, strict oracle обнаружил пропущенную occurrence, (3) после 300 активаций ожидался Paused, хотя короткий финальный трек уже Ended. Исправлены только preconditions/synchronization test driver, production binary не менялся; sequence/history assertions и PCM oracle не ослаблены. См. `workload-corrections.json` и raw traces.

Private native product workload не записывает собственный PCM oracle: он проверяет наблюдаемые generation/occurrence transitions, history bound, периодические remove/Undo, released UI, FD/RSS/PSS и Stop/Shutdown. PCM для редактирования playback boundaries проверен отдельными 68 cases. Это bounded stress, не multi-hour soak и не hardware qualification.

## 17. Remaining Bottlenecks

- Validation clone глубоко копирует entries/local paths; owner snapshots/handle reads всё ещё O(n+h).
- Previous выполняет линейный lookup для каждого устаревшего history ID; Undo group removal остаётся O(kn).
- Waiting/insertion classification редких bulk edits всё ещё может вызывать `waiting` на группе. Bound/payload limits сохранены.
- Реальный UI callback latency определяется async authorization, snapshot polling и event loop; reducer microseconds нельзя напрямую приравнять к UX latency.
- Live sources/metadata удерживаются order до explicit mutation. Это конечный cap, но не played eviction policy.
- Source budgets и реальные native deadlines на 1000/10000 не квалифицированы. Capacity не повышена.

Lazy Library context остаётся исследовательской границей: frozen view token (sort/filter/revision), stable occurrence allocation при materialization, bounded prebuffer/refill deadline, stale async cancellation, source authorization и explicit Previous/replay policy должны принадлежать существующему owner. LibraryReader остаётся read port; не реализован новый владелец order или 100000 descriptor admission.

## 18. Decisions Requiring Approval

Только новая семантика played eviction/lazy continuation требует отдельного архитектурного решения. Для текущих совместимых оптимизаций дополнительное подтверждение не требовалось. Повышение cap не предлагается к включению без source-aware extended-native qualification. Ponytail применён как локальная проверка ясности после функциональных регрессий: дополнительных сокращений архитектурных контрактов или отдельного «упрощающего» rewrite нет.

## 19. Safe Git Patch & Preservation Evidence

Проверено: 27 из 31 исходных dirty/untracked files побайтно неизменны; изменены только четыре перечисленных production files. HEAD и index остались прежними. Frozen differential reference совпадает с начальным reducer body. Whole-file hashes исходных native PCM cases, oracle orchestration, app UI/main, Queue types и остальных сохранённых файлов совпадают. `git diff --check` — PASS. Отдельная delta содержит четыре modified и шесть новых файлов; application against initial snapshot проверено через `git apply --check`. См. `verification.json`, `final-hashes.json` и `nui02c-only.patch`.

`nui02c-only.patch` и `preservation/` позволяют отдельно review delta и исходное dirty tree. Existing docs, UI implementation/callbacks, source contracts, native PCM oracle и qualification cases сохранены. Патч не включает чужие изменения из предыдущих этапов; полный текущий git diff относительно HEAD сам по себе не является NUI-02C patch.

Commands (из корня репозитория; output dirs должны быть новыми):

```sh
python3 tests/qualification/run_queue_scalability.py --sources reports/rust_core/nui02c/before/sources --out /tmp/nui02c-before
python3 tests/qualification/run_queue_scalability.py --out /tmp/nui02c-after
python3 tests/qualification/run_queue_scalability.py --sizes 100000 --repeats 11 --out /tmp/nui02c-100000
cargo test --manifest-path native/Cargo.toml --locked --offline -p liteplayer-core -p liteplayer-audio -p liteplayer-engine -p liteplayer-library -p liteplayer-queue
SLINT_STYLE=fluent cargo test --manifest-path native/Cargo.toml --locked --offline -p liteplayer-app --features rcg07-tests
cargo test --manifest-path native/Cargo.toml --locked --offline -p liteplayer-runtime --features diagnostics --no-run --message-format=json
cargo test --manifest-path native/Cargo.toml --locked --offline -p liteplayer-runtime --release --features diagnostics --no-run --message-format=json
cargo build --manifest-path native/Cargo.toml --locked --offline -p liteplayer-app --release --features rcg07-tests
python3 tests/qualification/run_queue_scalability_product.py --binary native/target/release/liteplayer-app --out /tmp/nui02c-product-x11 --platform x11 --ui-regressions
python3 tests/qualification/run_queue_scalability_product.py --binary native/target/release/liteplayer-app --out /tmp/nui02c-product-wayland --platform wayland --ui-regressions
python3 tests/qualification/run_queue_scalability_product.py --binary native/target/release/liteplayer-app --out /tmp/nui02c-long --sizes 256 --transitions 300 --duration .25 --allow-replay
```

Для runtime checks/PCM брать executable из Cargo compiler-artifact JSON, затем передавать `--binary` в `run_queue_scalability_checks.py` / `run_headless_authority.py`. Exact resolved paths, environments, linked libraries и hashes сохранены в evidence; исторический filename suffix не является контрактом. Retention benchmark запускается явно из release app test executable с `--exact adapter::nui02c_retention_tests::nui02c_retention_benchmark --ignored --nocapture --test-threads=1`; waiting benchmark входит в runtime checks.

## 20. Final Status

| Gate | Status | Scope |
|---|---|---|
| NUI_02C_OPT | **PASS** | доказанные quadratic paths / tick reconciliation, differential, native и UI regression |
| NUI_02C_RETENTION | **DESIGN DECISION REQUIRED** | semantic played eviction не реализована; существующие leases/history сохранены |
| NUI_02C_CAPACITY | **NOT QUALIFIED** | расширенный native bound 1000/10000 не квалифицирован; 256 baseline проверен |
| NUI_02C_OVERALL | **PARTIAL** | совместимые оптимизации завершены; увеличение вместимости и новая retention semantics не заявляются |

Regression evidence: 287 обычных Rust checks в выбранных core/app/runtime packages, 13 doctests, отдельно 32 example checks (22 повторяют reducer tests и 10 — audit probes), 3 live native race tests, 68/68 PCM cases, 6 Undo UI и 6 lifecycle runs. Ignored benchmarks запущены явно; неисполненные unrelated ignored tests не считаются PASS. GPU, hardware/acoustic latency, allocator counts, extended source-aware native capacity и multi-hour soak не квалифицированы.
