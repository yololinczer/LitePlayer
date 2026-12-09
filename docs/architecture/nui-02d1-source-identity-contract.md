# LitePlayer — NUI-02D1: Source Identity, Authorization & Cold Reference Contract

Research + isolated proof of concept. Evidence: [`reports/rust_core/nui02d1/`](../../reports/rust_core/nui02d1/). Generated from checked samples on 2026-11-05T16:44:32.895277+00:00 (UTC).

## 1. Executive Summary

**NUI-02D1 завершён как исследование с отрицательными и ограниченными результатами. D1_OVERALL: PARTIAL; NUI-02D2: NOT_READY для заявленного совместимого cold/native pipeline.** Production не изменён, MAX_QUEUE=256 сохранён.

Cold BoundLocal может хранить выбранную immutable candidate identity без media FD. Вариант C при bind вызывает настоящий `LibraryReader::authorize`, выполняет полный SHA-256 и дополнительно сверяет исходную candidate identity. Это демонстрирует безопасный отказ при изменении identity в проверенных сценариях, но не полную эквивалентность старому pin: root symlink и library revision меняют доступность. Отсутствие lease не должно менять access class.

Реально проверены 100 000 разных файлов и logical occurrences: C удерживает 0 дополнительных media FD; D удерживает один root FD для одного root и отдельных, ранее авторизованных candidate proofs. D меняет lifetime authority и не является заменой fresh authorization. Отдельно исполнены неизменённый baseline с 68 независимыми PCM cases, 8 remote cases, 72 обычных experimental native starts и 5 Previous/Undo probes.

Обнаружен существующий разрыв между проверкой root anchor по пути и открытием root FD. Детерминированная смена root на другой каталог с hardlink к **тому же** разрешённому файлу проходит существующий authorize. Подмена произвольного media object этим тестом не доказана. До строгой квалификации нового cold contract необходимо связать проверку root anchor с открытым root descriptor и проверить гонки. Existing BoundLocal prepared successor probe также отсутствует: текущий probe отвергает такой target. Эти границы нельзя закрыть результатами старых 68 PCM cases.

## 2. Repository Baseline

HEAD: `f7485adf555afee10539ead88284c1425353504c`. Исследуется фактическое dirty tree, включая существующие NUI-02B1/02C/02D0 изменения. Начальные hashes охватывают 907 tracked/untracked nonignored файлов; их неизменность проверяется в `preservation.json`. Это не чистый checkout HEAD.

`initial-{head,status,index,diff,staged}.txt`, `initial-hashes.json`, `baseline.tar.gz` фиксируют исходное состояние до PoC. Нативный baseline test binary собран **до** любых research hooks. Все изменения library/FFmpeg/runtime, hooks и examples существуют только в `reports/rust_core/nui02d1/isolated/`; в основном дереве добавлены исследовательские scripts и этот документ.

Среда: Linux/Fedora, Ryzen 5 5600X, rustc 1.99.1; btrfs для repo/fixtures, tmpfs для дополнительных truth cases и первоначальной сборки большого SQLite corpus. `environment.json` содержит точные версии и load. После настоящего scan DB перенесена SQLite backup на btrfs для измерения references. Это не benchmark долговечности SQLite на диске.

Graphify `list_workspaces` вернул пустой список: `graphify-attempt.json`. Граф не получен; dependency/impact audit выполнен по текущим определениям и call sites, без выдуманных graph edges. Ponytail ограничен правилами пользователя: архитектурных сокращений и production simplification не выполнялось.

## 3. Existing Source Classes

| Сущность | Что означает | Что не доказывает |
| --- | --- | --- |
| QueueEntryId (128 bit) | Отдельная logical occurrence; duplicates получают разные ID | Авторизацию media или native acceptance |
| canonical + selected + representation | Library item/representation identity; encoded digest | Живую authority или неизменность file object |
| ResolvedPlayableCandidate | Выбор item/rep/revision/path/stamp/digest/IDs | Право открывать путь |
| AuthorizedLibrarySource | Результат полного действующего authorize с pin | Вечное разрешение на новый объект по тому же пути |
| SessionSource::BoundLocal | Entry + проверенный PinnedLocalFile | Legacy path permission |
| SessionSource::Local | Явный legacy local path policy | Library root authorization |
| SessionSource::Remote | Entry с revision + AuthorizedRemoteRequest | Достаточность URL без request authority |
| AcceptedOccurrence / native generation, epoch | Принятый playback instance | Тождество с queue revision или library revision |

Library revision, queue revision и native source revision — разные guards. Canonical ID строится с UUID библиотеки и item ID, selected — с representation ID; encoded SHA одинакового содержимого сам по себе не объединяет разные canonical/selected identities. Два реально просканированных файла с одинаковыми байтами имеют разные canonical и selected IDs (`extras.jsonl`).

## 4. LibraryReader Authorization Contract

Фактический код: `native/liteplayer-library/src/authorization.rs`, `store.rs::resolve`, `scanner.rs::open_beneath`. Inventory с исходными строками: `call-sites.json`.

1. Cancellation до resolve; resolve требует expected library revision, eligible/current location и доступный root.
2. Resolve сверяет path stamp, получает frozen candidate и IDs; FD и полного SHA ещё нет.
3. Authorization читает root/relative/anchor/location stamp, проверяет join и anchor через `symlink_metadata(root)`.
4. `open_beneath` открывает root и компоненты без следования symlink. Stamp **открытого media FD** должен совпасть с библиотекой.
5. `PinnedLocalFile::verify` читает весь encoded file, сверяет SHA-256, проверяет FD/path identity. Cancellation проверяется в цикле и после verifier.
6. Финальная проверка library revision предшествует публикации `AuthorizedLibrarySource`.

Внешний bind не должен считать `resolve` authorization. UUID и canonical path DB в PoC — scope доверенного LibraryReader factory; путь DB сам по себе не создаёт authority. Cold constructor закрывает поля от произвольного consumer. Перенос этой структуры через сериализацию/перезапуск не квалифицирован.

Последняя cancellation check в Reader предшествует финальному revision query. Hook `before_publish` подтверждает: поздняя отмена может дать `Ok` из Reader; consumer обязан повторно проверить cancellation/epoch перед admission. Это наблюдаемый текущий contract, а не новый гарантирующий scheduler.

## 5. PinnedLocalFile Identity Contract

