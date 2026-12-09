# LitePlayer — NUI-02D3-Q0: Native Large Queue Integration Feasibility

Дата: 2026-11-07. Isolated Integration Proof of Concept. Evidence: `reports/rust_core/nui02d3q0/`.

## 1. Executive Summary

**Q0_OVERALL = PARTIAL. NATIVE_100K = QUALIFIED в явно ограниченном исследовательском scope. Production migration NOT_AUTHORIZED; production MAX_QUEUE=256.**

Настоящий ApplicationOwner/QueueReducer принял 100 000 occurrences, выполнил Replace/Remove/Reorder/Play Next/Undo, выбрал реальные источники в начале, середине и конце, прошёл native AAC prepared handoff с точным PCM. Один authoritative order сохранён. Проверены 100 000 различных frozen identities; cold admission открыл 0 media FD. Полное приложение с такой очередью ещё не квалифицировано: Slint 100k, viewport/focus, полный pressure/cancellation/resource matrix и часть сочетаний Previous/generation остаются открытыми.

11 финальных scale-сценариев, 5 контролируемых race-сценариев и отдельное редактирование во время playback прошли. Исходные регрессии также прошли. Изменения существуют только в `reports/rust_core/nui02d3q0/isolated`; новые drivers и этот отчёт добавлены отдельно. Финальная сверка выявила один drift исходного untracked test-файла; обе версии сохранены, Q0_BASELINE_PRESERVATION=PARTIAL. Q0 implementation остаётся в isolated copy.

На 100k mixed: admission 617 мс, перестановка 375 мс, запрос 32 строк 0.58–0.71 мс; sampled peak RSS 204.45 MiB. На 100k distinct: admission 696 мс, sampled peak RSS 252.25 MiB. Это диагностические native процессы с retained caller DTO и PCM trace; это не RAM всей production GUI и не обещание производительности на другом оборудовании.

## 2. Initial Dirty Baseline

Фактический HEAD `f7485adf555afee10539ead88284c1425353504c`, branch `fix/eof-auto-01`. На старте Q0 — **1006** tracked/untracked nonignored файлов, а не исторические 987 из D22. Сохранены head/branch/index/status/staged/unstaged binary diff, SHA-256 каждого исходного файла и `baseline.tar.gz`. Источник — текущая dirty копия, не чистый HEAD.

`baseline-verification.json` подтверждает baseline и применение D22 patch; `preservation.json`, `patch-proof.json`, `script-reproduction.json` содержат финальную проверку. Research copy создавалась вне Git, tracked production changes от Q0 отсутствуют. При финальной сверке1005/1006 файлов совпали; untracked `native/liteplayer-runtime/tests/eof_endtoend_probe.rs` отличается путём fixture (`/../../liteplayer-ffmpeg/...` → `/../liteplayer-ffmpeg/...`), origin изменения не установлен. Текущий файл не перезаписан; исходные bytes сохранены в baseline archive, текущие — baseline-drift/current. Полный source manifest отдельно от ignored evidence.

## 3. D0/D1/D2 Evidence Reuse

`predecessor-verification.json` и `source-reuse-verification.json`: проверены 12/12 D0 source artifacts, 945/945 D1.2 isolated source files, 330 D2, 334 D21 и 339 D22 native source files. Проверены manifests и исходный D22 patch. Ключевые AAC/AAC, FLAC/AAC, FLAC/FLAC baseline controls повторены до интеграции.

Переиспользованы D0 Vec approach/counting allocator; D1.2 immutable dense AoS/shared byte arena и typed namespace; D2 ColdSource/LibraryReader/Undo extraction; D21 AAC PCM oracle и desktop/seek controls; D22 isolated native base. D22 FLAC resource certificate остаётся NOT_QUALIFIED: Q0 не включает FLAC prepared permit, MP3 prepared не расширен. Ordinary FLAC используется только для actual source-selection probes.

Graphify вызван для repositories/workspaces: `FORBIDDEN/no_workspace`, список workspace пуст. `graphify.json` фиксирует недоступность; dependency audit выполнен по исходникам и callers, graph coverage не заявляется. Ponytail ограничен условием пользователя «локальное упрощение после функциональной проверки»; отдельного simplification pass не применялось, новых dependencies нет.

## 4. QueueReducer Scaling Audit

Обязательный предварительный gate выполнен до интеграции: `queue-reducer-scaling-audit.md`. Найдены capacity validations в queue/types, reducer, runtime ingress и Undo reinsert; отдельно history=256, 32 ingress slots, 64 event slots, journal=8 records/64 KiB. Native decoder не содержит logical queue cap.

```mermaid
flowchart TD
 Commands --> ApplicationOwner
 ApplicationOwner --> QueueReducer
 QueueReducer --> Order[authoritative entries Vec]
 Order --> PositionIndex[derived ID to position cache]
 ApplicationOwner --> ColdSource
 ColdSource --> SourceTable[immutable AoS and byte arena]
 SourceTable --> FrozenCandidate
 FrozenCandidate --> LibraryReader
 LibraryReader --> Lease[authorized lease]
 Lease --> NativePlayback
 Order --> Window[read only window]
 Window -. proposed Q1 wiring .-> Adapter
```

Transactional reducer clones O(N) order even for playback commands. Replace validates identities, Remove shifts, Reorder rebuilds O(N); original payload clones allocated per path. Undo reorder validation had repeated linear searches O(N²). Owner rebuilds maps/projections on revisions; legacy snapshot clones full IDs; Adapter traverses/materializes the full UI model. These costs are measured below, not hidden by a separate metadata queue. Repeat/shuffle have no current authoritative commands; no semantics added.

## 5. Production Cap Preservation

Root `native/liteplayer-queue/src/types.rs` сохраняет MAX_QUEUE=256 и исходный SHA. В isolated candidate публичный MAX_QUEUE также 256; новый QUEUE_CAPACITY выбирает 100000 только с non-default `large-queue`. История остаётся 256. Default-cap regression binary собран без large-queue. Feature flags не включены в production и не являются разрешением migration.

