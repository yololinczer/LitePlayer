# PERF0-CGROUP-FIX2 — Independent Workload Accounting Cross-Check

Current status update (2026-10-27): [FIX2A](perf0-cgroup-fix2a.md) establishes the
write-accounting semantics, amends the contract and passes both real diagnostics.
FIX2 is now COMPLETE under that new contract; PERF0.3-R1 may resume. The report
and INVALID diagnostic below retain their original FIX2-contract verdict.

2026-10-27, Asia/Almaty. Measurement infrastructure only; не PERF1.

## Executive verdict

**PARTIAL — STOP. FIX2 не закрыт; PERF0.3-R1 не возобновлять.**

Dedicated cgroup, membership-before-work, terminal FIX1, live PSS, synthetic
short-lived-child detection, CPU cross-check и final drain работают. Однако
единственный реальный DS-1000 rescan оказался **INVALID / STOP-7** из-за
несовместимых write-byte counters. Допуск после результата не менялся.
Успешные synthetic tests не заменяют реальный diagnostic PASS.

83 targeted tests PASS; failures=0, errors=0, skipped=0, warnings=0.
Full baseline suite, startup batch, 50k matrix, soak и competitors не запускались.
Product code, scanner, datasets, metadata, queue, audio и UI не изменялись.
Изменения ограничены `perf/`, `scripts/perf/`, `tests/test_perf0_*`, `docs/perf/`.

## Capability

Unified cgroup v2, writable delegated empty parent:

```text
/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice
available/enabled: cpu io memory pids
```

Общая populated Chromium/application cgroup не используется для workload totals.
Включение недоступного required controller не симулируется: setup failure
даёт STOP-7 без запуска workload и без fallback на /proc-only.

Для diagnostic создана отдельная группа:

```text
/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/perf0-4ddf2a1fc48e47f3b13d71552e9ec812
worker PID: 28165
worker starttime: 485004
```

Raw evidence содержит creation UTC timestamp и monotonic timestamp, parent,
inode, actual controller lists, PID/starttime, observed membership и каждое
initial/final чтение. Начальные procs=[], pids.current=0, CPU counters=0,
io.stat пуст (kernel sparse device set), memory.current=0, memory.peak=0.
После wait procs=[], pids.current=0, populated=0. Cleanup успешен; error/errno
сохранены как null. После validation workload cgroups не осталось.

## Design

- `perf/cgroup.py`: создание, raw counters, identity, membership, paired reads,
  frozen cross-check, drain и evidence-first cleanup.
- `scripts/perf/cgroup_gate.py`: pipe barrier перед exec оригинального worker.
- `scripts/perf/run_perf0.py`: dedicated cgroup для каждого worker, включая
  prepare и GUI; cgroup failure участвует в INVALID и accounting_complete.
- `perf/qt_probe.py`: GUI finish использует тот же terminal protocol, что FIX1
  backend; прежняя 750 ms задержка заменена READY/live capture/ACK.
- `scripts/perf/validate_cgroup_fix2.py`: targeted tests → fresh preflight →
  один rescan → только при VALID один scan; без suite и автоматических retries.

Сохраняются три разные границы:

1. `raw_probe.workload_window`: только timed scanner call.
2. gate release → terminal READY → final paired live capture → ACK/receipt:
   imports, private-copy preparation, первоначальный import rescan, assertions
   и terminal ожидание могут входить в aggregate counters.
3. ACK → worker shutdown → wait → `after_wait`: отдельный tail и final counters.

Aggregate cgroup CPU/IO не называется scanner-only. Разность final/live и
последующих after-wait counters доступна из raw snapshots, но не является
точным CPU только ACK: cgroup и /proc читаются последовательно.

## Membership boundary

Worker wrapper сначала сообщает readiness по отдельному pipe и блокируется.
Runner переносит именно этот PID в fresh cgroup, проверяет starttime до/после
чтения `/proc/<pid>/cgroup`, точный cgroup path, cgroup.procs и initial counters.
После полного baseline /proc snapshot и cgroup brackets отправляется release.
Только затем exec разрешает imports и работу оригинального worker.

Для diagnostic:

```text
release / T0:          4850075742191 ns
scanner start:        4850841022727 ns
scanner end:          4850932165986 ns
TERMINAL_READY:       4850938015542 ns
ACK:                  4851109094732 ns
worker received ACK:  4851109196303 ns
wait observed:        4851124460616 ns
```

Membership evidence и baseline предшествуют release. Барьер использует pipe,
а не sleep. Для startup новый T0 — release перед exec; gate setup duration
записывается отдельно. Старый Popen-return T0 остаётся старой стратой evidence.