Фактический `native/liteplayer-ffmpeg/src/library.rs`: `Arc<File>`, исходный path, полный encoded digest и signature `[dev, ino, len, mtime, mtime_nsec, ctime, ctime_nsec]`. Library Stamp дополнительно хранит optional birth time; pin signature birth time не включает.

`verify` использует positioned reads по 64 KiB, cancellation между chunks, полный SHA-256 и завершающий `check`. `check` сравнивает текущие metadata FD и `symlink_metadata` последнего path-компонента с frozen signature; path должен быть regular file. Parent symlinks этим check не отвергаются. `descriptor()` сначала вызывает check, затем клонирует FD. `equivalent` сравнивает path/digest/signature, не адрес Arc.

Pin удерживает первоначальный kernel object, но это **не immutable snapshot содержимого**. Unlink/replacement ломает следующий pin check, хотя уже выданный descriptor может читать прежний объект: реальный `delete_after_descriptor` читает после unlink, а новый bind отвергается. Cold reopen не восстанавливает старое open file description. После освобождения последнего media FD metadata/digest не являются вечным filesystem object handle; inode reuse, отсутствие birth time и hostile FS не квалифицированы. Полный digest подтверждает прочитанные encoded bytes, не запрещает последующую запись в файл.

## 6. Root Authority & Path Security

Root регистрируется доверенным `Library::add_root`, путь canonicalize-ится; anchor включает dev/inode/optional birth time, не directory mtime/ctime. `open_beneath` требует normal relative components, максимум 64, открывает root/intermediate directories с O_DIRECTORY|O_NOFOLLOW и final regular file с O_NOFOLLOW; /proc/self/fd traversal удерживает открытые компоненты. Абсолютные пути и `..` отвергнуты реальными negative tests.

**Существующий root-anchor TOCTOU подтверждён на btrfs и tmpfs.** Перед scan создан второй root с hardlink к исходному media (чтобы ctime уже вошёл в stored stamp). После `symlink_metadata(original_root)` hook переставляет каталоги. Root FD затем открывается из другого root; media dev/inode/stamp/digest остаются исходными; Reader возвращает Ok. `root-race-facts.json` фиксирует разные root inode и один media inode. Проверка при scan уже сверяет anchor открытого root FD; authorize такой проверки не имеет.

Минимальное усиление для следующего этапа: сверять stored anchor с metadata открытого root FD до traversal, используя один и тот же FD. Оно не меняет frozen media identity и не должно подменяться повторным stat pathname. Production в D1 не исправлялся. Это также не доказательство непрерывной ancestry при concurrent directory rename: компонентный FD traversal не равен атомарному openat2 proof и не даёт snapshot всего filesystem.

D удерживает проверенный root FD, но mint требует успешной реальной per-candidate authorization и дополнительного root-FD anchor check. Directory FD не даёт права авторизовать любую sibling candidate; cross-candidate grant отвергнут даже для равных encoded bytes.

## 7. BoundLocal / LegacyLocal / Remote Comparison

| Class | Authority до open | При отсутствии live lease/request | Cold policy |
| --- | --- | --- | --- |
| BoundLocal | Library authorize + exact pin | Сейчас опасный legacy fallback в local branch | Только NeedsAuthorization / typed rejection; class сохраняется |
| LegacyLocal | Явное legacy path admission | AutomaticLocal по собственной policy | Не притворяться библиотечным источником |
| Remote | Полный AuthorizedRemoteRequest + entity/refresh policy | Сейчас typed InvalidSource, без local fallback | Сохранить request authority отдельно от logical QueueEntry; URL недостаточен |

Текущий QueueEntry отличает remote от local (`remote_revision`/local path), но BoundLocal и LegacyLocal различаются по SessionSource и наличию записи в bound_local. Поэтому удаление только FD-map может удалить security provenance.

## 8. Current Owner Fallback Analysis

`ApplicationOwner::open` (исходная строка 211): remote branch требует matching remote request; local branch использует `bound_local`, если он есть, иначе `SourceSpec::AutomaticLocal(path)`. `source_for` (496) аналогично возвращает `SessionSource::Local`, когда binding отсутствует. Последнее влияет и на source-restoring Undo.

Изолированный тест вызывает настоящий `source_for`: до удаления — BoundLocal, после — Local, после восстановления — BoundLocal. Он **не запускает** этот небезопасный fallback в native. PoC dispatch при том же классе и отсутствии lease возвращает NeedsAuthorization; remote missing request — MissingRemoteRequest. Это тест модели dispatch и текущего hazard, а не исправленный production owner.

Минимальный impact: immutable class/source record на весь lifetime occurrence (включая SavedOccurrence), optional lease отдельно; `open` и `source_for` должны различать missing binding и явный LegacyLocal. Existing ReplaceSources уже проверяет entry equality и pin.equivalent, запрещает понижение BoundLocal в Local для того же известного ID. Эти admission/provenance guards необходимо сохранить. Одного LRU, который удаляет bound_local entries, недостаточно.

## 9. Cold Reference Candidates

| Variant | Реализация / proof | FD | Совместимость |
| --- | --- | --- | --- |
| A Existing pinned | Реальный authorize на каждый источник; pin в SessionSource | O(независимых authorizations) | Исходный contract |
| B Shared equivalent pinned | Настоящие clones одного AuthorizedLibrarySource; предлагаемое interning только после fresh admission + equivalent | O(unique authorized objects) | Не решает 100k разных файлов; новые user operations не освобождены от guards |
| C Frozen candidate + play-time LibraryReader | Private immutable candidate, BoundLocal class, shared Authority; actual authorize + field equality | 0 media FD в cold records; 1 в активном lease | R1/R2 проверены; availability отличается от A |
| D Retained root capability + per-candidate proof | Actual authorize при mint; root FD anchor; original candidate; original traversal + full digest при bind | 1 root FD на authority/root в этом PoC; active media отдельно | R3; lifetime authority отличается от fresh auth, не универсальная замена A/C |

C проверяет item, rep, path, full Stamp, digest, canonical, selected и root context. Revision исключается из equality только при явно выбранном R2. D сохраняет исходную candidate внутри grant, проверяет Arc authority, original candidate и revocation flag. Один per-root grant из файла A не используется для произвольного B. Pool хранит Weak<File>; сами cold C records не удерживают root FD.

Сравнение B на 100k duplicates — resource observation существующего sharing, не доказательство автоматической дедупликации независимых admissions. Повторные независимые авторизации сейчас действительно создают разные FD.

## 10. Identity Truth Table