## 6. Experimental Capacity Mechanism

Минимальные Cargo features `large-queue` и `thin-order` прокинуты queue → runtime → app только в isolated tree. Capacity используется всеми реальными admission/reinsert checks; bounds удалённого протокола, journal и event/command slot counts не расширены. До thin integration пройдены реальные 257/1000 controls с полным QueueEntry=136B.

Нет ручного заполнения reducer.entries в native qualification. `replace_sources` отправляет typed envelope, owner проверяет frozen mappings и вызывает существующий reducer. Превышение 100k отвергается ingress с Capacity; duplicate IDs, identity reuse, stale revision отвергаются атомарно. Существующая QueueReducer implementation остаётся единственной.

## 7. Thin Logical Order Integration

В thin build Vec содержит QueueEntry=**24B**: occurrence ID (16B) + Arc payload (8B). Payload хранит прежние canonical/selected/representation/path/revision fields; Deref сохраняет чтение, DerefMut использует Arc::make_mut и прежнюю value semantics. Это 2.4 MB записей для 100k, **не полная стоимость очереди**. Payload, Arc headers, maps, snapshots, provenance, source table и caller DTO учитываются отдельно.

Derived ID→position cache проверяет ID в найденном slot и использует линейный fallback при устаревшем cache из-за legacy public Vec access. Он перестраивается после mutations; не задаёт порядок и не сохраняет отдельную history. Cache исключён из логических Debug/Eq; исходные differential tests не переписаны.

Повторное вычисление waiting set заменено одним проходом, проверки permutation/inverse используют sets с теми же predicates. Owner переиспользует order Vec только при неизменной revision и пропускает повторный prune при неизменном наборе retention owners. Проверки fences/source/epoch не удалены. Обратная сторона — O(N) cache/reindex и Arc traffic остаются; Undo micro p99 немного ухудшился, см. §23.

## 8. SourceTable Integration

Действующий D1.2 Mode::Arena/Policy::R1: immutable dense source rows + shared byte arena. Никакой новой source authority. В distinct workload table содержит 100000 source records: 99998 реальных FLAC из зарегистрированного corpus + 2 AAC/MOV для qualified prepared boundary. Row=184B, source capacity=18400000B, path payload capacity=1100400B, path span capacity=800808B, contexts capacity=32B. Это storage metrics, не RSS всего процесса.

Corpus содержит 100000 реальных отдельных 574B native FLAC с различными library identities/inodes/metadata. После remount dev54→dev53 сохранён старый catalog (`corpus/library-dev54.db`), выполнены новая trusted root registration и фактический scan 100000 файлов (~79.96 с). `catalog-relocation.json` и `current-catalog/execution.json` объясняют новую frozen identity; старые stamps/records не исправлялись. Текущий `corpus/library.db` — явный symlink на новый catalog.

## 9. Occurrence/Source Identity Mapping

Same workload: 100000 уникальных occurrence IDs → 1 реальная frozen source. Mixed: 100000 IDs → 2 разные AAC frozen sources. Distinct: 100000 IDs → 100000 frozen records. Equal-bytes: 2 отдельных copied AAC файла имеют одинаковый representation digest и разные canonical/selected identities; occurrence IDs не сливаются.

`ColdSource::for_occurrence` копирует typed reference с новым ID, не mint-ит authorization. Forged canonical в cloned payload отвергнут IdentityReuse, original очередь/revision сохранены. В 17 выбранных large runs owner trace допускает только BoundLocal/None, LegacyLocal fallback отсутствует (`measurements.json/authority_checks`). Provenance PlayNext сохраняется после owner projection и Undo.

## 10. SourceKey Namespace/Lifetime

SourceKey — namespace + slot locator (16B), не permission. ColdSource сверяет table/key/entry identity; bind восстанавливает original frozen candidate и обращается к LibraryReader. Полные SHA, root/stamp/revision validation остаются исходными.

Generation race публикует G2 с теми же frozen candidates, отвергает старый G1 key на G2, retire G1, завершает старую authorization и отбрасывает stale result. После worker release G1 strong_count=1 (только явно удерживаемый caller), после drop weak истекает; G2 тоже освобождается при shutdown. Новая очередь не получает source под старым locator.

## 11. Bounded Lease Ownership

Logical occurrence, frozen source, authorization lease, prepared binding и decoder остаются разными владельцами. Caller SessionSource vector и owner cold map удерживают metadata/table, не cold media FD. Pending LibraryReader worker может временно владеть root/media FD; accepted/native current и prepared successor имеют отдельные права; stop cancellation не обязан синхронно закрыть FD held SHA worker.

Retained media FD учитываются как active + prepared + in-flight authorization + explicit hot/history/exact Undo/restored warm retentions + cleanup overlap. Финальные cold phase snapshots: admitted=0, paused/current=2, prepared=4, cold Stop=0, shutdown=0 при всех размерах. Native total owners=[0;7], IOworkers=0 после shutdown. 10ms sampled peak=4 в финальных scale runs; это не глобальная гарантия ≤4, предыдущие D22 transient observations=5 сохранены.

Exact warm Undo намеренно сохраняет исходное pinned право: в 100k warm case Stop оставляет **1 media FD**, shutdown закрывает его. Journal 64 KiB не ограничивает суммарное число уже восстановленных warm rights при произвольной серии Undo. Их политика не изменена; глобальный budget — отдельное решение. Q0_BOUNDED_LEASES PASS относится к проверенным cold workloads с явными warm exceptions.

## 12. Actual 100k Admission

Каждый большой run проходит действующие переходы 0→1→256→257→1000→10000→100000 через `replace_sources` и completed receipts; сверяются весь expected ID order и revision+1. Затем Remove100000→99999 и exact cold Undo→100000. В native runtime реально 100000 reducer entries, а не 256 entries и внешний index.

