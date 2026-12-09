# PERF0-COLLECTOR-DIAG1 — STOP-7 Process Lifecycle Diagnosis

Дата: 2026-10-27 (Asia/Almaty). Только анализ retained evidence из
`perf/results/perf0-r1-attempt4`. Новые workload/benchmark runs не запускались.
Product code, collector, contract и исходные evidence не изменялись.

## Вывод

**E — measurement orchestration/collector lifecycle bug.** PID 18285 —
корневой backend worker измерения, а не short-lived descendant LitePlayer.
Runner допускает гонку между проверкой живого процесса и чтением его метрик
при штатном завершении worker после публикации результата.
STOP-7 корректно сохранил неполные измерения как INVALID; его ослаблять нельзя.

Сканирование завершилось корректно по retained probe. Набор признаков последнего
снимка соответствует завершению/зомби корневого worker. Точный state `Z`, момент
exit и raw wait status не сохранены; это ограничивает детализацию, но не меняет
доказанную роль PID и обнаруженную гонку.

## Identity и lifecycle PID 18285

Источник: `liteplayer/rescan/ed09626375a041cda685e60f740b3ea6.json`.
Run timestamp: `2026-10-27 02:40:55.301705 +05:00`.
Сценарий: DS-1000, WARM_OS, ISOLATED, rescan, changed=1.

| Поле | Retained evidence |
|---|---|
| PID | 18285 |
| PPID | 17270 в обоих снимках |
| Relation | `tree.root_pid == 18285`; descendants в обоих снимках отсутствуют |
| Parent | 17270 — root collector_self_check в environment.json; связь с runner подтверждается его Popen и совпадением исходников |
| Executable | Запрошенный при launch: `<repo>/.venv/bin/python` |
| Command | Этот Python + `<repo>/scripts/perf/backend_worker.py` + `<repo>/perf/results/perf0-r1-attempt4/logs/ed09626375a041cda685e60f740b3ea6/config.json` |
| Ограничение executable/cmdline | `/proc/18285/exe` и `/proc/18285/cmdline` не сохранены; выше launch command, а не независимая proc-attestation |
| starttime | 259627, raw `/proc/stat` clock ticks; одинаков в обоих снимках |
| pre_spawn_ns | 2596275831388 |
| T0 | 2596276037686, CLOCK_MONOTONIC ns |
| First observation | Начало snapshot 2596276043326; последующий system snapshot 2596286042423 |
| Last observation | Начало snapshot 2597289986187; проверка identity после чтения метрик прошла до system snapshot 2597300250602 |
| Sample interval | 1.013942861 s |
| Exit/disappearance | Адресное пространство уже недоступно при последнем metric read; `/proc/stat` ещё читается с прежним starttime. Полное исчезновение PID и точное время exit не записаны |

В первом снимке все метрики доступны: PSS=5,539,840 B, RSS=11,026,432 B,
FD=3, CPU=0.00 s. В последнем: CPU=0.56 s, Threads=1, FD=0,
VmRSS/VmSize/VmHWM отсутствуют в прочитанном status,
`smaps_rollup` возвращает **ESRCH (errno 3, No such process)**.
IO и context-switch counters ещё читаются. Memory totals остаются `null`.
Ошибки identity changed/unavailable отсутствуют, `new_identities=[]`,
`exited_identities=[]`: это не доказательство живого процесса — state collector
не сохраняет, а identity может читаться при завершении процесса.

Probe и отдельный сохранённый probe.json совпадают по результату:
`DONE`, changed=1, unchanged=999, processed=1000, errors=0,
indexed_count=available_count=1000; initial import new=1000, errors=0.
`rescan_ms=158.673815`. stdout/stderr пусты. Timing остаётся диагностикой
INVALID run и не включается в VALID aggregate.

Raw returncode не записан. Однако в совпадающем runner `wait(timeout=12)`
добавил бы отдельный invalid reason при nonzero exit/timeout; таких причин нет.
Это поддерживает штатный exit=0 **по control flow**, а не заменяет raw wait
evidence. `DONE` сам по себе не считается доказательством clean exit.

## Почему E, а не A/B/C/D/F

- A не описывает этот PID: он корень workload tree. Он является subprocess
  harness, но не descendant измеряемого LitePlayer root.