44 differential cases (22 × btrfs/tmpfs), 8 deterministic fault cases, дополнительные negative tests. Полные candidate identities, реальные error types, class, revision, FD snapshots и scope classifications: `identity-truth-table.json`, raw `truth-*.jsonl`, `faults-*.jsonl`, `extras.jsonl`. A/B проверяются на одной последовательности мутаций. Таблица ниже — btrfs; tmpfs проверен отдельно.

| Mutation | A pin / B shared | C R1 | C R2 | D R3 |
| --- | --- | --- | --- | --- |
| unchanged | ALLOW | ALLOW | ALLOW | ALLOW |
| size | REJECT | REJECT | REJECT | REJECT |
| bytes_same_size | REJECT | REJECT | REJECT | REJECT |
| same_bytes_write | REJECT | REJECT | REJECT | REJECT |
| new_inode_same_bytes | REJECT | REJECT | REJECT | REJECT |
| atomic_different | REJECT | REJECT | REJECT | REJECT |
| mtime | REJECT | REJECT | REJECT | REJECT |
| deleted | REJECT | REJECT | REJECT | REJECT |
| delete_after_descriptor | REJECT | REJECT | REJECT | REJECT |
| final_symlink | REJECT | REJECT | REJECT | REJECT |
| intermediate_symlink | ALLOW | REJECT | REJECT | REJECT |
| root_renamed | REJECT | REJECT | REJECT | REJECT |
| root_symlink | ALLOW | REJECT | REJECT | ALLOW |
| root_replaced | REJECT | REJECT | REJECT | REJECT |
| revision_metadata | ALLOW | REJECT | ALLOW | ALLOW |
| rescan_unchanged | ALLOW | REJECT | ALLOW | ALLOW |
| rescan_new_rep | REJECT | REJECT | REJECT | REJECT |
| revoked_root | ALLOW | REJECT | REJECT | ALLOW |
| revoked_cap | ALLOW | REJECT | REJECT | REJECT |
| wrong_database | ALLOW | REJECT | REJECT | ALLOW |
| duplicate_occurrences | ALLOW | ALLOW | ALLOW | ALLOW |
| drop_all_media_fds | ALLOW | ALLOW | ALLOW | ALLOW |

EQUIVALENT в machine table ограничен указанным checkpoint: acceptance/rejection исходной identity и authority. Raw `InvalidMetadata`, `Library(SourceChanged)`, `IdentityChanged`, `StaleRevision`, `Unavailable`, `Io` не скрыты и не объявлены одним public error type. Public cold-native error mapping ещё UNPROVEN. STRICTER_REJECTION отдельно обозначает потерю доступности; extra acceptance относительно pin было бы WEAKER_SECURITY. Research-only revoke/factory boundary отмечены DIFFERENT_SEMANTICS.

D при root symlink/unavailable root принимает то, что fresh Library authorize отвергает: относительно **fresh-authority policy** это WEAKER_SECURITY; относительно явного lifetime уже выданного retained grant — отдельный продуктовый contract. Эти основания не объединены в PASS. Rescan новой representation позволяет fresh current authorize, но C/D сохраняют исходную identity и отвергают подмену. Дополнительный тест сначала закрывает **все media FD**, затем заменяет файл byte-identical новым inode: C отвергает, FD не утекли. Retained root FD при этом не является media FD.

## 11. Revision & Renewal Compatibility

**R1 Strict frozen revision:** любая library revision change требует отказа. Проверено metadata override и unchanged rescan: A pin остаётся пригодным, C R1 выдаёт Library(StaleRevision). Это STRICTER_REJECTION, не прозрачная оптимизация.

**R2 Same identity at current revision:** реальный authorize на текущей revision, затем equality всех frozen identity/root fields, final cancellation/revision checks. Metadata-only revision и unchanged rescan принимаются; другой representation/stamp/selected/root context отвергается. Это не выбор «новой текущей записи по тому же item ID».

**R3 Retained capability:** право получено раньше и хранится как authority + root FD + original candidate proof; последующая library revision сама по себе его не отзывает. DB root status не проверяется при bind; отдельный explicit research revoke проверяется и запрещает re-mint. Это не реализация отсутствующего production revocation service. Требуется Decision C.

Library source revision не следует подменять queue revision или native source_revision. Native admission должен по-прежнему сверять собственные tokens после получения нового lease.

## 12. Previous Compatibility

History принадлежит QueueReducer: IDs ранее принятых live occurrences, bounded MAX_QUEUE; удалённые из live queue targets пропускаются. History IDs сами не являются дополнительными pinned-source roots: сейчас файлы удерживаются source maps живой очереди.

Пять **повторно собранных** experimental native probes используют настоящие три library sources A/B/C, играют A→B, удаляют waiting C (Undo удерживает его pin), мутируют A, вызывают Previous. Unchanged и root→symlink(original) играют; deleted, different replacement и identical-bytes-new-inode отвергаются. Fresh Library authorization принимает только unchanged. Реальные snapshots и command outcomes: `native-previous-undo/`.

Cold Previous с fresh authorize потеряет успешный root-symlink случай и получит новую latency/failure point. Exact warm behavior сохраняется только при сохранении исходного lease; bounded hot history ограничивает, какие history targets могут обещать его. Не выбран за владельца ни logical Previous, ни hot-history размер. Полный Previous после cold eviction не внедрён и не квалифицирован.

## 13. Undo Source Restoration

SavedOccurrence сохраняет exact entry, source variant и insertion origin. Warm BoundLocal сохраняет pin clone; remote — полный request authority. Actual `source_for` обязателен для корректного варианта. Undo reinsertion восстанавливает исходный источник, не «найденный заново похожий» path/rep.

Сохранены **8 records / 64 KiB** conservative retained-payload budget. Это не измерение RSS и не общий FD budget. Strict PlaybackFence включает accepted `(occurrence,generation,epoch,source_revision)`, pending `(occurrence,intent,generation)`, native generation/epoch и exits; queue revision сама по себе недостаточна.

Native probes подтверждают: Previous меняет playback fence даже при неизменной queue revision и при неудачном reopen; старый Undo получает typed `Edit(PlaybackChanged)`, pin удалённого C освобождается. Warm baseline Undo дополнительно покрыт 68 PCM cases.

Cold source-restoring Undo может восстановить exact logical record, но не закрытый прежний open file description. При subsequent preparation возможен новый отказ. Это Decision E, а не полностью совместимый Undo. Никакая вторая Undo history, ослабление fence или увеличение budget не добавлены.

## 14. Remote Authorization

