# LitePlayer — NUI-02D1.1: Root Authority Hardening

Targeted production security fix. Evidence: [`reports/rust_core/nui02d1_1/`](../../reports/rust_core/nui02d1_1/).

## 1. Executive Summary

**NUI-02D1.1: targeted production fix. Все gates PASS в проверенном Linux scope (btrfs/tmpfs).** Library authorization проверяет identity именно открытого root FD и передаёт этот же FD во descriptor-relative traversal. Исходный deterministic root swap воспроизведён на сохранённом baseline и отвергается исправленным кодом как `SourceChanged` **до первого relative component**.

Production delta ограничена `liteplayer-library`: одна смена вызова authorize, небольшие internal helpers открытия/проверки/обхода и reuse той же anchor validation в scan. Прежние pathname, media stamp, full SHA-256, cancellation и revision checks сохранены; dependencies, anchor format, queue/native/remote/Previous/Undo контракты не менялись.

Проверены 72 matrix observations (18 × 2 версии × 2 FS), 24 library tests, 28 app tests, 86 обычных runtime tests и дополнительные existing runtime checks, 68 independent native PCM cases и 5 native Previous/Undo probes. Release comparison: 240 samples на файл и версию, 6 formats/sizes; дополнительная root FD validation ~1,1–1,2 μs, один root open и один полный SHA на authorize, без persistent FD overhead.

PASS относится к конкретному root-authority invariant. Он не утверждает всеобщую filesystem race safety, production certificate всего продукта или готовность cold sources/bounded leases.

## 2. Initial HEAD & Dirty Tree

HEAD `f7485adf555afee10539ead88284c1425353504c`. Сохранены все 926 исходных tracked/untracked nonignored files, HEAD/status/index, staged/unstaged binary diff, точные pre-fix source и `baseline.tar.gz`. Репозиторий уже содержал substantial dirty NUI/UX и NUI-02D1 исследования; это не чистый HEAD.

`preservation.json` отделяет три намеренно изменённых существующих файла library от остальных исходных файлов и проверяет исходные пользовательские изменения. Новые security test и report/scripts перечислены отдельно. Не выполнялись reset, clean, destructive checkout, staging, commit или rebase.

## 3. Scope / Threat Model

Цель: accepted authorization не использует root FD с anchor, отличным от stored registered root identity. Атакующий может менять принадлежащие controlled fixture пути/каталоги между точно определёнными checkpoints. Replacement root имеет другой inode и hardlink **того же media object**; root mismatch изолирован от digest/stamp mismatch.

Это не демонстрация чтения произвольного стороннего файла и не sandbox escape. Доверенная SQLite library, registered root selection и локальные Linux FS semantics остаются условиями контракта. Никаких mount/format операций, global cache resets или изменений пользовательских разделов.

Graphify снова вернул `workspaces=[]` (`graphify.json`). Call graph восстановлен по текущему коду, не по несуществующему индексу. Ponytail review применён только после прохождения matrix и только к unreachable branches нового test harness; последующие library regression и performance checks прошли. Production security checks ради сокращения кода не удалялись.

## 4. Existing Root Anchor Contract

`scanner::root_anchor` строит `dev:ino:{birth_ns:?}` из `Stamp::read`. Birth time optional. Directory size/mtime/ctime **не включены**; законное изменение contents не меняет authority identity. Формат persistence не изменён.

`Library::add_root` canonicalize-ит trusted registered path, требует directory, сохраняет path/anchor в nl_roots, проверяет старый anchor при повторной регистрации и bump-ит revision. Scan проверяет pathname directory/anchor, открывает root с безопасными flags и уже до fix сравнивал anchor metadata root FD. Теперь он использует общий `verify_root_anchor` с тем же error и тем же сравнением.

`LibraryReader::resolve` проверяет library revision, eligible representation/current location/root status и media path Stamp; root descriptor он не открывает и authority не предоставляет. `authorize` сохраняет pathname join+anchor checks и получает stored root anchor из того же existing query.

Полные construction/validation sites с актуальными номерами строк: `call-sites.json`. Library Stamp содержит birth time; PinnedLocalFile media signature по-прежнему содержит dev/inode/len/mtime/ctime/ns, без добавления новых полей.