- B не подтверждается: worker рассчитан на завершение после публикации DONE;
  неожиданного завершения/перезапуска root или ошибки workload не наблюдается.
- C (PID reuse) не наблюдается: starttime неизменен, post-read identity check
  успешен. Есть TOCTOU exit race, но evidence не указывает на подмену PID.
- D не поддерживается: retained errno — ESRCH, не permission denial;
  одновременно исчезли memory fields, FD=0, но stat/IO доступны.
- E подтверждается control flow: проверка `poll()` не атомарна с чтением
  `/proc`; terminal result читается после снимка и после проверки completeness.
  Нет terminal handshake, сохранённых state, wait status и final accounting.
- F применяется к точному state/времени exit и независимой exe/cmdline
  attestation. Evidence достаточно для основной классификации E.

Проверенный код: `scripts/perf/run_perf0.py:140–175`,
`perf/collectors.py:17–27,113–147`, `scripts/perf/backend_worker.py:65–72`.
Worker атомарно публикует probe и сразу доходит до конца программы.
Runner между снимками спит 1 s. Collector сохраняет pid/ppid/starttime/CPU,
но отбрасывает comm и state из stat. Он правильно оставляет memory `null`
и помечает snapshot incomplete. `tree_delta` правильно переносит эту
неполноту в STOP-7. Ошибка инфраструктуры — управление границей измерения
и недостаточная lifecycle observability, а не fail-closed решение STOP-7.

Текущий source digest полностью совпадает с retained provenance всех 31 runs:
`d3e71e9e2cba65f23831af8a3108fb838c915e0de446105e4de15cfd822cb7fe`.
Contract digest также совпадает:
`014c28713f17e7a8d08cfe122d16ec0379263a546705cdee0bb400f707fda9b9`.
Поэтому анализ текущего control flow применим к этим runs.

## Предыдущие VALID runs в разрешённом каталоге

| Сценарий | VALID runs | Snapshots | Deltas | Наблюдаемые descendants | Incomplete snapshots/deltas |
|---|---:|---:|---:|---:|---:|
| startup | 20 | 207 | 187 | 0 | 0 / 0 |
| search | 1 | 24 | 23 | 0 | 0 / 0 |
| scan | 5 | 10 | 5 | 0 | 0 / 0 |
| rescan changed=1 | 2 | 3 | 1 | 0 | 0 / 0 |

Итого 28 VALID runs, 244 snapshots, 216 deltas. Все сохраняют только root,
без наблюдаемого изменения identity. Два WARMUP также не содержат descendants.
Аналогичных **наблюдаемых** short-lived children нет. Sampling не доказывает
отсутствия процессов, целиком проживших между снимками.

Предыдущие rescan:
`a04db8551450494a878d4651f993e76c` (PID 18279, один snapshot,
164.059550 ms) и `782eb31dee1e49109fea2347bdc46c0a` (PID 18282,
два snapshots, 162.379992 ms). Один snapshot означает отсутствие CPU/IO
delta, а не нулевую работу. У первого sampled peak PSS=5,527,552 B —
только раннее наблюдение; это не память всего rescan и не lifetime peak.

## Минимальная предлагаемая measurement-infrastructure correction

Исправление здесь **не применялось**: задача ограничена существующим evidence
и требует предложения. Переставить чтение DONE перед snapshot или повторить
poll недостаточно: это не закрывает гонку и оставляет неучтённый хвост работы.

1. Сохранить lifecycle evidence: identity `(pid,starttime)`, relation, comm,
   proc state до/после metric read, requested и observed exe/cmdline, временные
   границы чтения, errno, terminal probe, wait status/signal и cleanup actions.
   Ошибки exe/cmdline также сохранять явно. Не использовать PID без starttime.
2. Для backend measurement worker добавить terminal handshake в scripts/perf,
   вне timed scanner call: после завершения/проверки результата объявить
   readiness и оставаться живым до ACK collector. Collector снимает полный
   финальный live tree с неизменной identity, фиксирует границу workload,
   затем разрешает выход и сохраняет фактический wait status. Никакого
   изменения scanner/rescan behavior и никаких sleep внутри timed участка.
   Handshake timeout, missing live PSS, crash, signal, identity mismatch,
   неожиданный descendant или неподтверждённый exit остаются INVALID.