`final-scale/*/{timings,states,owner-events}.jsonl`, `result.json`, `table.json` содержат actual counts, IDs, history, grants и ресурсы. Все 11 выбранных cases проходят один ignored behavioral test каждый; runner проверяет test listing и «1 passed», отсутствие test не считается PASS. Admission timing включает caller envelope clone, owner validation и readback snapshot; source-build timing отдельно и исключает предыдущую SQL selection. Полный elapsed/CPU включает её.

## 13. Queue Mutation Correctness

Проверены Replace/admission, Remove one, полная distant permutation и возврат, source insertion с PlayNext provenance, Insert Undo, Remove Undo, atomic rejection duplicate/forged/stale/overcapacity. При native playing edit 100k reorder отменяет старый grant, затем вновь готовит правильного successor; весь expected reducer order совпадает. Старый queued commit не применяется.

Micro workload вызывает тот же QueueReducer для append/head/middle insert, head/middle/end remove, contiguous/distant reorder, traversal, ID snapshot и waiting restoration. 88 groups ×101 repetitions, correctness assertions проходят. Synthetic metadata micro не заменяет native workload. Remove-many отдельной native командой здесь не квалифицирован, Replace sources не даёт права менять frozen identity под существующим occurrence ID; custom source replacement policy не введена.

## 14. Play Next/Remove/Reorder

В 100k case сначала удаляется последний unplayed occurrence, вставляется новый ID с исходным typed source и PlayNext origin, сверяется next и выбранная строка, затем двумя Undo восстанавливается исходный порядок/ID. Это существующий insert_sources_with_origins path, не второй queue.

Mixed distant reorder=374.91 мс, distinct=387.91 мс; compound Remove + PlayNext +2Undo=1605.74/1719.41 мс. Это compound latency, нельзя приписать её одному Undo. Native per-operation allocation/copy counts для этой цепочки не инструментированы; release reducer micro приведён отдельно. Reorder100k требует inverse IDs около1.6 MB и не помещается в неизменный 64KiB journal: RetentionBudget ожидаем, порядок меняется корректно, Undo этой перестановки недоступен. Возврат делается обычной новой Reorder command.

## 15. Previous/History

В actual100k runtime после prepared EOF выбираются позиции 0/50000/99999, затем Previous восстанавливает предыдущий logical history ID и выполняет новый native open. History остаётся Vec IDs с пределом256, не source authority. На коротких distinct FLAC проверены actual CommandCompleted/OccurrenceAdopted и Stop: из-за30ms audio deterministic Pause не заявляется.

Исходные D2 Previous controls (включая missing/bytes/inode/delete, Stop, R1/R2 rescan/root) проходят при default cap256. Полная комбинационная матрица Previous near head/middle/after remove/pending authorization/rescan/unavailable на100k **не выполнена**. Availability/fresh authorization сохраняет D2 semantics; cold Previous не получает новое право воспроизведения. Поэтому Q0_PREVIOUS_UNDO=DESIGN_DECISION_REQUIRED и confidence не HIGH.

## 16. Undo/PlaybackFence

Journal остаётся8 records/64KiB, строгий PlaybackFence и original occurrence/provenance/source class сохранены. Новый retained_source_bytes консервативно включает Arc payload/header/path, а не считает thin record единственным retained memory. Shared payload допускается учитывать повторно, бюджет не ослаблен.

100k cold Remove/Undo, PlayNext+Undo и exact warm restoration пройдены; отдельный retired-table Undo восстанавливает original frozen selection и проходит новую реальную authorization. Race C проверяет обе causal orderings: Undo before EOF→успех и1commit; EOF first→PlaybackChanged/Edit rejection, count99999 и0commit. Исходные tests подтверждают Pause/Resume versus EOF/Next/Seek fences и запрет history/current/pending edits в journal.

Решение для большого reorder inverse и возможного накопления restored warm pins требуется до migration. Обход journal/fence для PASS не использован.

## 17. Native Playback/EOF/Handoff

В каждом финальном scale case на последних двух occurrences actual AAC/MOV A→B: Play A, Pause, actual inspector/prepare Armed, Resume, native EOF/commit, terminal B; exactly1 prepared switch. Затем actual source selection в начале/середине/конце и Previous. LibraryReader, native decoder, PipeWire owner и grant checks остаются D22 byte-exact.

Отдельный live-edit run: A играет при100k, Reorder меняет очередь, старый grant revoked, B повторно Armed и commit один. Edit+reprepare335.95мс; observed max callback167956ns,300 accepted spans,0 rejected buffers,trace overflow=false. Это ограниченный actual concurrency probe, не realtime guarantee для любой scheduler/load. FLAC prepared certificate не включался; MP3 prepared scope не менялся.

## 18. Independent PCM Oracle

Неизменённый D21 save/reference path сравнивает фактически принятый native output с исходными независимыми f32le references. Все11финальных начальных handoffs и live-edit: 76800 actual/expected frames, different_frames=0, max_sample_error=0, prepared_switches=1, sample_exact=true. Без missing/extra/silence вставки в проверяемом boundary. Trace capture выполняется на настоящем control owner до последующих navigation probes; не создаёт PCM/events.

`oracle-hashes.json` проверяет8 original AAC manifest entries и127 codec manifest entries. `application_tests.rs` и `ae32_reference.rs` byte-exact с baseline. Полная исходная68-case PCM suite пройдена. Ordinary короткие distinct FLAC adoption probes не приравниваются к отдельной PCM сертификации этих100000 файлов. AAC PNS seek contract остаётся прежним CONTRACT_DECISION_REQUIRED; ожидаемые seek observations сохранены, bit-exact seek не объявлен.

## 19. Windowed Snapshots

Минимальный readonly `queue_window(start,limit,focus)` запрос идёт через existing bounded ingress к тому же ApplicationOwner. Ответ несёт revision,total,start,stable focus ID и rows с occurrence/global position/basename/current/next/selected/origin. Limit1..=256, тест запрашивает32 строки — это probe size, не утверждённый overscan. Start=usize::MAX якорится к focus/current.