## 5. Root FD Opening Path

`open_root(root)` использует прежние read-only OpenOptions и `O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC`. `open_authorized_beneath(root, relative, expected_anchor)` открывает ровно один root, вызывает verify на этом File и передаёт File по ownership в `open_relative`.

`open_relative` получает только File и relative path, не root pathname. Он сохраняет прежние normal-component и depth≤64 ограничения, `/proc/self/fd/<current FD>/<component>` и flags; intermediate directories требуют O_DIRECTORY, final object должен быть regular file. Публичный `open_beneath` остаётся прежним non-authorizing utility через те же open/traversal helpers; никакого нового root-wide grant не создано.

## 6. Confirmed Original TOCTOU

Сохранённый baseline повторно собран с test-only checkpoints, без FD-anchor comparison. Для обоих FS sequence: resolve → успешный pathname anchor check A → rename A → replacement B → root open B → прежние media identity/digest checks → **Ok**. `root_open.anchor` равен B, не stored A. A/B hardlinks имеют один dev/inode, тот же size/mtime/ctime/birth и encoded SHA.

Patched: та же controlled последовательность → open B → metadata именно FD B → root_mismatch → **SourceChanged**, без `before_component`, media File или AuthorizedLibrarySource. Anchor в DB не обновляется. Доказательство новое, а не только ссылка на D1.

Baseline fixtures и mutation выполняются до сравнения FD; hardlink создан **до scan**, поэтому не возникает случайного отказа из-за изменения link-count/ctime. Никаких ENOENT или SHA side effects в исправленном rejection этого случая.

## 7. Exact Production Changes

1. `authorization.rs`: прежний вызов `open_beneath` заменён на internal `open_authorized_beneath(..., &stored_anchor)`; все прежние проверки вокруг него сохранены.
2. `scanner.rs`: извлечены безопасное root opening и существующий relative traversal; новый internal authorized wrapper проверяет root FD **до traversal**. Общий `verify_root_anchor` используется также в scan вместо равнозначного inline comparison.
3. `lib.rs`/новый `root_authority_tests.rs`: только cfg(test) wiring. Checkpoints в двух исходных файлах также cfg(test), отсутствуют в обычной library сборке.

`minimal-production.patch` содержит только runtime delta двух файлов; `test-only.patch` — hooks и новый harness; `nui02d1-1.patch` — весь scoped change относительно сохранённого dirty baseline. Ни один старый media/path guard не удалён. Новый Error variant и новые dependencies не понадобились: root mismatch использует существующий SourceChanged, I/O errors остаются Io.

## 8. Before/After Control Flow

```mermaid
flowchart TD
  R[resolve + expected library revision] --> P[path join + pathname root anchor]
  P --> O[open root FD with original flags]
  O --> V[read metadata of that FD]
  V --> C{FD anchor equals stored anchor?}
  C -- no --> E[SourceChanged; drop FD; publish nothing]
  C -- yes --> T[move SAME File into relative traversal]
  T --> M[opened media Stamp]
  M --> H[full encoded SHA + pin check]
  H --> F[cancellation + final revision]
  F --> A[AuthorizedLibrarySource]
```

Before: P→O→T, без V/C. After: P остаётся прежним вспомогательным guard; V/C доказывает identity реально используемого root FD. Повторного open root pathname после проверки нет. Directory contents не превращены в новый authorization policy.

## 9. Descriptor Ownership

```text
open_root -> owned File A
                 |
verify_root_anchor(&A)  // borrowed metadata, no extra File
                 |
open_relative(A, relative)  // move same File, root pathname unavailable
                 |
       next component File replaces/drops previous directory File
                 |
regular media File -> stamp -> full verify -> Arc<File> in pin
```

Любой `?`/mismatch возвращает ошибку и RAII закрывает текущий root/intermediate/media File. Успех удерживает только прежний media pin; Arc ownership/queue/Undo leases не менялись. Раздельно учитываются SQLite owner descriptors и temporary source descriptors; нет нового persistent root FD на source.