3. Разделить `clean_observed_exit` и `accounting_complete`: clean exit требует
   подтверждённой identity и terminal wait evidence; он **не означает**, что
   ресурсы процесса учтены. Отдельно фиксировать lost/unaccounted identities.
   Для чужих descendants, которых runner не может wait/reap, одной ENOENT,
   ESRCH или pidfd readiness недостаточно для объявления clean exit.
4. Закрыть accounting разрешённым контрактом механизмом. Предпочтительно
   отдельный cgroup для workload, membership до первого выполнения worker,
   без harness/посторонних jobs; CPU/IO initial/final counters после drain
   descendants, проверка отсутствия escape и сравнение с proc accounting.
   Финальный cgroup capture — до удаления cgroup. Если cgroup недоступен или
   counters/membership невалидны, fail closed; альтернатива — действительно
   доказанный no-child workload, а не отсутствие children в snapshots.
5. Cgroup accounting не восстанавливает PSS/USS/private/shared/context-switch
   counters исчезнувшего процесса. Для обязательных per-process полей нужны
   live terminal capture/другой контрактно допустимый источник. Если sampling
   missed child и его обязательные ресурсы не восстановлены, STOP-7 остаётся;
   ни нулей, ни подстановки cgroup memory вместо PSS. Отдельно маркировать
   workload window, handshake/shutdown и их accounting, не смешивать ожидание
   ACK с workload CPU denominator или steady memory.

Такой handshake устраняет именно наблюдённый race штатного **root** exit.
Он не решает произвольный short-lived-child accounting сам по себе.
Frozen contract явно считает root exit внутри окна invalid; корректная
явная граница terminal live capture/последующего exit должна быть описана
measurement amendment с новой identity, если меняет frozen semantics.
Старый INVALID ретроспективно не исправляется.

Проверка будущего исправления: управляемые lifecycle cases — normal terminal
exit, exit во время чтения, nonzero exit, PID identity mismatch, permission
failure у живого процесса, исчезнувший child с недостающими counters,
cgroup failure/mismatch. Убедиться, что missing PSS остаётся null и закрывает
gate. Затем воспроизвести **только DS-1000 / rescan / changed=1 / WARM_OS /
ISOLATED**, с прежним `<5%` host preflight, в новом каталоге evidence.
Первый одиночный diagnostic replay не заменяет 10 независимых runs.
Полный suite автоматически не запускать.

## Пригодность evidence и resume

Product behavior incorrect: **NO по наблюдаемому rescan** — counts и результат
корректны; это не утверждение о продукте вне измеренного сценария.
Collector behavior incorrect: **YES**, lifecycle orchestration/evidence gap;
само решение INVALID/STOP-7 корректно.

Existing VALID evidence remains usable: **PARTIAL**. Старые VALID observations
сохраняют свои значения, provenance и статус. Startup/search/scan timing и два
rescan timing не опровергнуты этим race. Это не сертифицированный baseline:
нет независимого short-lived-child cross-check, terminal resource coverage
не доказана; rescan с одним snapshot вообще не имеет CPU/IO window.
Новые source/contract identities не смешивать автоматически со старыми:
сначала проверка сопоставимости amendment, иначе отдельные strata.

Can PERF0.3-R1 resume from the failed scenario: **NO сейчас**. Сначала
measurement correction и только affected scenario replay. После успешного
replay и проверки accounting/comparability можно продолжить с failed
scenario, сохранив предыдущие данные; повтор всего baseline не следует
из данного диагноза. Новое окно запуска требует нового preflight.

## Проверка сохранности

156 исходных файлов evidence. Inventory SHA-256:
`f9e4ff47644537067b7c7c7d4cd7980d6724720271b2c69a9f8f91d00c2359ae`.
Алгоритм: сортировка Path по всем файлам каталога; для каждого добавить в
SHA-256 UTF-8 relative path, байт NUL и binary SHA-256 содержимого файла.
Диагностический отчёт находится вне каталога evidence.

INVALID JSON SHA-256:
`c29b6ba0898b5666c01aff30f805b429cdc44225c825e0026d29b0761a13506c`.