Top/middle/bottom окна проверены на всех размерах; selection ID и PlayNext origin проверены после insertion. На100k mixed query0.58–0.71мс. Нет source IO в window path. Projection не меняет порядок/revision и не авторизует файлы.

Это owner-derived window API, **не завершённая Adapter projection и не Slint Queue Focus**. Полные legacy snapshots, resync и subscribers остаются O(N); fast scroll/keyboard/jump-to-current/viewport edits/recreation на100k не квалифицированы. Basename не заменяет полные artist/title/display metadata.

## 20. Adapter/Slint Feasibility

Adapter/UI source не изменён. Текущий Adapter всё ещё проходит полную order, создаёт все rows, держит source DTO pool; любое production переключение capacity без нового consumer path вернёт UI stall/retention риск. Окно даёт минимальную границу будущего consumer, не устраняет этот bottleneck автоматически.

4 actual Slint AAC desktop controls прошли с default-cap thin build: ui-auth-hide, ui-armed-release, ui-commit-release, ui-replan; backend winit/software X11, реально release/recreate. Они подтверждают прежнюю lifecycle семантику на256. **SLINT_100K_NOT_QUALIFIED**: actual100k view, focus scrolling и ScenarioD large-queue release/handoff/recreate не запускались. В Q1 нужны stable-ID selection и measured viewport size; универсальная reactive framework не нужна.

## 21. Generation Retention

Критический actual тест создаёт old table100000 records, вводит occurrence из него в ту же100k очередь, удаляет occurrence, оставляет один Undo record, retire/drop table owner. Weak old generation **истекает при живом Undo**; Undo затем играет original source через fresh LibraryReader authorization, не воскрешает старый table.

Phase evidence (`final-scale/q0-100000-generation/states.jsonl`): old owned rust_live104952298B / allocator_in_use66501392B; retired-with-Undo rust_live82262325B / allocator43809776B; journal depth1,charged2329B; after cold Undo/native playback rust_live77021887B / allocator38579792B. Это разные counters, не складываемые компоненты RSS. Raw smaps snapshots сохранены рядом.

Generation race дополнительно проверяет pending worker retention и replacement. Все selected runs завершают weak checks после drop caller vector. Slow subscriber full snapshots и caller DTO могут законно удерживать metadata; full slow-Adapter, repeated rescan/rebuild/remove1000/UI-release matrix на100k не завершена. Отдельный GC не внедрён; нет основания выдавать эти два probes за полный lifetime certificate.

## 22. Deterministic Race Traces

Каждый case использует actual100k admission и native LibraryReader gates, а не синтетическую перестановку событий.

| Spec | Case / linearization | Результат |
| --- | --- | --- |
| A | q0-race-reorder: hold before_publish B; owner accepts X-next reorder; EOF A; release B | stale B dropped,0stalecommit,actual X adopted; forced gap допустим в этом probe |
| B | q0-race-generation: G1 worker held; replace G2; retireG1; release | namespace mismatch rejected,old result dropped,G1 caller-only strong=1 then weak expired; new G2 commit1 |
| C1 | q0-race-undo-wins: Remove B; Undo accepted; prepare/resume/EOF | count100000,commit1 |
| C2 | q0-race-eof-wins: Remove B; resume/EOF; old Undo submitted | typed rejection,count99999,commit0 |
| D | actual100k UI release/handoff/recreate | NOT_RUN / NOT_QUALIFIED; only original256 desktop controls passed |
| E | q0-race-stop-hash: hold full-SHA read; Stop accepted; release | held worker FD explicit,stale result dropped,all mediaFD0 after release/shutdown |

Raw `races-qualified/*/{owner-events.jsonl,owner-events.authorization.tsv,native.txt,states.jsonl,process-samples.jsonl,race-result.json}` и held-gate/namespace artifacts дают causal ordering. События grant/commit/revoke сохраняют revision,epochs,IDs и source class; all_generation_weaks_released=true. Пять успешных cases не подменяют отсутствующий D; Q0_RACE_QUALIFICATION=PARTIAL.

## 23. FD/RSS/PSS/CPU/Latency

Native диагностические observations, не p99 (по одному selected run на distribution):

| Mixed count | Admission ms | Distant reorder ms | PlayNext +2Undo ms | 32-row query ms |
| --- | --- | --- | --- | --- |
| 256 | 1.76 | 1.87 | 7.42 | 0.53–0.54 |
| 257 | 2.13 | 2.04 | 7.52 | 0.55–0.56 |
| 1000 | 5.96 | 5.70 | 19.41 | 0.54–0.55 |
| 10000 | 55.41 | 34.60 | 143.27 | 0.54–0.56 |
| 100000 | 617.07 | 374.91 | 1605.74 | 0.58–0.71 |

Полный child process, KiB; CPU — sampled process user+system ticks, не только reducer. Отдельно sampled RSS и kernel VmHWM:

| Run | RSS sampled peak KiB | PSS sampled peak KiB | VmHWM observed KiB | MediaFD sampled peak | CPU s |
| --- | --- | --- | --- | --- | --- |
| d22-resource-baseline/cold-256 | 84532 | 64273 | 84532 | 4 | 1.04 |
| d22-resource-baseline/warm-256 | 84312 | 64185 | 84312 | 257 | 1.08 |
| q0-resource-control/cold-256 | 83808 | 63417 | 84152 | 4 | 0.96 |
| final-scale/q0-1000-mixed | 72512 | 52385 | 72512 | 4 | 0.99 |
| final-scale/q0-10000-mixed | 87840 | 67734 | 87888 | 4 | 1.45 |
| final-scale/q0-100000-distinct | 258308 | 238222 | 258308 | 4 | 18.22 |
| final-scale/q0-100000-equal | 209512 | 189495 | 209512 | 4 | 7.65 |
| final-scale/q0-100000-long | 209552 | 189415 | 209552 | 4 | 18.09 |
| final-scale/q0-100000-mixed | 209356 | 189370 | 209356 | 4 | 6.88 |
| final-scale/q0-100000-same | 209488 | 189390 | 209488 | 4 | 7.41 |
| final-scale/q0-100000-warm | 218828 | 198977 | 218828 | 4 | 8.76 |
| final-scale/q0-256-mixed | 71968 | 51698 | 71968 | 4 | 0.94 |
| final-scale/q0-257-mixed | 72720 | 52480 | 72916 | 4 | 0.92 |