Проверен фактический `liteplayer-http::{session,request}` и runtime `{remote_session,control/refresh,refresh}`. QueueEntry remote не содержит URL/headers; request authority живёт отдельно. AuthorizedRemoteRequest хранит redacted URL/headers/CA, access policy, optional strong ETag+length, заранее разрешённый refresh request. Его создание не стартует transport (observer snapshot None).

Admission bounds: URL ≤2048 bytes, ≤8 headers и 4096 bytes, CA ≤16384 bytes, buffer 64 KiB; общий runtime resolved request payload ограничен 256 KiB. Политики OwnedLoopback и TrustedHttpsOrigin различны; DNS/domain authorization последней принадлежит trusted resolver и не доказана одной проверкой URL. Entity: strong ETag ≤512, positive bounded length. Refresh требует **того же URL и CA**, equality сравнивает headers, access, entity, refresh headers. Одинаковый ETag на другом URL недостаточен. Debug не выдаёт URL/credentials/entity validator.

Действующие control guards проверяют active generation, media epoch/source identity/revision и refresh request authority/deadline; Stop/retire прекращает transport/worker. Loopback fixtures исполнили 8 cases: expired, refresh, refresh-stop, recovery-mutation, changed-etag, refresh-changed, request-budget, shutdown-headers. Дополнительный unit test отвергает URL/credential substitution, weak/invalid entity, запрещённые hosts/userinfo/framing headers/oversized request и проверяет redaction.

Remote имеет холодную request authority без idle connection FD уже сейчас. URL-only ColdSource не эквивалентен; новый credential store/renewal protocol не создавался. Remote cold migration и remote prepared chain не квалифицированы этими обычными session tests.

## 15. Source Lifetime & FD Ownership

Отдельные pools: logical source metadata; shared root authorities; queue/adapter pins; exact warm Undo pins; decoder/active media descriptors; prepared successor; library SQLite connections; remote workers/sockets. Stop закрывает active playback resources, но не pins живой queue. Queue removal/pruning закрывает pin, когда его больше не держат другие occurrences/Undo/adapter/decoder.

Исследованный C cold record содержит candidate/class/Arc authority, без media File; Authority хранит Weak root reference. Actual bind добавляет media FD на lifetime lease; после drop возвращается исходный FD count. A и B Arc sharing освобождают последний FD только после последнего strong reference. D держит root File через shared Arc и отдельный original candidate proof на каждый grant; revoke запрещает use, а ресурс освобождается после drop holders.

При 100k distinct D mint проверено: все 100k grants разделяют один root FD; lease временно добавляет media FD; после drop всех grants FD возвращается к baseline. Это **один root**, не гарантия для 100k roots. 100k candidate proofs не дают root-wide permission. SQLite descriptors и decoder/prepared/history resources не входят в цифру «0 cold media FD». Обещания total FD≤4 нет.

## 16. Authorization Latency

Release, полный действующий SHA-256, фиксированные valid fixtures: tiny 30 ms FLAC; normal 4 min FLAC; long 40 min FLAC; large 5 min noise lossless FLAC; MP3 и M4A/AAC. Указаны реальные encoded sizes, без предположения о размере по duration. 120 warm samples и 30 advisory-cold на файл. p95 nearest rank; p99 сознательно подавлен (менее 1000 samples).

| File | Bytes | Cache | N | p50 ms | p95 ms | CPU p50 ms | Σ proc read_bytes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| large.flac | 43150772 | warm | 120 | 21.717 | 21.979 | 21.582 | 0 |
| long.flac | 32353938 | warm | 120 | 16.362 | 16.697 | 16.303 | 0 |
| normal.flac | 3233538 | warm | 120 | 1.700 | 1.825 | 1.693 | 0 |
| sample.m4a | 486897 | warm | 120 | 0.375 | 0.387 | 0.374 | 0 |
| sample.mp3 | 480645 | warm | 120 | 0.374 | 0.398 | 0.372 | 0 |
| small.flac | 574 | warm | 120 | 0.140 | 0.167 | 0.140 | 0 |
| large.flac | 43150772 | advisory_cold | 30 | 130.308 | 144.758 | 26.352 | 1294540800 |
| long.flac | 32353938 | advisory_cold | 30 | 68.696 | 70.430 | 22.559 | 120717312 |
| normal.flac | 3233538 | advisory_cold | 30 | 10.647 | 11.093 | 2.513 | 15392768 |
| sample.m4a | 486897 | advisory_cold | 30 | 2.526 | 2.647 | 0.564 | 14622720 |
| sample.mp3 | 480645 | advisory_cold | 30 | 2.517 | 2.705 | 0.549 | 14499840 |
| small.flac | 574 | advisory_cold | 30 | 0.164 | 0.209 | 0.165 | 0 |

`bytes` verifier равны полному размеру файла в каждом successful sample; negative wrong-digest test также читает все байты. No SHA skip. Hash CPU/wall и остаток полного bind (resolve/SQL/context/stat/traversal/final guards) доступны в summary. Сам остаток не называется чистой стоимостью open.

Advisory cold: fsync и POSIX_FADV_DONTNEED **только принадлежащего эксперименту fixture** перед timed authorize. Fadvise/fsync не включены в latency; kernel не обещает eviction. В частности tiny fixture остаётся cache-resident; физические read_bytes сохранены отдельно. Не использовался global drop_caches. Это не universal cold-cache distribution.

`operations.jsonl` отдельно содержит 120 samples каждого настоящего resolve-only, open_beneath-only, warm pin descriptor и fresh Library authorize. Первые два **не дают authorization**. `concurrent.jsonl` — 2 и 4 worker readers, по 30 fresh full authorizations на worker, самый большой fixture. Это нагрузка authorization, не prepared successor proof. В финальном timing проходе компиляторы и другие исследовательские процессы уже завершены; host/CPU не эксклюзивен.

Cancellation: p50 после выставления token 29.53 μs, p95 37.49 μs, 30 samples, по 65536 прочитанных bytes. Отмена вводится после завершения первого warm positioned read; blocked disk I/O этим не квалифицирован.

Full path selected→resolve→auth→pin→public admission→first accepted PCM измерен отдельно (`native-cold/`). First PCM — upper bound по receipt, не акустическая метка и не точный момент самого первого decoded frame. BoundLocal native prepared acceptance отсутствует; нельзя заключить, что cold authorization сохраняет short-track gapless.

## 17. Memory / Allocation / FD Results