## 10. Deterministic Race Reproducer

Новый `native/liteplayer-library/src/root_authority_tests.rs` содержит один matrix test с управляемыми inline interleavings и guarded hook lifetime. Thread-local FnMut выполняется синхронно на test thread, без sleep/случайного планирования; hook удаляется RAII. Events: before/after pathname check, root open, before validation, validated/mismatch, before/after component, before publication. Test-only metadata error вводится отдельным явно помеченным failure point.

Fixture: A/sub/track.flac, B/sub/track.flac (hardlink), owned library DB. Разные root anchors утверждаются до атаки. Trace фиксирует actual FD number, proc-FD target, metadata anchor/Stamp и fdinfo flags; expected identity, media digest и FD snapshots сохранены. Успешные cases сравнивают FD и anchor validation с первым traversal event. Swap cases дополнительно утверждают неизменность media Stamp/SHA после swap.

`matrix.py` проверяет тип FS и ограничивает process timeout 60 s. Artifact `NUI_D1_1_BASELINE=1` компилируется только из сохранённого original copy и меняет test expectation, не поведение normal production artifact. Baseline root stage назван root_unchecked, не выдаётся за validation. Historical и patched raw traces: `matrix-{baseline,patched}-{btrfs,tmpfs}.json`.

## 11. Root Swap Matrix

| Case | Before | After |
| --- | --- | --- |
| unchanged | ALLOW | ALLOW |
| authorized_hardlink | ALLOW | ALLOW |
| swap_before_path_check | SourceChanged | SourceChanged |
| swap_before_root_open | ALLOW | SourceChanged |
| swap_after_root_open | ALLOW | ALLOW |
| swap_after_root_validation | ALLOW | ALLOW |
| root_symlink | SourceChanged | SourceChanged |
| root_symlink_before_open | Io(Os { code: 20, kind: NotADirectory, message: "Not a directory" }) | Io(Os { code: 20, kind: NotADirectory, message: "Not a directory" }) |
| intermediate_symlink | Io(Os { code: 20, kind: NotADirectory, message: "Not a directory" }) | Io(Os { code: 20, kind: NotADirectory, message: "Not a directory" }) |
| final_symlink | Io(Os { code: 40, kind: FilesystemLoop, message: "Too many levels of symbolic links" }) | Io(Os { code: 40, kind: FilesystemLoop, message: "Too many levels of symbolic links" }) |
| parent_renamed | ALLOW | ALLOW |
| media_inode | SourceChanged | SourceChanged |
| media_bytes | SourceChanged | SourceChanged |
| digest_mismatch | SourceChanged | SourceChanged |
| cancel_traversal | Cancelled | Cancelled |
| root_open_error | Io(Os { code: 20, kind: NotADirectory, message: "Not a directory" }) | Io(Os { code: 20, kind: NotADirectory, message: "Not a directory" }) |
| root_metadata_error_injected | Io(Custom { kind: Other, error: "test-only root metadata failure" }) | Io(Custom { kind: Other, error: "test-only root metadata failure" }) |
| stale_revision | StaleRevision | StaleRevision |

После root open/validation путь может указывать на B, но traversal использует **проверенный A FD**. С same-object hardlink конечный pin path check также проходит — существующая media/path policy это допускает. Новое требование о late root pathname equality не изобреталось. `parent_renamed` доказывает аналогичное удержание root descriptor при смене родителя.

`root_metadata_error_injected` — контролируемый Io failure перед metadata check с уже открытым FD, а не утверждение о реально вызванном kernel EBADF. `root_open_error` — настоящий ENOTDIR при замене pathname regular file. Cancel в traversal сохраняет прежнюю cooperative policy: cancellation подтверждается до publication; новая polling loop не добавлена.

## 12. btrfs Results

18 historical + 18 patched cases PASS. На pre-fix wrong-root swap принят, на patch SourceChanged до traversal. FD identity и media invariance утверждены внутри test; source FD cleanup и закрытие всех owned DB/source descriptors после owner drop проверены во всех случаях. Existing symlink/traversal/Stamp/digest/cancel/revision rejections сохранены. Корпус полностью принадлежит evidence directory на существующем btrfs.