## CPU accounting

Сохраняются все фактически предоставленные `cpu.stat` fields, в том числе
usage/user/system, nr_periods/nr_throttled/throttled_usec и host extensions.
Нет реконструкции отсутствующих fields.

Каждый /proc sample заключён между двумя cgroup reads. Frozen comparison:

```text
lower = max(0, final.cg_before - initial.cg_after)
upper = final.cg_after - initial.cg_before
accepted /proc delta: [lower - 2/CLK_TCK, upper + 2/CLK_TCK]
```

`utime` и `stime` отдельно дискретны: ошибка разности каждого поля между двумя
границами меньше одного tick. На этом хосте CLK_TCK=100, allowance=0.020 s.
Дополнительного процентного допуска нет; scheduling/read jitter представлен
фактическими brackets. Counter regression всегда INVALID.

Diagnostic: /proc root CPU delta **0.570000 s**, cgroup interval
**[0.568066, 0.568066] s** → **CPU PASS**.
Final after-wait cgroup usage=0.582362 s, user=0.421330 s,
system=0.161031 s; это полный workload lifecycle, не scanner-only CPU.

## IO accounting

Raw `io.stat` хранится по устройствам со всеми фактическими полями, включая
rbytes/wbytes/rios/wios. Для совместимости сравниваются только /proc
`read_bytes/write_bytes`; `rchar/wchar` остаются отдельными syscall counters.
Stacked device topology без явного adapter отвергается, а не складывается
повторно. Пустой корректно прочитанный io.stat — sparse zero-activity set;
ошибка чтения/парсинга не становится нулём.

Frozen byte allowance=**0**, используются те же реальные read brackets.
Это строгая проверка совместимости accounting boundaries, а не утверждение,
что любые buffered/compressed filesystem counters должны быть равны.

No-child calibration выполнила известную CPU-нагрузку и четыре синхронных
1 MiB reads disposable prewritten file. Запрошено 4 MiB, фактически учтено
**3,145,728 physical read bytes** обеими системами; writes=0. CPU /proc=0.200000 s,
cgroup=0.200787 s. Calibration PASS. Не предполагается, что каждый requested
byte обязан вызвать block IO. Direct IO/NOCOW относятся только к scratch test;
scanner и dataset не менялись. Предварительная разработческая проверка с
синхронными writes обнаружила filesystem metadata overhead; она не послужила
основанием для добавления tolerance. Положительный calibration case проверяет
ненулевые reads; write mismatches отдельно покрыты fault tests и диагностикой.

В реальном rescan устройство **8:0**:

| Counter | /proc baseline-to-live delta | Cgroup bracket interval | Verdict |
|---|---:|---:|---|
| read bytes | 1,363,968 | [1,363,968; 1,363,968] | PASS |
| write bytes | 3,764,224 | [1,019,904; 1,019,904] | **FAIL** |

Cgroup final live и after-wait counters одинаковы: rbytes=1,363,968,
wbytes=1,019,904, rios=333, wios=125. Разница writes **2,744,320 bytes** не
исчезла в shutdown boundary. Run корректно получил STOP-7.

Environment фиксирует `/home` на btrfs с `compress=zstd:1`. Buffered writeback,
compression и различия attribution — возможные объяснения, **точная причина
этим запуском не доказана**. Нельзя объявлять остаток child IO, приравнивать
logical dirty bytes к physical writes или подбирать разрешённую разницу по
этому результату. Нужна доказанная accounting model для этой workload/filesystem
перед новым IO PASS; это фактический STOP blocker, не product regression.

## Short-lived child proof

Synthetic root сигнализирует READY, runner снимает baseline и разрешает fork.
Child выполняет CPU работу и известные block reads; root делает wait и сообщает
DONE. Только после DONE runner снимает второй /proc snapshot. Таким образом,
child гарантированно reaped между двумя snapshots, без polling/sleep догадок.

Final proof (`short-lived-child.json`):

```text
root /proc CPU delta:    0.000000 s (это root, не child CPU)
cgroup CPU delta:        0.220343 s
frozen uncertainty:      0.020000 s
cgroup physical reads:   3,145,728 bytes
observed child PID:      absent from both /proc snapshots
pids.peak:               1 before child → 2 after child
pids.current:            1 at both live boundaries → 0 after root exit
```

Unexplained aggregate CPU вызывает **ожидаемый INVALID/STOP-7** synthetic run;
тест PASS именно потому, что collector обнаружил пропущенный workload.
Дополнительный lifecycle witness — сохранённый pids.peak, когда host его даёт.
Pids counters считают tasks, включая threads; peak не является per-process log.