D22 warm/cold256 и Q0 default thin cold256 используют один resource harness и Slint-enabled binaries. Warm phase snapshots mediaFD=256/257/257/258/256 (admit/play/pause/prepared/Stop), хотя sampling peak257 пропускает фазовый258. D22/Q0cold=0/2/2/4/0. Original-like warm baseline — D22 compatibility build, не выполненная production migration. Diag-only large binary отличается составом от Slint controls; разницу RSS нельзя целиком приписать queue.

Caller vector SessionSource=432B ×100000 =43.2 MB сохраняется до teardown. ColdSource=48B, QueueEntry=24B, SourceKey=16B; исходный QueueEntry=136B. Owner maps, payload, history/provenance/position cache, legacy snapshots, SQLite, FFmpeg/PipeWire и диагностический PCM/span trace (до24MB capture storage) находятся в измеряемом RSS. Они не вычтены ради красивого числа. Нет отдельного сопоставимого zero-queue GUI baseline, нельзя получить «чистую queue RAM» вычитанием различных binaries или сложением D0/D12 RSS deltas.

Release micro, actual reducer/synthetic metadata/counting allocator,101 observations per group. Append/insert используют ReplaceQueue, Undo — existing restore_waiting_occurrence, не весь ApplicationOwner/journal. Значения p50/p95/p99/worst в ms; allocations/bytes — median; peak growth — max instrumented Rust allocation growth bytes:

| 100k op | Variant | p50 | p95 | p99 | Worst | Alloc calls | Allocated B | Peak growth B |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| append | full | 32.46 | 38.45 | 60.26 | 64.07 | 316151 | 80272605 | 66672741 |
| append | thin | 15.75 | 20.84 | 32.10 | 35.96 | 16154 | 21849952 | 16173096 |
| insert-head | full | 33.41 | 37.52 | 38.70 | 40.07 | 316152 | 80272701 | 66672837 |
| insert-head | thin | 15.81 | 16.25 | 17.01 | 17.27 | 16155 | 21850048 | 16173192 |
| insert-middle | full | 32.88 | 36.27 | 38.49 | 40.88 | 316151 | 80272605 | 66672741 |
| insert-middle | thin | 15.78 | 16.88 | 17.48 | 17.96 | 16154 | 21849952 | 16173096 |
| remove-head | full | 2.98 | 3.87 | 4.29 | 8.46 | 100001 | 15500000 | 15500000 |
| remove-head | thin | 2.86 | 2.96 | 3.06 | 3.12 | 3 | 5676880 | 5676880 |
| remove-middle | full | 2.91 | 3.54 | 3.81 | 3.94 | 100001 | 15500000 | 15500000 |
| remove-middle | thin | 2.86 | 2.93 | 2.96 | 3.09 | 3 | 5676880 | 5676880 |
| remove-end | full | 2.87 | 3.55 | 3.76 | 3.95 | 100001 | 15500000 | 15500000 |
| remove-end | thin | 2.87 | 2.98 | 3.01 | 3.07 | 3 | 5676880 | 5676880 |
| reorder-block | full | 16.21 | 21.60 | 23.81 | 24.18 | 200019 | 57927856 | 40102608 |
| reorder-block | thin | 10.84 | 12.45 | 13.47 | 13.95 | 21 | 16845056 | 10422544 |
| reorder-distant | full | 15.58 | 18.58 | 19.91 | 19.98 | 200019 | 57927856 | 40102608 |
| reorder-distant | thin | 11.06 | 14.36 | 14.61 | 15.29 | 21 | 16845056 | 10422544 |
| traversal | full | 0.17 | 0.20 | 0.36 | 0.38 | 0 | 0 | 0 |
| traversal | thin | 0.03 | 0.04 | 0.05 | 0.05 | 0 | 0 | 0 |
| snapshot | full | 0.15 | 0.15 | 0.17 | 0.18 | 1 | 1600000 | 1600000 |
| snapshot | thin | 0.05 | 0.06 | 0.07 | 0.10 | 1 | 1600000 | 1600000 |
| undo | full | 9.01 | 10.57 | 11.00 | 11.76 | 100001 | 42699573 | 29099709 |
| undo | thin | 4.66 | 9.29 | 11.98 | 12.44 | 4 | 10476808 | 8076832 |

Полные88groups (256/1k/10k/100k ×2variants ×11operations) в `measurements.json/micro`, raw101samples в `micro-qualified/*.jsonl`. Counting allocator overhead присутствует. Undo thin p99=11.98мс против full11.00мс: **не универсальное ускорение**. Snapshot всё ещё allocates1.6MB IDs. Exact copy/move bytes, per-op CPU и native mutation allocation counts **NOT_MEASURED**; element sizes/O(N) не выдаются за аппаратные counters.

Frozen до финальной оптимизации `performance-budgets.json`: admission10s PASS; large reorder1s PASS; arbitrary single edit100ms **MISS** на100k reorder (также большой reorder имеет отдельный relaxed target); window50ms PASS; UI100ms NOT_MEASURED; peak512MiB observed PASS, steady256MiB candidate-compatible, но полноценный idle/steady certification отсутствует; cold admitFD0 PASS; idleCPU5% NOT_MEASURED. 10ms sampling может пропустить spikes; VmHWM публикуется отдельно, isolatedprepare/cancel latency, filled32×100k ingress pressure и hardware/idle CPU не сертифицированы.