## 13. tmpfs Results

Те же 18+18 controlled cases PASS в отдельном owned /tmp directory на tmpfs. Birth-time значения и anchors записаны фактически, не заимствованы из btrfs. Семантика rename/hardlink/descriptor pinning наблюдалась отдельно. Никаких новых mount или privileged cache changes.

Другие FS, network/FUSE и иные ОС NOT TESTED. Установлен только x86_64-unknown-linux-gnu rustlib; rustup/rustfmt отсутствуют. Новая production metadata operation — переносимый File::metadata внутри уже Unix/Linux-specific crate; новых platform APIs/dependencies нет. Existing /proc traversal не объявлен универсальной платформенной абстракцией.

## 14. Symlink / Traversal Regression

Root→symlink до pathname check сохраняет SourceChanged policy. Root→symlink после check отвергает прежний O_DIRECTORY|O_NOFOLLOW open (Io). Intermediate и final symlinks отвергнуты существующим traversal. FD flags в root-open traces машинно проверены на read-only, DIRECTORY, NOFOLLOW, NONBLOCK и CLOEXEC.

Пустой, absolute, parent-relative и depth>64 inputs отдельно отвергнуты настоящим public utility; internal authorized route использует тот же неизменённый `open_relative`. Existing non-UTF8/symlink/path negative tests library проходят без изменений. Обычная path concatenation вместо descriptor traversal не применялась.

## 15. Media Stamp / SHA Compatibility

Media replacement new inode и changed bytes после resolve отвергаются существующим opened-media Stamp guard. Для digest-only negative собственный DB location stamp обновлён после изменения encoded bytes, **digest намеренно оставлен старым**: root корректен, opened media Stamp соответствует DB, реальный verifier всё равно выдаёт SourceChanged. `sha-negative-proof.json` связывает trace/DB Stamp и ожидаемый digest; это тест повреждённого/устаревшего evidence, не production обход.

FFmpeg verifier production source не изменялся. Release observation copies подтверждают один полный hash и ровно size bytes на каждый successful authorize до/после. Нет второго SHA или traversal. Cancellation после verify и final revision check остаются в прежнем порядке; специально расширять late-cancellation policy этот fix не пытается.

## 16. Source Identity Compatibility

Успешные matrix grants сохраняют canonical, selected, encoded digest и full candidate Stamp выбранного источника внутри каждого DB scope. Между независимыми fixture DB canonical UUID различаются по определению; их равенство между чужими DB не обещается.

Release before/after используют **одну DB и одинаковые fixtures**: canonical/selected/digest сопоставлены побайтно, все 1440 logged unchanged authorizations на каждую версию успешны. QueueEntryId, source revision, BoundLocal/LegacyLocal discrimination и remote request authority не менялись. Library failure не создаёт AuthorizedLibrarySource и потому не может опубликовать новый SessionSource; fallback/retry/anchor renewal в fix отсутствуют.

Существующий broader owner missing-binding hazard из D1 не исправлялся и не активировался этим изменением. Root hardening не разрешает удалять bindings или ослаблять admission.

## 17. Resource Cleanup / FD

Во всех matrix failure/success-drop случаях temporary source FD возвращаются к исходному count; после drop LibraryReader/Library **все** owned case FD исчезают. В stale-revision injection дополнительный writer может оставить SQLite deferred-close handle до окончания DB owners: он отделён от root/media descriptors и тоже закрывается после owner drop. Это не скрыто тестом «точный global FD count» на многопоточном процессе.

Release samples: success временно +1 media FD, после grant drop FD count исходный; persistent per-source/root добавления нет. Root FD metadata borrow не клонирует File. Native resource/shutdown evidence сохранил existing guards. RSS/PSS snapshots сохранены в raw performance samples; observed sampled maxima не называются непрерывным peak измерением.

## 18. Native PCM Results

**68/68 native executions return 0; 68 independent PCM comparisons: different_frames=0, overflow=false.** Binary собран из текущего production tree с root hardening. `native-root-symbols.txt` подтверждает новые verifier/wrapper symbols и отсутствие library root_authority_tests в dependency; cfg(test) hooks не входят в обычную library, даже когда runtime executable является test harness.

