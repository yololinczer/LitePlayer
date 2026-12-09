# PERF0-COLLECTOR-FIX1 — Terminal Worker Accounting Fix

2026-10-27, Asia/Almaty. Measurement-infrastructure correction, не PERF1.

```text
Root race fixed: YES
Terminal handshake: PASS
Final live memory capture: PASS
Raw exit status retained: YES
STOP-7 fail-closed behavior preserved: YES
Affected DS-1000 rescan diagnostic replay: VALID
Required affected-scenario independent runs: 10/10 VALID
Comparability with previous VALID runs: PARTIAL
Can PERF0.3-R1 resume: YES (baseline collection; not full certification)
```

## Что изменено

- `perf/terminal.py`: протокол PERF0-terminal-v1 и проверка terminal accounting.
  Worker атомарно публикует DONE/ERROR + TERMINAL_READY и ждёт ACK по отдельному
  stdin pipe с deadline. ACK связан с token и `(pid,starttime)`; receipt сохраняет
  фактическое получение ACK. EOF, неправильный ACK и timeout завершаются ошибкой.
- `scripts/perf/backend_worker.py`: handshake после прежнего timed scanner call
  и correctness assertions. Сохранены точные начало/конец workload window.
  Ни ACK wait, ни terminal publication не включены в `rescan_ms`.
- `scripts/perf/run_perf0.py`: фиксирует initial identity; после READY снимает
  отдельный полный live snapshot и проверяет identity continuity, live state,
  все обязательные CPU/IO/memory/FD/thread/context-switch поля, executable,
  cmdline и отсутствие наблюдаемых descendants. Ранее обнаруженная неполнота
  или регрессия counters также запрещает ACK. После ACK вызывает wait и
  сохраняет returncode, signal, timeout и cleanup actions.
- `perf/collectors.py`: сохраняет comm/state, post-read identity и границы
  snapshot; завершённый/зомби процесс не объявляется полным live snapshot.
  Независимое чтение exe/cmdline сохраняет ошибки, включая errno.
- `tests/test_perf0_terminal.py`: lifecycle fault injection с настоящими
  subprocesses и отдельная проверка реального scanner worker на маленьком
  функциональном corpus. Это не baseline evidence.

ACK отправляется только после complete final live capture. DONE не заменяет
wait status. Exit code 0 без требуемого capture остаётся INVALID/STOP-7:
`clean_observed_exit` не означает `accounting_complete`.

`accounting_complete` явно ограничен наблюдаемым деревом до final live capture.
Ресурсы после этой границы не восстановлены и не заполняются нулями.
Launch-to-final CPU/IO windows могут включать ожидание между READY и capture;
их нельзя представлять как CPU/IO только timed scanner call.
Final live memory не является steady RAM или lifetime peak.

Product code, scanner/rescan behavior, metadata, queue, audio engine, dataset
и `<5%` preflight не изменены. Полный benchmark suite не запускался.

## Контракт и provenance

В `perf0-benchmark-contract.md` добавлен COLLECTOR-FIX1 amendment: ожидаемый
root exit допускается только после final live capture и ACK, вне защищённой
границы наблюдения. Exit до ACK, missing PSS/USS/RSS/counters, identity mismatch,
read failure, unexpected descendant, nonzero/signal exit, forced cleanup и
timeout по-прежнему INVALID/STOP-7.

| Identity | SHA-256 |
|---|---|
| Старый contract | `014c28713f17e7a8d08cfe122d16ec0379263a546705cdee0bb400f707fda9b9` |
| Новый contract | `7fa9e8a4b29bb67c7396c1080e7a2d7c08e01df90bfc79128e2fe0bfcda2a939` |
| Новый source | `69299d7bc0711ed99b9e9f838cd06c8e8fd39a105948f932acc35efdf235bbce` |
| Неизменённый manifest | `da487c6699c7be45c361bd4bfac2433b6bd4a14fb512c7d8d5082b662866ee72` |

Агрегация уже разделяет source/contract/environment/diagnostic identities.
Проверено, что old rescan, новый diagnostic и новая measured серия дают три
раздельных timing strata. Автоматического объединения старых VALID нет.

## Проверки

**42 tests passed**: terminal lifecycle, collectors, runner и harness.
23 terminal tests покрывают все 10 требуемых категорий: normal handshake,
early exit до ACK, nonzero exit, signal termination, PID/starttime mismatch,
исчезновение между discovery и metric read, missing smaps_rollup,
permission/read failure, unexpected descendant и ACK timeout.
Дополнительно проверены shutdown timeout/cleanup, counter regression,
неправильный ACK и missing обязательные CPU/IO/USS/private поля.

Assertions проверяют `null` вместо вымышленных нулей, запрет ACK при неполноте,
INVALID/STOP-7 и случай clean OS exit без полного accounting. Реальный worker
подтверждает, что timed workload заканчивается до terminal-ready/ACK.

Команда проверки:

```text
.venv/bin/python -m pytest -q tests/test_perf0_terminal.py tests/test_perf0_collectors.py tests/test_perf0_runner.py tests/test_perf0_harness.py
```

Логи и JUnit: `perf/results/perf0-collector-fix1-validation/pytest.log`,
`perf/results/perf0-collector-fix1-validation/junit.xml`.

## Только affected scenario

