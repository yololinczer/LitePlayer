# PERF0-STARTUP-CHILD-FIX1-R1

2026-10-27, Asia/Almaty. **STOP — host preflight, qualification INCOMPLETE.**
Новых matched A/B pairs: **0**. Завершённого A/B verdict о пригодности lazy
ledger нет. Это не product finding и не основание изменять instrumentation.

## Provenance и сохранение strata

Contract: `a00dedcf736ead0248e623a47e4aa5699391a20c32a934a9e8e7ac20e558a324`.
Actual source, совпадает до/после attempt: `da8947b3d75d7aeb43fce45aebb2b50c1ba84d6550d8dbe203c9bcd38246a0de`.
Старые 10 lazy DS-1000 pairs имеют source
`83ebf720b472280aa05bb0fb1cff1aa6ca2cc999b67ca6bf721aec9e291b45df`.
После них в предыдущем FIX1 менялись `perf/spawn.py`, `perf/cgroup.py`,
`scripts/perf/run_perf0.py`. Это подтверждено content hashes source-at-lazy,
не именем каталога. Оба instrumentation файла и контракт совпадают, но полной
source compatibility нет: старые 10 пар **не включены** в новую серию.
Для нового homogeneous stratum `ab-new-source` зафиксирован target 30/30.

В этом R1 не менялся ни один measurement/production source file. Использованы
существующие `timing_control`, `compare_pairs`, `runner.execute`, preflight и
original private-profile / alternating procedure. Отдельный execution driver
только вызывает их и применяет требуемые пользователем sequential gates.
Его копия `.source` не входит в production/measurement source tree. Исходный
A/B launcher автоматически проходил оба datasets; R1 orchestration разрешает
DS-50000 только после завершённого DS-1000 PASS, как требует этот task.

Frozen acceptance оставлен: absolute median delta <=5%, весь paired-bootstrap
95% interval внутри [-5%,+5%], обе CV <=20%, n=30, 10000 resamples, seed 1701.
Estimator — существующий ratio of medians с совместным resampling pair indices;
поддерживающий median paired difference не заменяет frozen estimator. Alternation
OFF→ON / ON→OFF не менялась. Interim median не анализировалась как early stop.
Ни sample target, ни CPU allowance, cgroup/memory semantics, source-bound contract,
ни preflight limit не менялись. Никакого correction factor или startup optimization.

## Host preflights и выполненная работа

| Stage | Five-second machine busy | Result |
|---|---:|---|
| Fresh initial resume preflight | 4.4249254226% | PASS, <5% |
| Before DS-1000 first pair, repetition 0 | 5.4031587697% | STOP, >=5% |

После initial PASS проверен DS-1000 corpus, выполнены один prepare WARMUP и
по одному startup prime OFF/ON исходной методикой. Primes не являются matched
pairs и не включаются в n. Перед первой counted pair обязательный preflight
отказал; **ни один её arm не запускался**. После отказа не было retry-until-pass,
повторного preflight, DS-50000 qualification, certification diagnostic или R2
collection. Пользовательские процессы не завершались. Автоматического redesign
observability не было.

## Qualification result

| Dataset / current source stratum | n | OFF median | ON median | Δ ms / % | Paired 95% CI | OFF/ON variance | OFF/ON CV | p95 | Verdict |
|---|---:|---|---|---|---|---|---|---|---|
| Lazy DS-1000 | 0/30 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | INCONCLUSIVE: host STOP before pair 0 |
| Lazy DS-50000 | 0/30 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | NOT RUN |

Для n=0 статистика не вычислялась. Старые 10 pairs и warmup clocks не подставлялись.
Certification instrumentation: **INCOMPLETE**, не design FAIL. Final lazy candidate
остаётся CURRENT CANDIDATE / NOT QUALIFIED. Global audit остаётся REJECTED;
eager controlled — REJECTED DS-1000 / INCOMPLETE DS-50000 по сохранённым данным.
A/B controls имеют diagnostic_only=true, resource_certification=false. Они не
объявлены resource-valid PERF0 baseline samples.

## Functional checks и preservation

Перед measurement: **146 PERF0 tests PASS**, включая expected ldconfig,
nonzero/signal/missing reap, source/parent/argv mismatch, escape, unknown child,
unknown extra alongside expected, native hidden CPU negative, final drain и
vanished-child PSS UNKNOWN. Реализация после этого не менялась.

Hash verification: **346 source files и 3087 исторических evidence files**
неизменны. Сохранились все old 66 timings, historical INVALID run и UNKNOWN
identity PID 37152, previous JSON/aggregates. Old 66 timing evidence USABLE
только в исходных strata, resource certification incomplete. Подтверждены
1003 DS-1000 и 50003 DS-50000 content hashes, расхождений нет. Финально
не осталось dedicated perf0 cgroups. Эти проверки — read-only, не новые
startup/A/B samples.

Functional expected-child policy: **PASS**.
Unknown-child fail-closed: **PASS**.
DS-50000 certification diagnostic: **NOT RUN**.
PERF0-STARTUP-CHILD-FIX1: **STOP**.
Can PERF0.3-R2 resume: **NO**.

Файлы текущего attempt:
`perf/results/perf0-startup-child-fix1-r1/required-output.json`, `summary.json`,
`compatibility.json`, `source-identity.json`, `verification.json`, `tests.txt`,
`console.txt`, raw preflights, setup/prime evidence и `execution-driver.source`.
Предыдущие evidence не изменялись. FIX1 success criterion пока не выполнен;
completed A/B не дал основания пересматривать frozen instrumentation.
