# PERF0-STARTUP-CHILD-FIX1

2026-10-27, Asia/Almaty. **STOP — FIX не завершён; PERF0.3-R2 не возобновлён.**
Политика и функциональная проверка реализованы. Сертификационный допуск не
получен: A/B последнего кандидата прерван новым реальным preflight STOP,
**5.8959920503% CPU busy >=5%**, перед парой DS-1000 №11. После этого не было
нового startup measurement, DS-50000 certification diagnostic или сбора R2.

## Изменение инфраструктуры

`perf/spawn.py` задаёт frozen contract, `scripts/perf/spawn_ledger/` реализует
measurement-only controlled instrumentation; runner, cgroup collector и
terminal collector используют ledger и scoped root memory. Production code,
python-vlc, AudioEngine, scanner, queue, metadata, UI и datasets не изменялись.
Ни поиск libVLC, ни его естественная стоимость в TTI не оптимизировались.

Контракт требует измеренный root PID/starttime, три упорядоченных source frames
python-vlc find_lib → ctypes.util.find_library(vlc) → _findSoname_ldconfig(vlc),
точные frozen hashes util.py/vlc.py/subprocess.py, canonical ldconfig executable,
argv ровно ldconfig -p, успешный Popen exec, child PID/starttime/PPID, matching
cgroup при spawn и непосредственно перед reap, фактический wait status 0,
и final empty group. Это не разрешение по одному имени executable. Два
одинаковых expected helpers допустимы с отдельными identities и lifecycle.
Любой unmatched observed identity, неизвестный source/process API, неполный
ledger, nonzero/signal exit, пропавший reap, escape или недренированная группа
остаётся STOP-7. Изменение frozen dependency source останавливает запуск до
release worker с сохранением evidence и очисткой cgroup.

Последний кандидат не использует ptrace и global Python audit hook. Минимальный
sitecustomize пишет installation marker и устанавливает lazy wrappers;
подробная обвязка загружается при первом естественном process call. Временный
import wrapper снимается при естественной загрузке subprocess. Проверка
bootstrap сравнивает список imported modules с OFF: ранняя загрузка зависимостей
не добавлена. Instrumentation opt-in через environment измерительного runner;
обычный product startup её не загружает.

Wait4 выполняется вместо первоначального waitpid с теми же PID/flags, возвращая
Popen тот же PID/status. Дополнительно сохраняются реальные user/system CPU.
Для CPU cross-check учитывается только CPU каждого source-bound matched child,
а не произвольный cutime/cstime root. Поэтому неизвестный reaped child не
получает общего исключения. Frozen bound: 2/CLK_TCK для root и 2 µs на два
rusage CPU поля каждого подтверждённого helper. Это ограничение разрешения,
не correction factor. Отдельный native-fork negative test подтверждает STOP-7
за необъяснённый CPU рядом с expected helper, даже без Python spawn event.

Containment остаётся cooperative, как в исходном контракте: inherited dedicated
cgroup, identity-bound observations и final drain. Это не sandbox против
произвольных злонамеренных migrations между наблюдениями. Ненаблюдаемые native
process APIs ограничены независимыми cgroup/CPU checks и их разрешением;
равенство aggregate не доказывает отсутствие любого возможного hidden child.

## Memory и accounting scope

Разрешён root process PSS в определённой live terminal READY/capture/ACK границе;
periodic sampled root peaks названы `sampled_root_peak_*`. Для vanished child
PSS = UNKNOWN (`null`), никогда 0. Его индивидуальный IO UNKNOWN; CPU доступен
только как фактическое direct wait4 observation. Ни total startup tree PSS peak,
ни полное descendant memory accounting не заявляются. memory.current/peak —
дополнительные cgroup данные. Raw CPU/IO, FIX2A observed block-IO semantics,
read compatibility и final drain сохранены. TTI включает helper без вычитания.

## Проверки

Последний полный PERF0 suite: **145 PASS**. После финальной обработки отказа
source contract: **41 targeted PASS**, включая новый тест pre-release refusal
и cleanup; все изменённые пути проверены. Совокупность покрывает 146 текущих
тестов. Исходные промежуточные ошибки и исправления не скрыты в evidence.

| Обязательный случай | Результат |
|---|---|
| expected ldconfig / exit 0 | PASS; synthetic contract + реальный процесс без ptrace |
| nonzero / signal / missing reap | PASS, fail closed |
| escape / unknown executable / wrong argv | PASS, fail closed |
| wrong parent PID/starttime | PASS, fail closed |
| expected + unknown extra child | PASS, STOP-7; включая реальный `/usr/bin/true` |
| two valid expected children | PASS; separate count, spawn and reap |
| observed child без spawn event | PASS, INVALID |
| spawn event без contained child identity | PASS, INVALID |
| group not drained after root exit | PASS, INVALID |
| vanished child PSS remains UNKNOWN | PASS |
| aggregate CPU/IO retained | PASS |
| native unknown child alongside expected | PASS, unexplained CPU STOP-7 |
| known child CPU cannot mask root regression | PASS, INVALID |
| changed source contract before release | PASS, no worker, evidence + cleanup |