C source record `size_of=272` bytes (inline, с full Stamp и двумя PathBuf); occurrence `(128-bit ID, Arc record)` — 24 bytes. Heap paths, Arc blocks, SQLite/C allocations не входят в inline size. Один shared authority на corpus root. Same/mixed/distinct содержат 1 / N÷10 / N уникальных real candidate identities. Таблица — один construction sample на fresh process, не latency distribution.

| N | Set | Unique | ΔRSS MiB | ΔPSS MiB | ΔRust live bytes | ΔFD | Create ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1000 | distinct | 1000 | 1.04 | 1.01 | 509890 | 0 | 62.266 |
| 10000 | distinct | 10000 | 7.44 | 7.45 | 5123770 | 0 | 618.117 |
| 100000 | distinct | 100000 | 55.50 | 56.52 | 50951274 | 0 | 13808.950 |
| 1000 | mixed | 100 | 0.27 | 0.26 | 75222 | 0 | 6.437 |
| 10000 | mixed | 1000 | 1.23 | 1.23 | 725890 | 0 | 62.273 |
| 100000 | mixed | 10000 | 9.50 | 9.50 | 7283770 | 0 | 615.383 |
| 1000 | same | 1 | 0.18 | 0.18 | 27205 | 0 | 0.387 |
| 10000 | same | 1 | 0.32 | 0.32 | 243205 | 0 | 0.426 |
| 100000 | same | 1 | 2.39 | 2.38 | 2403205 | 0 | 1.834 |

Allocation executable собирается отдельно feature `d1-countalloc`; timing binary не использует counting allocator. Raw `alloc-scale-*`, `alloc-perf.jsonl` и summary содержат requested Rust bytes, calls, live/peak. Эти counts включают research observation/JSON allocations и не охватывают C/SQLite/codec allocator. Allocation peak — process cumulative, не независимый per-operation temporary peak. RSS high water и sampled PSS сохранены; sampled PSS не называется непрерывно измеренным peak.

A: 256 independent authorizations одного файла добавляют 256 media FD. B: 100k occurrences из одного настоящего grant добавляют 1 media FD; 256 distinct authorized files добавляют 256 FD. После drop FD возвращаются. Это не повод считать B решением arbitrary distinct scaling.

D: | N | Set | Unique proofs | ΔRSS MiB | ΔFD | Mint ms | Rebind ms |
| --- | --- | --- | --- | --- | --- | --- |
| 1000 | distinct | 1000 | 1.51 | 1 | 242.932 | 0.025 |
| 10000 | distinct | 10000 | 11.54 | 1 | 4352.768 | 0.037 |
| 100000 | distinct | 100000 | 96.00 | 1 | 27111.383 | 0.030 |
| 1000 | mixed | 100 | 0.32 | 1 | 24.368 | 0.023 |
| 10000 | mixed | 1000 | 1.74 | 1 | 241.922 | 0.024 |
| 100000 | mixed | 10000 | 13.60 | 1 | 2383.944 | 0.028 |
| 1000 | same | 1 | 0.24 | 1 | 0.900 | 0.031 |
| 10000 | same | 1 | 0.49 | 1 | 0.657 | 0.025 |
| 100000 | same | 1 | 2.54 | 1 | 1.567 | 0.027 |

D mint включает настоящую initial Library authorization и retained-root verification для каждого candidate; rebind всё равно считает полный SHA. Его память включает C record **и** original candidate proof в capability; это измерение конкретного PoC, не минимальная theoretical layout. После drop RSS может оставаться у allocator; закрытые FD и освобождение Rust allocations не означают немедленный возврат RSS ОС. Multi-root/D allocator-count distribution отдельно не квалифицированы.

## 18. Isolated PoC Results

Демонстрируются реальные types и APIs, не fake stat resolver: logical records без per-occurrence File; access class независимо от lease; frozen candidate; bind через реальный LibraryReader; full digest; identity rejection; no fallback в PoC dispatch; lease drop; unchanged reopen; R1/R2/R3 differences; cancellation и caller drop позднего результата.

`cold.rs` копируется только в isolated library. `probe.rs` добавляет thread-local checkpoints и byte/thread-CPU observations только в isolated FFmpeg; unsafe clock call локально разрешён в исследовательском module, production deny/forbid не менялись. Original component traversal вынесен в helper без замены resolver; Pin verifier использует исходный полный SHA. Hooks могут задержать/отменить/изменить собственные fixtures, но не подключены к audio callback.

100k corpus: отдельные inode и unique fixed-length FLAC title → unique encoded SHA; PCM seed одинаковый намеренно. Manifest/recipe и реальный scan подтверждают 100000 visited/parsed/items, zero errors. Это 100k разных library files, а не 100k aliases одного path. Дополнительно отдельные byte-identical physical files доказывают, что digest equality не равна canonical/selected equality.

PoC source references не устанавливаются в authoritative playback order и не обходят MAX_QUEUE. Missing-lease dispatch test не исправляет production owner. Нет новой playback state machine, scheduler, credential service или Thin Vec migration.

## 19. Native Probe Results

Baseline: 68/68 executions return 0; 68 independent PCM comparisons, different_frames=0, overflow=false. Runner сохраняет честный `PARTIAL_DEVELOPMENT_RUN`, `production_certificate=false` и требует прежние RCG gates; D1 не переименовывает его в production certificate. Baseline library/runtime source не изменялся до сборки.

Remote: 8/8 cases all_pass, PCM/entity/resource evidence в `baseline-remote/`. Existing library unit regression: 23/23. Изолированные owner/remote negative contract tests: 2/2.

Experimental public cold starts: 72/72 (12 на каждый из 6 fixtures), реальный bind→ResolvedLocalSource→replace_sources→PlayOccurrence. Native completion требует current facts + generation/epoch + accepted media frames. Source hashes и snapshots сохранены. Это механизм/latency, **без нового независимого PCM equality oracle**. Перед каждым sample Stop; SessionHost initialization исключена из таймера.

| File | N | Resolve p50 ms | Pin ready p50 ms | Admitted p50 ms | First PCM receipt p50 ms | First PCM min–max ms |
| --- | --- | --- | --- | --- | --- | --- |
| small.flac | 12 | 0.182 | 0.361 | 0.406 | 4.997 | 4.903–85.245 |
| normal.flac | 12 | 0.197 | 2.060 | 2.101 | 10.290 | 4.925–10.355 |
| long.flac | 12 | 0.190 | 16.505 | 16.556 | 20.947 | 20.875–21.000 |
| large.flac | 12 | 0.195 | 21.840 | 21.889 | 26.314 | 26.188–26.328 |
| sample.mp3 | 12 | 0.197 | 0.657 | 0.689 | 4.960 | 4.862–10.350 |
| sample.m4a | 12 | 0.205 | 0.675 | 0.708 | 4.941 | 4.800–10.343 |