На этом Linux reaped-child IO также попал в root `/proc/io`. Это aggregate
root evidence после wait, а не индивидуальное измерение child. Individual child
CPU, IO, PSS и context switches в proof явно **null/unknown**, не zero.

## Memory limitations

`/proc/smaps_rollup` остаётся authoritative для PSS/RSS/USS/private/shared/
Swap/SwapPss. Cgroup memory.current/peak — только supplementary aggregate.
Они не подставляются вместо отсутствующего PSS. Live diagnostic PSS=34,483,200
bytes, USS=30,461,952 bytes; это root post-workload observation, не stable RAM
и не lifetime peak.

Исчезнувший child не имеет восстановленных PSS/USS/shared/context switches.
Успешный aggregate cross-check не доказывает полноту per-child memory и не
отменяет остальные исходные certification gates.

## Fail-closed behavior

Создание/controller setup, initial/final reads, malformed evidence, PID/starttime
и cgroup inode mismatch, missing membership, observed escape, unexpected member,
regressions, CPU/IO contradiction и cleanup failures дают INVALID/STOP-7.
Нет fallback на старый режим. Gate failure не запускает measured code.

Оставшийся после root exit member фиксируется до residual kill. Перед forced
process-group termination также сохраняются raw counters, membership и wait
state. `after_wait` counters/drain/wait status записываются на диск перед
cgroup.kill/rmdir. Cleanup metadata сохраняет attempted/success, UTC timestamp,
monotonic boundaries, error/errno; failure не удаляет предыдущие snapshots.

ACK подтверждает состоявшийся полный live /proc capture, а не успех CPU/IO
cross-check. Поэтому diagnostic получил корректный ACK и returncode=0, но
`terminal_worker.accounting_complete=false` и `workload_cgroup.accounting_complete=false`
из-за IO failure. Clean exit и resource validity остаются разными утверждениями.

## Contract amendment

Контракт дополнен разделом CGROUP-FIX2 **до diagnostic**. Он описывает barrier,
изменённый startup T0, GUI terminal boundary, frozen CPU/IO policy и ограничения.
Старые raw evidence не переписывались и не объединяются автоматически.

```text
Previous FIX1 contract:
7fa9e8a4b29bb67c7396c1080e7a2d7c08e01df90bfc79128e2fe0bfcda2a939
New contract identity:
ce9596982fff7ef062b6c5befeb8439c8376f59f970239370d3f903e17c0f036
Validated source identity:
443b372dad5a18e5138d260fd6254e88c5e7e07baf0640d86d39677b60c56e8c
Git HEAD (dirty checkout, content hash authoritative):
ef51859b9ea89ee9b640cab4ce2a7d775da57f73
```

## Tests

Final targeted run: **83 passed in 33.15 s**, failures=0, errors=0, skipped=0,
warnings=0. Это все `tests/test_perf0_*.py`, а не full product suite.
Новый cgroup module покрыт 30 cases; сохранены FIX1 и прежние PERF0 проверки.
Последовательность driver запрещает diagnostic до PASS и проверяет, что source
identity не менялась во время тестов.

| Required case | Coverage/result |
|---|---|
| 1. normal root, no child | real CPU/nonzero IO calibration + terminal normal: PASS |
| 2. child entirely between samples | pipe boundaries, wait before final sample: detected, PASS |
| 3. long-lived child | real cgroup + /proc unexpected member: INVALID as expected |
| 4. child survives root | real fork survivor, persisted evidence before kill: INVALID as expected |
| 5. membership failure | gate stays closed; worker side effect absent: PASS |
| 6. creation failure | no workload/no proc-only fallback: PASS |
| 7. unavailable/controller setup failure | fail closed: PASS |
| 8. CPU mismatch | frozen comparison invalidates: PASS |
| 9. IO read/write mismatch | each byte mismatch invalidates: PASS |
| 10. counter regression | CPU, IO and /proc faults: PASS |
| 11. final read failure | retained malformed/incomplete final state: PASS |
| 12. non-empty final cgroup | survivor is retained in evidence: PASS |
| 13. cleanup failure | errno=16 persisted; INVALID: PASS |
| 14. unobserved child aggregate work | CPU + block IO + peak task witness: PASS |
| 15. root exit before terminal capture | FIX1 early exit/read disappearance cases: PASS |

Development failures were corrected in test synchronization/phase placement,
without widening accounting tolerance. Earlier development logs/JUnit remain;
`junit-final.xml` and `tests-final.log` identify the final green run. Synthetic
calibration/proof JSON are diagnostic artifacts, not certification samples.