## 24. Long-Run Lifecycle

`final-scale/q0-100000-long`: исходный handoff +5 дополнительных actual cycles =6prepared commits;10 дополнительных logical exits. Каждый цикл делает actual playback/EOF,Stop,distant reorder+return,Remove unplayed occurrence,exact Undo; count/order100000 и mediaFD0 между циклами проверяются. Всего около27 секунд, sampled peak RSS209552KiB/PSS189415KiB,CPU18.09s.

Raw process timeline и phase snapshots сохраняют FD/RSS/allocator/workers. Shutdown checks native owners=[0;7],localIOworkers=0,mediaFD0,initial/final FD count равны,SourceTable weak expires. Длительная монотонная RSS/FD slope, полная PlayNext/Previous/UI-release sequence в каждом цикле и repeated100k generations не квалифицированы. Это bounded lifecycle series, не multi-hour soak; этих данных недостаточно для долгосрочной leak certificate.

## 25. Security Regressions

12 prepared/security negatives, D2 typed namespace/root/bytes/inode/delete/downgrade/R2 checks и original library tests прошли. В large runs отдельно duplicate occurrence, forged canonical, stale revision, overcapacity, equal-byte distinct identity и G1/G2 alias rejection. 17 large owner traces не содержат LegacyLocal fallback. Hold fullSHA+Stop проходит с cancellation и освобождением stale worker.

Сопоставление с D22 подтверждает byte-exact LibraryReader, scanner/store/authorization, FFmpeg, audio/PipeWire, CRE и native control/media contracts. Q0 не вводит metadata-only authorization, не пропускает SHA/root validation и не включает FLAC production admission. Отдельная standalone AAC executable/library/allocator profile binding перед prepared production остаётся техническим требованием прежнего исследования.

## 26. Baseline Regressions

Behavioral results:

| Suite | Результат |
| --- | --- |
| Original PCM | 68/68 PASS |
| Selected D2 native | 43/43 PASS |
| Remote | 8/8 PASS |
| Runtime unit | 102 PASS, все86 исходных test identities присутствуют и проходят |
| Library | 24/24 PASS |
| App | 28/28 PASS |
| Queue | 22unit +2 исходных differential PASS |
| D21 AAC seek controls | 18/18 expected controls PASS, PNS limitation сохранено |
| D22/D21 codec compatibility | 8/8 expected outcomes PASS |
| Actual Slint lifecycle | 4/4 PASS при default cap256 |
| Security negatives | 12/12 PASS |

`regression-commands.json`, suite logs, per-case execution and raw results воспроизводят scope. Compile-only не засчитывался. Default runtime tests собраны с thin-order/slint-qualification без large-queue, чтобы не изменить исходные capacity expectations. 17large behavioral runs квалифицируют отдельный large feature path. Старые failed experiments сохранены, не заменены финальными PASS.

## 27. Performance Bottlenecks

Order: transactional clone/reindex остаётсяO(N); source payload Arc снижает allocations, не меняя authority. Native owner mutation включает map/provenance/waiting/full-publication work, поэтому release reducer10–16мс не означает native375мс исчезли. Ingress32slots ×100k large DTO envelopes — ещё не measured byte-pressure bound.

Sources: AoS table compact, но ColdSource reconstruction и compatibility SessionSource materialization всё ещё создают payload/path data; caller DTO43.2MB отдельно удерживается. Distinct SQL selection/library registration не входит в source-build timer, но входит в process measurements. Authorization делает fullSHA по selected source;100k admission не запускает100k authorizations.

Projection: Window query fast, но legacy full snapshot и Adapter all-row rebuild остаютсяO(N). UI latency/scroll/focus не измерены на100k. Retained snapshots, diagnostics/PCM capture и hidden source DTO pool мешают прямому сравнению с продуктовым RAM target. Эти blockers исправляются на существующих границах, новая структура порядка пока не обоснована.

## 28. Rejected Approaches

Не приняты: global MAX_QUEUE bump в production; shadow metadata queue; отдельный simplified reducer/history; SourceKey-as-permission; identity reuse; BoundLocal→LegacyLocal; skipSHA/root; automatic100k file opening; silent WarmUndo eviction; relaxed fences/epochs; unbounded journal; rope/B-tree/persistent tree/GC/framework/persistence; FLAC certificate enable ради Q0; MP3 prepared extension; oracle edits; p99 из единичного native run.

Сохранённые неудачи: первый257Undo выявил пропущенный capacity import в isolated reinsert; следующий FD assertion поймал открытый timingFile самого harness; differential Debug выявил новый derived cache в семантическом выводе; ранние long/warm сценарии пытались Undo history member и получили правильный NotUndoableEdit. Исправлены research capacity/harness/semantic cache output, исходные tests и history policy не ослаблялись. Evidence в initial capacity, queue-tests.log, native-distinct и scale-qualified остаётся на месте.

## 29. Product Decisions Still Required

До production integration отдельно утвердить:

1. Product capacity и byte budget admission/envelopes/retained snapshots, включая32-slot pressure; experimental100k не становится default автоматически.
2. Large reorder Undo: сохранить RetentionBudget либо отдельно спроектировать compact inverse/изменение budget с proof. History256, R1/R2 renewal и cold Previous availability требуют явного решения.
3. Restored exact WarmUndo права: предел/availability/retention policy. Сейчас они сохраняются; их вытеснение изменило бы контракт.
4. Queue Focus: stable selection/focus, full display metadata, measured viewport/overscan, scrolling/keyboard/jump and UI release semantics.
5. Product latency/RAM/CPU acceptance на целевом hardware. Exploratory100ms single-edit miss должен быть виден, не заменён новым порогом задним числом.