Точки в таблице — cumulative от selected; N=12 на format, поэтому tail qualification не заявлена. Native prepared acceptance в этих samples отсутствует.

Experimental Previous/Undo: 5/5, настоящие три sources, failure/success и strict fence проверены. Полный cold owner, 100k native admission и BoundLocal prepared chain: **NOT QUALIFIED**. Старые 68 PCM cases относятся к baseline, а не к будущему cold-source pipeline.

## 20. Race & Cancellation Analysis

Linearization points текущего кода:

| Boundary | Guard / действие |
| --- | --- |
| Library result publication | Cancellation после hash, затем final expected revision; поздняя отмена требует consumer guard |
| Adapter authorization consumption | request.epoch==epoch, !cancelled, change.is_none; worker не меняет queue |
| Owner command admission | expected queue revision, occurrence identity, source equality/provenance; authoritative QueueReducer |
| Native pending activation | facts_current, no failure, accepted_media_frames>0, matching generation/epoch и pending intent |
| Prepared adoption | Grant authority/prepared/plan IDs, exact expected identity/generation/epoch/source_revision, target, queue revision; adopt только после native Committed |
| Undo | exact PlaybackFence, record token, anchors, capacity/payload guards; изменение generation/exits инвалидирует старый record |

Actual deterministic checkpoints: cancellation mid-SHA → Cancelled и FD drop; revision change before publication → StaleRevision; late cancellation → Reader Ok, existing consumer cancel guard отвергает result; root swap after pathname anchor → existing Reader Ok для прежнего hardlinked media. Эти результаты есть на btrfs и tmpfs, с exact error/byte evidence.

Сценарий из задания «100k order; A current; B prepared; X cold auth; revision + file replacement + Previous + old Undo + late result» **NOT QUALIFIED как единый native сценарий**. Без owner migration и BoundLocal prepared API его нельзя исполнить честно. Вместо него не выдана модель за native гарантию. Отдельные существующие guards, cancellation/revision faults и native Previous/Undo проверены, но их композиция требует следующего isolated stage.

Будущий result должен связываться с occurrence ID, candidate fingerprint, expected queue revision/pending intent, request epoch/cancel и native accepted generation/epoch; owner сравнивает их в одной точке перед передачей lease в существующий Grant/open protocol. UI не принимает security decision. Stale result только drop-ится, не вызывает fallback, reorder или renewal сам по себе. Это требование следующего контракта, не уже внедрённый D1 owner.

## 21. Security Regressions

Production regressions не внесены: исходные 907 файлов сохранены. Исследование выявило два риска миграции и один существующий boundary gap:

- Удаление bound_local как FD cache может вызвать LegacyLocal fallback и неверный SessionSource в Undo. Native activation такого fallback запрещена планируемым contract; в production это ещё не исправлено.
- Retained root grant, принимаемый вместо current library permission, не наблюдает DB root unavailability. Без явного решения о lifetime authority это ослабление относительно fresh authorization; D не рекомендован как прозрачная оптимизация.
- Root anchor check по pathname не связан с opened root FD в текущем authorize. Перепроверка root descriptor — обязательный отдельный negative-test gate до утверждения strict cold root contract.

Не обнаружено принятия changed bytes/new inode как frozen candidate в проверенных C cases. Полный wrong-digest negative действительно прочитал весь fixture и отказал. Path escapes, final/intermediate symlinks, wrong factory, cross-candidate root grant и explicit PoC revoke отвергнуты. Эти тесты не доказывают безопасность hostile FS, inode generation reuse или нового native stale-bind protocol.

## 22. Behavioral Differences

C R1 отвергает безопасный metadata-only revision; C R2 требует свежую library permission и точное совпадение frozen identity; root/intermediate symlink на прежний object перестаёт работать после reauthorization. Ошибка может возникнуть перед playback вместо queue-time admission. Fresh current representation может быть разрешена библиотекой, но не совпасть со старым frozen source и быть правильно отвергнута C.

D позволяет прежний root через retained capability и может сохранить root-symlink случай A; current DB root status и library revision не отзывают ранее выданное право. Это другой срок authority. Explicit PoC revoke, напротив, прекращает C/D use, тогда как production pin не читает этот flag.

Warm Previous/Undo удерживают resource, cold logical restoration не восстанавливает прежний resource. Play-time full hash добавляет CPU/disk latency и может требовать preauthorization ahead of playback. Error namespaces и public rejection mapping тоже часть контракта: raw errors сохранены, новый UI/public cold error mapping не реализован. Поведенческая эквивалентность всей очереди не заявлена.

## 23. Explicit Product Decisions Required

Решения оставлены владельцу, без автоматического выбора:

| Decision | Варианты | Сравнение с текущим contract |
| --- | --- | --- |
| A: время permission | queue-time / play-time / hybrid | Сейчас library authorization до native source admission; resolve-only selection не равна grant |
| B: identity | original filesystem object / original encoded bytes / current authorized representation | Сейчас pin удерживает original object, проверяет path/stamp и initial full SHA; байт-identical new inode не принят |
| C: root/revision | R1 strict / R2 verified same identity / R3 retained right | R1 снижает availability, R2 требует current permission, R3 меняет revocation lifetime |
| D: Previous | exact warm / logical reauthorize / bounded hot history | Root-symlink пример различает их; предел hot history не выбран |
| E: cold Undo | exact warm source / exact logical record + later check / conditional restore | Existing strict fence и 8/64KiB сохраняются при любом варианте; exact resource после close не обещать |
| F: per class | отдельные BoundLocal/LegacyLocal/Remote policies | Их authority и renewal существенно различаются; universal URL/path abstraction скрывает границы |

Отдельный инженерный gate: root descriptor anchor и native BoundLocal prepared admission. Это не вопрос уменьшения кода и не разрешение менять production в D1.

## 24. Recommended Source Contract

Рекомендация для обсуждения и ограниченного следующего PoC — **C как unauthorized frozen selection + fresh verified bind**, с явной R1/R2 policy. Это не выбор за владельца Decision A–F и не утверждение полной совместимости с A.