## Diagnostic rescan

Fresh host preflight: **2.059800664% busy <5%**, no preflight problems.
Exactly one DS-1000 rescan, changed=1, WARM_OS, ISOLATED, diagnostic_only=true.
Private library import/mutation; all shared manifest hashes verified outside
workload timing, and unchanged afterward.

```text
run_id:                 4ddf2a1fc48e47f3b13d71552e9ec812
validity:               INVALID
reason:                 STOP-7: IO accounting contradiction; block attribution differs from /proc
scanner timing:         91.143259 ms (diagnostic observation only)
changed/unchanged:      1 / 999
terminal handshake:    PASS
final live PSS:         PASS
dedicated cgroup:       PASS
membership-before-work: PASS
CPU cross-check:        PASS
IO cross-check:         FAIL
final drain:            PASS
cleanup:                PASS
returncode:             0
certification sample:   NO
```

## Diagnostic scan

**NOT RUN**: conditional validation phase 3 requires VALID rescan. Для требуемого
binary output поле scan имеет INVALID (not executed / no valid evidence), а не
сфабрикованный run. Ни scan result JSON, ни scan certification sample не создавались.

## Old evidence compatibility

Overall **PARTIAL**. Inventory 12 old result directories / 447 files до/после
validation совпадает; old raw evidence не изменялись.

| Scenario | Old timing usable | Old resource evidence usable | Rerun needed |
|---|---|---|---|
| startup | YES, original contract/T0 stratum; new release T0 cannot be pooled | PARTIAL observed snapshots only; no new terminal/cgroup proof | YES for new-contract resource/startup series |
| search | YES, original timing observations; no automatic cross-contract pooling | PARTIAL observed snapshots; no lifetime/drain proof | YES for new-contract resource evidence |
| scan | YES, original scanner timing stratum | PARTIAL observed samples; lacks protected terminal/cgroup proof | YES, conditional scan diagnostic still pending, then required resources |
| rescan FIX1 | YES, original FIX1 timing/correctness observations retained | PARTIAL: protected final live root PSS remains usable; no independent cgroup/lifetime proof | YES for FIX2 resources; new diagnostic is INVALID |

Ни один old sample не повышается автоматически до нового resource contract.
Нужда в новых resources не аннулирует исходные timing observations.

## Remaining limitations

- Реальный write accounting на текущем btrfs не прошёл frozen compatibility
  check. Нельзя закрыть FIX2 только по read calibration и CPU proof.
- CPU uncertainty ограничена tick resolution/read brackets. Нагрузка меньше
  этой величины может не дать CPU contradiction; отсутствие contradiction не
  доказывает отсутствие child. Сохраняется supplementary pids.peak, если доступен.
- Cgroup containment наследуется при fork/exec. Это cooperative harness, не
  защита от malicious worker, который сам мигрирует и исчезает между проверками.
  Наблюдаемый escape fail closed; наблюдение не является непрерывным event log.
- Не восстанавливаются vanished per-process memory/context switches; aggregate
  task peak также не различает threads и processes.
- Stacked IO требует explicit topology adapter; такие hosts сейчас fail closed.
- GUI terminal/cgroup path проверен targeted tests на tiny fixture, но новые
  реальные startup/search серии в этом FIX2 не запускались.
- A/B instrumentation, остальные sample counts, native provenance, ручные
  Gate A/B и другие исходные certification требования остаются отдельными.

## Resume decision

**Can PERF0.3-R1 resume: NO.**

IO diagnostic FAIL и отсутствие условного scan PASS не позволяют выполнить
success criterion. Следующий разрешённый технический шаг — исследовать
фактический write accounting STOP и доказать совместимые IO semantics на этом
host без подгонки tolerance и без изменения scanner/product/dataset. До этого
не запускать baseline suite и не объявлять FIX2 COMPLETE.

Evidence:

- [Final verification](../../perf/results/perf0-cgroup-fix2-validation/verification.json)
- [Final tests](../../perf/results/perf0-cgroup-fix2-validation/junit-final.xml)
- [Test log](../../perf/results/perf0-cgroup-fix2-validation/tests-final.log)
- [No-child calibration](../../perf/results/perf0-cgroup-fix2-validation/calibration.json)
- [Short-lived child proof](../../perf/results/perf0-cgroup-fix2-validation/short-lived-child.json)
- [Diagnostic rescan](../../perf/results/perf0-cgroup-fix2-rescan/liteplayer/rescan/4ddf2a1fc48e47f3b13d71552e9ec812.json)
- [Diagnostic preflight](../../perf/results/perf0-cgroup-fix2-rescan/environment.json)