`native-pcm/` содержит неизменённые PCM oracle результаты, accepted/native events, loaded-library evidence и resource snapshots. Сохранён честный runner status PARTIAL_DEVELOPMENT_RUN, production_certificate=false: локальный security gate PASS не переименовывает packaging/certification всего продукта.

Также runtime ordinary suite: 86 passed, 25 отдельно ignored; existing selected finite/pause/failure/projection checks исполнены отдельным runner, все PASS. Library: 24 passed. App library target: 28 passed, 1 ignored synthetic benchmark. Первый app-bin target содержал 0 tests; это обнаружено, и реально исполнен library test executable. Эти cases проверяют нынешний pipeline с исправленной авторизацией, не будущие cold sources.

## 19. Previous / Undo Regression

5/5 public native probes: unchanged, deleted, replaced, identical-bytes-new-inode, root-symlink. Использованы три настоящих авторизованных library sources, playback A→B, remove waiting C с source-restoring Undo, затем Previous и проверка старого Undo token. Unchanged/root-symlink pin behavior сохранён, deleted/replaced/new inode дают прежний typed failure.

Queue revision не заменяет strict playback fence: смена generation/exits при Previous (включая failure) инвалидирует old Undo как Edit(PlaybackChanged), retained C FD закрывается. В 68 PCM suite дополнительно проходят существующие bound-source, duplicate/provenance и Undo/Previous cases. Не менялись 8-record/64KiB budget, queue reducer, MAX_QUEUE=256, history, native generation/epoch или gapless protocol.

## 20. Authorization Performance

Release warm, six valid fixtures: 574 B tiny FLAC, normal/long/large lossless, MP3/M4A. 5 warmup authorizations перед каждой серией, 120 samples/file/process; два порядка before→after и after→before, всего **240 samples/file/version**, 1440 logged successful authorizations на версию. Все compiler/native-regression workloads завершены до timed passes. Host не эксклюзивен; это сравнительный локальный замер, не universal latency SLA.

| File | Bytes | Before p50 μs | After p50 μs | After p95 μs | FD validation p50 μs | Median Δ |
| --- | --- | --- | --- | --- | --- | --- |
| large.flac | 43150772 | 21921.21 | 21903.01 | 22140.72 | 1.22 | -0.08% |
| long.flac | 32353938 | 15874.91 | 15876.40 | 16103.17 | 1.18 | +0.01% |
| normal.flac | 3233538 | 1629.81 | 1626.12 | 1639.03 | 1.13 | -0.23% |
| sample.m4a | 486897 | 321.76 | 322.28 | 333.46 | 1.12 | +0.16% |
| sample.mp3 | 480645 | 319.84 | 320.22 | 331.81 | 1.12 | +0.12% |
| small.flac | 574 | 87.39 | 86.74 | 97.58 | 1.12 | -0.75% |

Raw total wall/thread CPU, root open, opened-root validation, traversal, full SHA wall/bytes, FD и RSS/PSS: `performance-*.jsonl`; агрегаты — `performance-summary.json`. Поле file в raw — byte-preserving Rust OsStr `{Unix:[bytes]}`, summary декодирует basename. Phase observation одинаковая до/после и отсутствует в production; CPU clock использует уже существующий libc только в isolated example.

Дополнительный descriptor metadata+anchor comparison ~1,1–1,2 μs. Median total variation всех fixtures в этих проходах менее 1% и обоих знаков; устойчивое значимое удорожание не обнаружено. Это observation, не искусственный threshold PASS. p95 сохранён; p99 не оценивается по 240 samples. Не выполнялся cold-cache benchmark, не менялись cache sysctls.

Один root open и один full hash на каждый sample проверяются asserts, active pin +1 FD и return-to-baseline после drop тоже. RSS/PSS differences содержат shared-page accounting/process noise; никакого нового persistent source resource нет.