```text
Logical occurrence: 128-bit occurrence ID + immutable provenance + source key
SourceRecord: immutable AccessClass + trusted authority handle + frozen CandidateIdentity
CandidateIdentity: library UUID/factory scope; item, rep, canonical, selected;
                   encoded digest; full Stamp; registered root identity + relative path;
                   selected library revision and explicit renewal policy
Lease: current authorized pin/request + source key + bind request guards
Playback instance: existing native generation/epoch/accepted identity and Grant tokens
```

Record не предоставляет access. Missing BoundLocal lease означает NeedsAuthorization; missing remote request означает MissingAuthority; LegacyLocal разрешён только явным class, никогда как default missing-map case. Bind обязан пройти действующую полную authorization (с root descriptor anchor gate), подтвердить original identity и cancellation/revision, а owner — отдельно проверить актуальность playback request перед использованием результата. Локальная ошибка не меняет order и не заменяет source current representation.

Warm Undo хранит exact SessionSource; cold Undo contract определяется отдельно. Root FD budgets, hot/history/Undo/decoder/prepared leases и metadata budgets учитываются раздельно. Сериализуемое содержимое не создаёт authority самостоятельно. D retained-root model остаётся отдельной opt-in lifetime policy с явным revocation contract; root FD и cached digest не заменяют per-candidate proof.

## 25. Minimal Migration Plan

Следующие шаги предназначены для нового isolated NUI-02D2, не выполнены в production:

1. Установить решение A–F и threat model root/object lifetime. Внести минимальную root-FD anchor validation в копию; negative root swap обязан отказать, baseline/regression cases — пройти.
2. Добавить immutable class/source metadata рядом с существующими SessionSource/bindings; перенести FD в optional lease без удаления записи class. Исправить оба open/source_for defaults и source-restoring Undo path на typed missing-authority result.
3. Сохранить current admission equality, origin, revision, duplicate-ID и atomic failure checks. Не добавлять второй QueueReducer/order owner.
4. Ввести bounded lease experiment только для BoundLocal; worker вызывает настоящий authorize и full SHA; owner принимает результат по existing intent/generation/epoch/request guards. Stale result drop. Классы LegacyLocal/Remote не мигрировать молча.
5. Сохранить warm exact Undo и явно согласованный hot history. Бюджеты pins/root handles/prepared/decoder/metadata измерять отдельно.
6. Добавить BoundLocal prepared acceptance в существующий protocol изолированно, затем реально исполнить комбинированную гонку и short-track current+successor test с независимым PCM oracle. Не понижать BoundLocal до AutomaticLocal ради прохождения probe.
7. Повторить 68 baseline cases, remote scope, per-change regression/performance и только затем запрашивать отдельное утверждение production migration. Cap 256 и architecture contracts в D1 остаются прежними.

## 26. Rejected Approaches

Отклонены: path-only authorization; удаление bound_local как способ eviction; lookup текущего item без сверки frozen representation; дедупликация только по encoded digest; trusted old SHA без freshness/object policy; восстановление grants из сериализованного path/UUID; один root grant на произвольные sibling candidates; retained-root как безусловный эквивалент current library permission; hidden cold Undo semantics; второй order/Undo owner; увеличение MAX_QUEUE для демонстрации 100k; обход native admission; skip SHA ради скорости; prepared тест через LegacyLocal fallback; fake stat resolver; 100k clones одного file как доказательство arbitrary distinct scaling; интерпретация моделей/старых PCM cases как квалификации нового cold pipeline.

## 27. Git Preservation Evidence

`preservation.json` проверяет hashes всех 907 исходных nonignored files, HEAD, index, unstaged diff и staged diff против initial evidence. Исходные dirty изменения пользователя не staged/committed/reset/clean/rebase. Изменения research library/runtime перечислены в `isolated-research.patch`; patch проверяется на исходном snapshot. Отдельный `nui02d1-only.patch` содержит только новые report/scripts основного дерева, без исходных пользовательских изменений.

`source-binary-hashes.json`/`final-binary-hashes.json` и `evidence-sha256.json` связывают source, lockfile, test/build logs, raw samples, baseline и binaries. Снимок и isolated patch позволяют отделить instrumented PoC от actual production baseline. Runtime baseline сохранён до установки hooks; extra native binaries собраны из последнего isolated source. Corpus hashes/recipe хранятся отдельно; полный manifest digest покрывает все 100k encoded file digests.

## 28. Exact Reproduction Commands

Запускать из `<repo>`, в **новом** evidence directory. Не запускать prepare поверх существующего patched isolated tree: он намеренно требует ровно один original match. Python scripts проверяют exits; `final_run.py` и `finish_measurements.py` ожидают prepared binaries и owned fixtures. Оригинальные dirty files не используются как место записи PoC.