Перед Q1 также нужно согласовать актуальный baseline с записанным untracked drift, сохранив обе версии. Технические blockers отдельно: wire owner window into actual Adapter/Slint; удалить лишнее lifetime caller DTO из реального consumer без потери frozen selection; pressure/raceD/slow subscriber/rescan tests; prepared AAC standalone profile identity binding. Непройденный FLAC resource certificate и MP3 prepared не блокируют AAC queue integration и не должны расширяться в этой задаче.

## 30. Minimal Production Migration

**Предложение Q1, не выполненная migration и не запрос автоматического разрешения.**

| Component | Минимальное доказательство перед migration |
| --- | --- |
| QueueReducer | Explicit approved cap/byte policy; single authority and default compatibility |
| Thin order | Original differential semantics; target mutation profile incl. tail regression |
| SourceTable | Typed identities; repeated replacement/slow-owner lifetime bounds |
| ApplicationOwner | Cold lifecycle under filled ingress and cancellation; no unwanted full rebuild |
| Adapter | Consume owner window; release unnecessary DTO/pins; stable occurrence selection |
| Undo | Approved large inverse and restored warm accounting; unchanged strict fence |
| Previous | Approved R1/R2/unavailable behavior on100k and retained history256 |
| Native audio | Existing AAC path with release/recreate ScenarioD, stale guards and independentPCM |
| Snapshots | Window/resync bounded payload; slow subscriber/focus/revision behavior |
| Slint | Actual responsive100k viewport/keyboard/scroll/metadata |
| LibraryReader | Existing hardened authority and negative regression unchanged |
| Resources | Comparable fullGUI RSS/PSS/FD/CPU, bytepressure, idle/soak on target hardware |

Q1 переносит только проверенные queue representation/source-owner boundaries и минимальный window consumer после решений. Q2 закрывает оставшуюся actualUI/lifecycle/resource matrix и acceptance на целевой системе, затем отдельное решение о production rollout. Новый engine/queue/GC не нужен. Optional micro optimizations следуют лишь из measured bottleneck; уменьшение LOC не является критерием приёмки.

## 31. Reproduction Commands

Все команды из корня репозитория; новый output path обязателен, старые evidence не перезаписывать. Native dependencies/cargo cache, PipeWire, Python и existing fixtures нужны как в предыдущих этапах.

```bash
Q0_EVIDENCE="$PWD/reports/rust_core/nui02d3q0"
python3 tests/qualification/large_queue/prepare.py --evidence "$Q0_EVIDENCE" --source "$Q0_EVIDENCE/reproduced"
python3 tests/qualification/large_queue/reproduce.py --source "$Q0_EVIDENCE/reproduced" --out "$Q0_EVIDENCE/replay-scale" --suite scale
python3 tests/qualification/large_queue/reproduce.py --source "$Q0_EVIDENCE/reproduced" --out "$Q0_EVIDENCE/replay-races" --suite races
python3 tests/qualification/large_queue/reproduce.py --source "$Q0_EVIDENCE/reproduced" --out "$Q0_EVIDENCE/replay-live" --suite live
DISPLAY=:0 python3 tests/qualification/large_queue/reproduce.py --source "$Q0_EVIDENCE/reproduced" --out "$Q0_EVIDENCE/replay-desktop" --suite desktop
python3 tests/qualification/large_queue/reproduce.py --source "$Q0_EVIDENCE/reproduced" --out "$Q0_EVIDENCE/replay-regressions" --suite regressions
```

Reproduce driver builds with offline cargo,-j1,debug=0,copies executable before running; large features=diagnostics,large-queue,thin-order; default/desktop=slint-qualification,thin-order. Runner создаёт owned daemon/PID-cookie manifests, не подключается к чужому audio server. Raw exact argv/env/binary SHA в каждом execution.json, build JSONL/stderr сохранены. Доступный X11 обязателен для desktop; ошибка не превращается в PASS. Release micro воспроизводится `cargo run --release --offline -j1 --manifest-path "$Q0_EVIDENCE/reproduced/native/Cargo.toml" -p liteplayer-queue --example q0_bench --features large-queue,thin-order -- 100000 101`; без thin-order — full variant; размеры256/1000/10000/100000. Это synthetic source metadata, а не source authorization run.

Если filesystem mount/device изменился, frozen catalog нельзя продлевать правкой stamps. `catalog.py --out "$Q0_EVIDENCE/catalog-replay"` создаёт новую trusted registration/actual scan; нужно явно выбрать этот новый catalog для sibling `corpus/library.db` в replay copy, сохранив текущую evidence alias. Поэтому native distinct rerun после переноса не обязан пройти со старым frozen catalog. Prepare проверяет exact source и создаёт ссылки на existing fixtures/catalog; не выдаёт rebuild бинарника за bit-identical original binary.

`summarize.py` проверяет выбранный исторический пакет, `report.py` строит документ; `preserve.py --evidence ...` проверяет исходную копию и patches. `seal.py --verify` сверяет финальный manifest. Новые replay outputs требуют отдельного manifest, не подмены исходных результатов. В рамках Q0 этот путь действительно повторён: `reproduction/isolated` восстановлен побайтово (341 native file), заново собран, `reproduction/live` выполнил actual100k playing reorder/reprepare с exactPCM/1commit и mediaFD0 после shutdown. `reproduction-verification.json` фиксирует этот дополнительный behavioral PASS отдельно от выбранных17 large runs.

## 32. Source/Binary/Oracle Hashes

`source-binary-hashes.json`: все final isolated native files, selected/preserved executables, baseline archive, layered/full patches и новые drivers/report. `oracle-hashes.json`:8AAC+127codec file digests и manifests. `evidence-integrity.json`: SHA-256/bytes каждого regular evidence file вне isolated/__pycache__, symlinks записаны без traversal, manifest self-excluded.