Real synthetic records: `perf/results/perf0-startup-child-fix1/synthetic-real/`.
Это функциональные controls, не DS-50000 certification samples.

## Instrumentation A/B

До результатов зафиксированы 30 matched pairs на DS-1000 и DS-50000,
чередование OFF/ON и ON/OFF, одинаковые private indexed profiles, реальный GUI,
WARM_OS/ISOLATED и fresh preflight перед каждой парой. Numeric prior overhead
threshold отсутствовал. Initial prototype rule: median increase <=5%, paired
bootstrap 95% upper <=5%, обе CV <=20%; 10000 resamples, seed 1701. Для последнего
кандидата ДО его результатов правило ужесточено до absolute median change <=5%
и всего 95% interval внутри [-5%,5%]: любой существенный сдвиг является
искажением. Порог не ослаблялся для получения PASS. Correction factor не было.
Оба arms содержат прежний milestone probe: сравнивается только новый ledger;
общая исходная GUI-probe instrumentation A/B остаётся отдельным coverage gate.

| Кандидат / dataset | Matched n | OFF median ms | ON median ms | Δ ms | Δ % | OFF / ON p95 ms | OFF / ON variance ms² | Verdict |
|---|---:|---:|---:|---:|---:|---|---|---|
| global audit / DS-1000 | 30 | 1424.563 | 1890.914 | +466.351 | +32.736 | 2031.283 / 2130.997 | 112014.068 / 98620.568 | FAIL, rejected |
| eager controlled / DS-1000 | 30 | 1738.611 | 1420.276 | -318.334 | -18.310 | 2064.825 / 1800.122 | 71741.460 / 86076.772 | FAIL; ON CV 21.743% |
| eager controlled / DS-50000 | 19/30 | 4041.589 | 4019.162 | -22.426 | -0.555 | 4691.728 / 4866.908 | 146095.136 / 175046.767 | INCOMPLETE, no acceptance |
| lazy controlled / DS-1000 | 10/30 | 1634.666 | 1744.108 | +109.442 | +6.695 | 2133.172 / 1996.825 | 84607.061 / 44641.244 | INCOMPLETE, preflight STOP |
| lazy controlled / DS-50000 | 0/30 | — | — | — | — | — | — | NOT STARTED |

Global audit DS-50000 также сохранил 3 complete matched pairs: это слишком мало
для meaningful p95 или вывода об overhead, они не использованы для допуска.
Приведённые p95 для 10/19 pairs только descriptive nearest-rank observations,
не надёжная оценка tail latency. Ни один incomplete experiment не получил PASS.
Большой отрицательный сдвиг eager variant не доказывает ускорение продукта или
конкретную причинную роль import order. Он и высокая вариативность потребовали
менее intrusive кандидата; его допуск не был установлен до реального STOP.

Raw pairs, milestone timestamps, preflights, probes, ledger, receipts, cgroup
reads и source snapshots сохранены под `ab/`, `ab-controlled/`, `ab-lazy/`.
Timing controls обозначены diagnostic-only, resource_certification=false:
в них отсутствует final paired CPU/IO certification cross-check; сохранённая
ошибка этого отсутствия не подменена PASS. Correct root exit/live capture и
group drain проверены, но controls не являются resource-valid baseline runs.

## История и результат

Все **1321** исходных production/evidence файла в preservation snapshot
hash-unchanged. Повторно проверены все 1003 DS-1000 и 50003 DS-50000 manifest
content hashes: расхождений нет. Исторический run
`2cb4ab9f3ce34777b6b02acee5d6604f` остаётся INVALID, PID 37152 — UNKNOWN.
Old 66 timings USABLE только в исходных strata, resource certification
incomplete under old policy. Никакого их автоматического пересчёта, повторного
запуска, объединения counts или reclassification не было. После валидации
оставшиеся пустые perf0 groups проверены и удалены с raw cleanup evidence;
новые benchmark samples после CPU STOP не выполнялись.

New contract identity: `a00dedcf736ead0248e623a47e4aa5699391a20c32a934a9e8e7ac20e558a324`.

```text
PERF0-STARTUP-CHILD-FIX1
Expected-child policy: PASS
Source-bound identity: PASS
Certification instrumentation: FAIL
Instrumentation A/B: FAIL
ldconfig expected-child test: PASS
Unknown child fail-closed: PASS
Cgroup containment: PASS
Lifecycle/reap evidence: PASS
Root PSS scope: DEFINED
Vanished child PSS: UNKNOWN
New contract identity: a00dedcf736ead0248e623a47e4aa5699391a20c32a934a9e8e7ac20e558a324
Old 66 startup timings: USABLE
DS-50000 startup diagnostic: INVALID
Can PERF0.3-R2 resume: NO
```

Certification instrumentation FAIL означает отсутствие A/B qualification у
функционально работающего кандидата. DS-50000 diagnostic INVALID в required
binary output означает **не выполнен / допуска нет**: свежий run не создавался
и не объявлялся фактически измеренным INVALID. FIX success criterion и resume
rule пока не выполнены. Новый реальный STOP — CPU preflight 5.896%, а не
новый product finding или разрешение перейти к PERF1.