```bash
D1_EVIDENCE=/absolute/path/to/new-evidence
mkdir -p "$D1_EVIDENCE/isolated"
tar -xzf reports/rust_core/nui02d1/baseline.tar.gz -C "$D1_EVIDENCE/isolated"
cp reports/rust_core/nui02d1/initial-hashes.json "$D1_EVIDENCE/initial-hashes.json"
# Verify every extracted file against initial-hashes before any patch.
# Required ignored fixtures/canonical qualification roots in this environment:
ln -s <repo>/tests/artifacts "$D1_EVIDENCE/isolated/tests/artifacts"
ln -s <repo>/reports/rust_core_migration_gate_review "$D1_EVIDENCE/isolated/reports/rust_core_migration_gate_review"
# Baseline must be built BEFORE prepare; select executable from compiler-artifact JSON.
cargo test --manifest-path "$D1_EVIDENCE/isolated/native/Cargo.toml" --locked --offline -j 1 -p liteplayer-runtime --lib --features diagnostics --no-run --message-format=json --target-dir "$D1_EVIDENCE/target" > "$D1_EVIDENCE/baseline-build.jsonl"
# Copy that executable to $D1_EVIDENCE/baseline-runtime-tests, then run:
python3 tests/qualification/run_headless_authority.py --binary "$D1_EVIDENCE/baseline-runtime-tests"
python3 tests/qualification/run_queue_scalability_checks.py --binary "$D1_EVIDENCE/baseline-runtime-tests" --out "$D1_EVIDENCE/runtime-baseline"
python3 tests/qualification/run_remote_session.py --binary "$D1_EVIDENCE/baseline-runtime-tests" --cases transport-expired,transport-refresh,refresh-stop,recovery-mutation,failure-changed-etag,failure-refresh-changed,request-budget,shutdown-headers
python3 tests/qualification/source_identity/prepare.py --isolated "$D1_EVIDENCE/isolated" --evidence "$D1_EVIDENCE"
# First build updates only isolated lock's existing libc dependency edge; then --locked.
cargo build --release --offline -j 1 --manifest-path "$D1_EVIDENCE/isolated/native/Cargo.toml" -p liteplayer-library --example nui02d1 --target-dir "$D1_EVIDENCE/target"
cp "$D1_EVIDENCE/target/release/examples/nui02d1" "$D1_EVIDENCE/study-validated"
cargo build --release --locked --offline -j 1 --manifest-path "$D1_EVIDENCE/isolated/native/Cargo.toml" -p liteplayer-library --example nui02d1 --features d1-countalloc --target-dir "$D1_EVIDENCE/target"
cp "$D1_EVIDENCE/target/release/examples/nui02d1" "$D1_EVIDENCE/study-alloc"
python3 tests/qualification/source_identity/fixtures.py --out "$D1_EVIDENCE/fixtures" --count 100000
for D1_PHASE in truth scale perf; do
  python3 tests/qualification/source_identity/run.py --binary "$D1_EVIDENCE/study-validated" --out "$D1_EVIDENCE" --phase "$D1_PHASE"
done
cargo build --release --locked --offline -j 1 --manifest-path "$D1_EVIDENCE/isolated/native/Cargo.toml" -p liteplayer-library --example nui02d1_comparison --example nui02d1_capabilities --target-dir "$D1_EVIDENCE/target"
cargo build --release --locked --offline -j 1 --manifest-path "$D1_EVIDENCE/isolated/native/Cargo.toml" -p liteplayer-runtime --example nui02d1_native --example nui02d1_previous --features diagnostics --target-dir "$D1_EVIDENCE/target"
# Copy examples to evidence, then execute the exact argv in native-cold/execution.json
# and native-previous-undo/results.json using native_run.py with a private PipeWire server.
# Additional deterministic modes (all evidence paths must be fresh):
"$D1_EVIDENCE/study-validated" extras "$D1_EVIDENCE/extra-case" "$D1_EVIDENCE/fixtures/perf/small.flac"
"$D1_EVIDENCE/study-validated" cancel_perf "$D1_EVIDENCE/performance-library.db" 30
"$D1_EVIDENCE/target/release/examples/nui02d1_capabilities" "$D1_EVIDENCE/corpus-library.db" 100000 distinct
"$D1_EVIDENCE/target/release/examples/nui02d1_comparison" "$D1_EVIDENCE/performance-library.db"
cargo test --locked --offline -j 1 --manifest-path "$D1_EVIDENCE/isolated/native/Cargo.toml" -p liteplayer-library --lib --target-dir "$D1_EVIDENCE/target"
# For two isolated runtime tests create owner music fixture and set D1_OWNER_FIXTURE_DIR.
cargo test --locked --offline -j 1 --manifest-path "$D1_EVIDENCE/isolated/native/Cargo.toml" -p liteplayer-runtime --lib --features diagnostics d1_ --target-dir "$D1_EVIDENCE/target" -- --nocapture
```

Build logs сохраняют фактически исполненные команды/артефакты этого run; `finish_measurements.py` повторяет serial timing после завершения compiler workloads. Для повторного baseline runner требуются установленные локальные FFmpeg/PipeWire libraries и ignored inspector artifacts: это зафиксированный локальный эксперимент, не portable clean-room certification. `prepare` fresh-copy reproduction проверена отдельно. Базовые runners пишут свои canonical reports; копии этих raw reports сохранены внутри D1 evidence. `native_run.py` Previous fixture по умолчанию берёт предыдущий D0 corpus; его path и hashes сохранены и могут быть переданы прямо предыдущему runner.

## 29. Final Status

| Gate | Status |
| --- | --- |
| D1_SOURCE_IDENTITY | PASS — фактический аудит, negative tests и ограниченные boundaries установлены |
| D1_COLD_REFERENCE | PARTIAL — C frozen identity в tested scope, без полной A-equivalence; D lifetime отдельно |
| D1_PREVIOUS_UNDO | DESIGN DECISION REQUIRED — exact warm сохранён, cold restoration другой contract |
| D1_AUTHORIZATION_PERFORMANCE | PARTIAL — release full auth + ordinary native first PCM measured; prepared/cache/FS limits explicit |
| D1_NATIVE_COMPATIBILITY | PASS только исполненные baseline/probes; новый cold prepared/100k combined pipeline NOT QUALIFIED |
| D1_OVERALL | PARTIAL |
| NUI-02D2 readiness | NOT_READY для обещанного совместимого bounded-lease/native contract до root-FD gate, A–F decisions и prepared plan |

Ответы на шесть вопросов:

1. **Да, Cold BoundLocal record без media FD возможен.** Он хранит frozen selection и access class, но не является разрешением открыть path. C bind требует настоящую текущую authorization, full digest, original identity и owner freshness guards; tested filesystem scope ограничен btrfs/tmpfs.
2. **После произвольных FS changes — нет.** Delete/replacement/new inode не восстанавливают исходный объект; byte equality недостаточна. Root/intermediate symlink может сохранять A pin и ломать fresh auth. Закрытое исходное open file description и identity через inode reuse не восстановлены доказанно.
3. **Да, зависимость class от live map можно устранить локально.** Нужны persistent immutable class/source metadata в owner и SavedOccurrence, optional lease отдельно, typed missing-lease branch в open/source_for, сохранение admission и существующих request/native guards. В D1 это не внедрено.
4. **Цена измерена отдельно.** Inline C record 272 B, occurrence 24 B; heap/RSS/allocator/FD и CPU/latency таблицы выше. 100k distinct C даёт 0 media FD, D — 1 root FD на один root с большим proof storage. Полная authorization читает весь encoded file; reuse root не устраняет SHA.
5. **Exact warm Previous/Undo сохранены baseline и probes; cold меняет availability и момент ошибки.** Old pin root-symlink success не переносится автоматически в C. Exact warm source restoration нельзя назвать exact cold resource restoration. Strict fence, 8 records/64 KiB и provenance остаются обязательными.
6. **NOT_READY для заявленного следующего совместимого pipeline.** Ограниченный FD-free metadata/bind PoC доказан; остаются root descriptor validation, продуктовые решения A–F и реальная BoundLocal prepared/combined-race qualification. Ни производительность, ни независимые 68 baseline PCM tests не заменяют эти gates.

Уровень уверенности: MEDIUM. Непроверенные cases и причины перечислены в `unqualified.json`; ни одному из них не присвоен скрытый PASS.