В selected final-scale используется immutable q0-packaged-scale-tests, races-qualified — q0-delivery-scale-tests, live-edit — q0-live-tests, default regressions — q0-regression-tests. Exact binary SHA находится в execution.json каждого run; не приписывается всем одна последняя сборка. Между этими versions уточнялись q0-only harness/observer snapshots/warm/FD diagnostics; final native core совпадает. Последний q0-live-tests собран с final harness, реконструируемый final source содержит этот вариант. Reproduction означает byte-exact source и повтор поведения, не детерминированный machine-code hash Rust/linker across hosts.

`d22-evidence-verification.json` дополнительно проверяет весь исходный D22 sealed regular evidence; failed evidence сохранён. `environment.json` хранит actual platform/rustc/FFmpeg; source manifests не заменяются одним hash отчёта.

## 33. Git Preservation

Финальный `preservation.json`:1005/1006 initial file SHA совпадают; один untracked test drift записан в `baseline-drift.json`. HEAD/branch/index/staged/unstaged diff byte-exact. Все1006 оригинальных файлов сохранены в baseline archive и воспроизводимы; полное равенство текущей root копии исходной не заявляется. Новыми nonignored файлами являются только этот report и `tests/qualification/large_queue/*`; evidence/isolated/binaries находятся отдельно в ignored research reports. `final-status.txt` сохраняет итоговый список; исходный dirty state не очищен.

`q0-only.patch` применяется поверх verified D22 base; `isolated-research.patch` — полный candidate diff от актуального dirty baseline; `nui02d3q0-only.patch` — только новые Q0 drivers/report. Каждый patch реально проверен --check и применён в fresh внеGit extraction; source bytes сравнены. Затем отдельно выполнен prepare.py в ещё одной fresh copy. LibraryReader/CRE/native control/media/audio/FFmpeg/PipeWire/Adapter/UI guards byte-exact с D22; PCM oracle byte-exact с исходным baseline.

Никаких staging/commit/reset/clean/rebase/merge/push. Историческая ветка сохранена; наблюдаемый untracked drift не откатывался ради PASS. Точный момент/автор изменения не доказан. Оно касается неиспользуемого в --lib qualification probe path и не импортировано в isolated research source; native evidence получено на сохранённой базе. Feature flags не включены в root production build.

## 34. Final Status

```text
Q0_BASELINE_PRESERVATION: PARTIAL
Q0_REDUCER_SCALING_AUDIT: PASS
Q0_SINGLE_ORDER_AUTHORITY: PASS
Q0_EXPERIMENTAL_CAPACITY: PASS
Q0_THIN_ORDER_INTEGRATION: PASS
Q0_SOURCE_TABLE_INTEGRATION: PASS
Q0_SOURCE_AUTHORITY: PASS
Q0_BOUNDED_LEASES: PASS
Q0_NATIVE_1K: PASS
Q0_NATIVE_10K: PASS
Q0_NATIVE_100K: PASS
Q0_QUEUE_MUTATIONS: PASS
Q0_PREVIOUS_UNDO: DESIGN_DECISION_REQUIRED
Q0_WINDOWED_SNAPSHOTS: PARTIAL
Q0_SLINT_100K: NOT_QUALIFIED
Q0_RACE_QUALIFICATION: PARTIAL
Q0_RESOURCE_QUALIFICATION: PARTIAL
Q0_REGRESSION: PASS
Q0_OVERALL: PARTIAL
PRODUCTION_MAX_QUEUE: 256_UNCHANGED
PRODUCTION_MIGRATION: NOT_AUTHORIZED
NATIVE_100K: QUALIFIED
D3_Q1_READINESS: READY_WITH_DECISIONS
CONFIDENCE: MEDIUM
```

PASS у NATIVE_100K относится к actual isolated QueueReducer+cold BoundLocal+native AAC proof и указанным operations. Он не распространяется на production, Slint100k, произвольный WarmUndo lifetime или весь spec resource/race matrix. Общий PARTIAL отражает эти реальные пробелы.

**Ответы на финальные вопросы:**

1. **Да, в проверенном scope.** Один actual reducer содержит100000entries, completed mutations/selection/native playback и исходные guards сохранены; это не отдельный Vec benchmark.
2. **Да.** Real distinct table100000records, admitted mediaFD0, paused2/prepared4,shutdown0. Warm exception учтён отдельно.
3. **Да.** Actual source authorization/adoption для0/50000/99999, AAC pair у конца и точныйPCM boundary. Ordinary distinct FLAC selections не означают prepared FLAC certification.
4. **Correctness проходит; latency имеет пределы.** Reorder375–388мс, compound PlayNext+2Undo1.61–1.72с. Allocations измерены в отдельном release reducer micro; native per-op counts не заявлены. Большая permutation не помещается в существующий Undo budget.
5. **В проверенном cold случае — нет.** Weak100kold table истёк при Undo depth1/charged2329B; process/allocator snapshots сохранены. Pending worker явно удерживает свою generation только до завершения.
6. **Главные расходы:** O(N) transactional order/maps/full snapshot, materialization/caller DTO, SHA selected source, legacy Adapter/fullUI projection. Window query уже дешёвый, realUI пока не измерен.
7. **Full native peak:** mixed204.45MiB, distinct252.25MiB;256Slint cold control81.84MiB. Состав binaries различается; нет достоверного «100kGUI total» или queue-only RSS вычитанием. Storage24B/entry и18.4MB source rows — отдельные величины.
8. **Owner window пригоден как основание; Slint readiness не доказана.** StableID/revision/query проверены, scrolling/keyboard/focus/recreate100k остаются NOT_QUALIFIED.
9. **Blockers:** actual window consumer/UI, bytepressure/cancel/slow-owner/raceD qualification, standalone preparedAAC profile binding. **Decisions:** cap/budgets, large reorderUndo, warm retention, Previous/availability. **Optional:** более сложный order/GC — сейчас не требуется.
10. **Минимальный путь:** Q1 — approved policies и перенос существующих tested boundaries/window consumer; Q2 — закончить actualUI/resource/lifetime matrix, целевые acceptance tests, затем отдельное разрешение production rollout. FLAC/MP3 prepared и новый engine в этот путь не входят.