Во всех replay: DS-1000, rescan, changed=1, WARM_OS, ISOLATED. Все файлы
manifest проверены до запуска; каждый worker использует новую приватную копию
и выполняет initial import до timed rescan. GUI/startup/scan сценарии не
запускались. Initial import внутри rescan остаётся штатной подготовкой worker.
Benchmark lock удерживался; tests не выполнялись одновременно с измерениями.

| Этап | Five-second machine busy | Результат |
|---|---:|---|
| Diagnostic preflight | 2.391232% | PASS |
| Один diagnostic replay | — | VALID, diagnostic_only=true |
| Первый measured preflight | 5.615551% | INVALID preflight, 0 measured runs |
| Новый measured attempt preflight | 2.044548% | PASS |
| Independent measured rescan | — | 10/10 VALID, diagnostic_only=false |

Отказ preflight сохранён в `perf/results/perf0-collector-fix1-rescan`.
Порог не менялся; новый attempt использует отдельный каталог. Никакие
пользовательские процессы не останавливались и настройки хоста не менялись.

Diagnostic run: `4a846bdeb1a54cc993960d58a13a2545`, PID 22499,
PPID 22431, starttime 364806, final state S до/после metric read.
Final PSS=34,543,616 B, RSS=45,506,560 B; missing={}, returncode=0,
signal=null, wait_timeout=false, cleanup_actions=[].
READY=3648926140686 ns, final snapshot=3649077163523 ns,
ACK=3649092646238 ns, ACK received=3649092739413 ns,
wait observed=3649108044394 ns. Точный exit timestamp не наблюдается и остаётся
null; wait observation — только верхняя граница.

Во всех 11 runs: original pid/starttime подтверждены, final live memory и
обязательные counters доступны, receipt=ACKNOWLEDGED, returncode=0,
наблюдаемых descendants нет, STOP-7 отсутствует. Final capture следует за
READY и предшествует ACK. Временные границы и identities проверены отдельно
по всем JSON после завершения серии.

Новая measured серия (10 независимых runs):

| rescan_ms statistic | Значение |
|---|---:|
| min | 91.436625 |
| median/p50 | 94.810467 |
| mean | 94.971477 |
| p90 | 97.198918 |
| p95 | 98.773597 |
| p99 | 100.033341 |
| population stddev | 2.499091 |
| CV | 2.631412% |

CV <20%; удвоение planned sample count не требуется. Эти значения не означают
PERF1 speedup относительно старой серии: продукт не менялся, identities и
measurement boundary различаются, контролируемое сравнение before/after
оптимизации не проводилось. Один diagnostic не включён в measured n=10.

## Вердикт по старым VALID evidence

| Сценарий | Вердикт |
|---|---|
| startup, 20 runs | **Separate stratum, usable** для прежних timing observations. Terminal fix не требует их немедленного повтора; прежние certification blockers сохраняются. |
| search, 1 run | **Separate stratum, usable** для прежних raw query timings; не объединять автоматически с новой identity. |
| scan, 5 runs | **Separate stratum** для timing; **rerun required для новых terminal-resource guarantees**. Старые snapshots не доказывают полный terminal capture. Scan здесь повторно не запускался. |
| rescan, 2 VALID runs | **Separate stratum** для timing; **rerun required для новых terminal-resource guarantees**. Выполнено 10 новых независимых affected rescan, старые 2 не засчитывались в эти 10. |

Старый INVALID `ed09626375a041cda685e60f740b3ea6` остаётся INVALID.
Все 156 файлов `perf/results/perf0-r1-attempt4` сохранили содержимое.
Inventory hash до/после:
`f9e4ff47644537067b7c7c7d4cd7980d6724720271b2c69a9f8f91d00c2359ae`.
Алгоритм inventory описан в DIAG1. Все dataset file hashes также перепроверены.

## Child accounting и возможность продолжения

Handshake исправляет root-worker race. Он не доказывает отсутствие children,
проживших целиком между samples. Выбран минимальный разрешённый FIX1 вариант:
no observed descendants + явная limitation + сохранённое требование cgroup
cross-check / demonstrated no-child workload перед certification.

Capability probe обнаружил writable текущую delegated cgroup и writable
parent, controllers cpu/io/memory/pids, пустой subtree_control. Независимая
cgroup integration **не реализована**, её невозможность не утверждается.
Текущая общая cgroup приложения содержит посторонние процессы и не является
workload accounting source. Ни её counters, ни cgroup memory не подставлялись
вместо отсутствующих ресурсов worker. Для следующего accounting этапа
предпочтителен отдельный workload cgroup с корректным membership до workload.

**PERF0.3-R1 может продолжить baseline collection** после закрытия этого
terminal STOP-7, сохраняя новые strata. Полная PERF0 certification остаётся
INCONCLUSIVE до независимого child-lifetime proof и остальных coverage/gates.
Полный suite автоматически не запускался и из результата FIX1 не следует.

## Evidence index

- Diagnostic: `perf/results/perf0-collector-fix1-diagnostic/liteplayer/rescan/4a846bdeb1a54cc993960d58a13a2545.json`.
- 10 measured runs: `perf/results/perf0-collector-fix1-rescan-attempt2/liteplayer/rescan/`.
- Сводка всех attempts и runs: `perf/results/perf0-collector-fix1-validation/replay-summary.json`.
- Сохранённые exact replay procedures: `replay-driver.txt`, `retry-measured-driver.txt` в том же validation каталоге.
- Изолированные aggregates: `affected-rescan-aggregates.json`.
- Итоговые проверки 11 JSON/source/contract/dataset/evidence: `verification.json`.
- Capability probe: `cgroup-capability.json`.