Первый after build оказался reused из общего Cargo target (одинаковый executable hash), что обнаружено **до любых measurements**. Такие артефакты отброшены. Финальные before/after package sources force-refreshed в owned copies, logs явно показывают обе компиляции, hashes различаются, after validation phase >0 / before=0. Для воспроизведения рекомендуются разные target directories.

## 21. Security Proof Boundaries

Доказательство узкого invariant:

1. Stored authority identity — прежний dev/inode/optional-birth root anchor, полученный trusted root registration.
2. Один root File открыт прежними DIRECTORY/NOFOLLOW flags; metadata берётся из File, а не из pathname.
3. Mismatch возвращает SourceChanged до traversal, File закрывается, grant не публикуется.
4. Успешно проверенный File передаётся **по ownership** в helper, у которого нет root pathname. Повторно открыть другой root через этот path он не может.
5. Component traversal, opened-media Stamp, полный SHA, pin path/FD check, cancellation и final revision сохранены.

Отсюда successful authorization больше не использует **открытый и проверенный** root FD с identity, отличной от stored anchor, в протестированной local Linux модели. Swap после open может сменить pathname, но не pinned root object; это не новый отказ по late-path policy.

Не доказаны исчезновение всех TOCTOU, immutable snapshot дерева/содержимого, continuous ancestry при concurrent child rename, невозможность inode reuse на любой FS, hostile/FUSE/NFS metadata authenticity или межплатформенная универсальность. Fix не создаёт permission на cold reopen.

## 22. Remaining Risks

Root/child directories после проверки могут переименовываться; FD удерживает object, не атомарный снимок namespace. Media может изменяться после проверки: существующий pin не immutable bytes snapshot. Optional birth/inode identity не заменяет threat model удалённых/враждебных FS. Эти ограничения существовали и не устраняются локальным fix.

Отдельная новая vulnerability, требующая остановки по BLOCKED_BY_BROADER_SECURITY_CONTRACT, не установлена. Описанный D1 root-swap gap закрывается локально. Existing late cancellation consumer guard, owner missing-binding fallback, cold Previous/Undo decisions и BoundLocal prepared qualification остаются отдельными D1 follow-ups; scope не расширен. Этот PASS не переводит весь D1 или D2 автоматически в READY.

## 23. Files Changed

Production runtime behavior: `native/liteplayer-library/src/authorization.rs`, `scanner.rs`. Test-only: cfg wiring в тех же files, `lib.rs`, новый `root_authority_tests.rs`. Документ — этот файл; reproduction/measurement scripts — `tests/qualification/root_authority/`.

`minimal-production.patch`, `test-only.patch`, `nui02d1-1.patch`, `source-binary-hashes.json` перечисляют точные versions/deltas. FFmpeg/runtime/app source в основном tree не изменялись. Isolated observation changes отдельно в `instrumentation.patch`; они не устанавливаются в production.

## 24. Preservation Evidence

`preservation.json`: исходные hashes проверены с разрешённой delta только трёх library files; все остальные исходные пользовательские файлы побайтно прежние. HEAD/index/staged diff сохранены. Нормализованный final diff после удаления нашего scoped delta совпадает с initial unstaged diff.

Full patch проверен на извлечённом exact dirty baseline; minimal-production.patch и test-only.patch применимы последовательно и воспроизводят итоговую library source. Snapshot archive hashes, source snapshots, измеренные binaries и evidence hashes сохранены. Изначальные D1 evidence/source не перезаписывались. Ни staging, ни commit не выполнялись.

## 25. Exact Reproduction Commands

Основные команды выполненного run (cwd `<repo>`):

```bash
# Actual current production tree, no instrumented benchmark modules:
cargo test --locked --offline -j 1 --manifest-path native/Cargo.toml -p liteplayer-library --lib
cargo test --locked --offline -j 1 --manifest-path native/Cargo.toml -p liteplayer-runtime --lib --features diagnostics --no-run --message-format=json
cargo test --locked --offline -j 1 --manifest-path native/Cargo.toml -p liteplayer-app --features rcg07-tests --lib -- --test-threads=1
# Copy the runtime test executable identified in compiler-artifact JSON, then:
python3 tests/qualification/run_headless_authority.py --binary reports/rust_core/nui02d1_1/patched-runtime-tests
python3 tests/qualification/run_queue_scalability_checks.py --binary reports/rust_core/nui02d1_1/patched-runtime-tests --out /absolute/fresh-runtime-result
python3 tests/qualification/root_authority/matrix.py --binary reports/rust_core/nui02d1_1/patched-library-tests --evidence reports/rust_core/nui02d1_1 --variant patched
```

В новом evidence directory сначала извлечь `baseline.tar.gz` в `baseline/`, скопировать `initial-hashes.json`, проверить все hashes. `prepare_baseline.py --evidence NEW_EVIDENCE` добавляет только historical test instrumentation, требует fresh copy. Build historical library test с `NUI_D1_1_BASELINE=1 cargo test --manifest-path NEW_EVIDENCE/baseline/native/Cargo.toml --locked --offline -j 1 -p liteplayer-library --lib --no-run --message-format=json --target-dir NEW_EVIDENCE/target-historical`; извлечь executable из compiler-artifact и выполнить matrix.py с variant baseline. Не устанавливать этот env на patched production test.

`prepare_probes.py --evidence NEW_EVIDENCE` создаёт **новые** perf-before/perf-after/native-probes из snapshot, overlay текущего fix только на after/native и ставит owned observation modules. Для независимости Cargo cache использовать `--target-dir NEW_EVIDENCE/target-before`, `target-after`, `target-previous` соответственно:

```bash
cargo build --release --locked --offline -j 1 --manifest-path NEW_EVIDENCE/perf-before/native/Cargo.toml -p liteplayer-library --example root_authority_perf --target-dir NEW_EVIDENCE/target-before
cargo build --release --locked --offline -j 1 --manifest-path NEW_EVIDENCE/perf-after/native/Cargo.toml -p liteplayer-library --example root_authority_perf --target-dir NEW_EVIDENCE/target-after
cargo build --release --locked --offline -j 1 --manifest-path NEW_EVIDENCE/native-probes/native/Cargo.toml -p liteplayer-runtime --example root_authority_previous --target-dir NEW_EVIDENCE/target-previous
# Copy the three executables to perf-before-binary, perf-after-binary, previous-binary.
python3 tests/qualification/root_authority/run_performance.py --evidence NEW_EVIDENCE
python3 tests/qualification/root_authority/summarize.py --evidence NEW_EVIDENCE
```

`run_performance.py` использует сохранённые D1 fixture bytes и D0 previous corpus; их SHA и generator recipes сохранены в исходных evidence, copy hashes — в performance-fixtures.json. Native probes запускаются существующим private PipeWire runner, не на desktop output. Для полного summary также скопировать canonical 68-case results в NEW_EVIDENCE/native-pcm и app/runtime/library logs. Build logs и execution JSON сохраняют фактические argv, binary hashes и FS paths этого run.

Нет необходимости повторно создавать 100k corpus, монтировать FS, менять user partitions или запускать D1 cold-source experiments. rustfmt/rustup на host отсутствуют; source compiler/tests и whitespace patch checks выполнены имеющимся toolchain.

## 26. Final Gate Status

```text
NUI_D1_1_ROOT_IDENTITY:      PASS
NUI_D1_1_RACE_REGRESSION:    PASS
NUI_D1_1_EXISTING_SECURITY:  PASS
NUI_D1_1_RESOURCE_LIFETIME:  PASS
NUI_D1_1_NATIVE_REGRESSION:  PASS
NUI_D1_1_PRESERVATION:       PASS
NUI_D1_1_OVERALL:           PASS
```

Root identity PASS подтверждён actual opened-root mismatch и same-FD traversal; race PASS — before/after deterministic evidence на обеих FS; existing-security/resource PASS — неизменённые guards, typed failures и cleanup; native PASS — 68 PCM + релевантные regressions; preservation PASS — точная scoped delta и исходные dirty files. Полный machine result — `final-status.json`.

Утверждение ограничено NUI-02D1.1. Никакой cold-source/lease migration, нового root-wide grant, изменения MAX_QUEUE, native state machine, Previous/Undo, remote policy или PCM oracle не выполнено.
