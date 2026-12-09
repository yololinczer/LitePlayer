# PERF0-AB-OFFLINE0 — Standalone A/B Runner Preparation

2026-10-27, Asia/Almaty. **OFFLINE RUNNER READY.** Подготовка завершена;
реальные A/B qualification серии не запускались. DS-1000 и DS-50000 qualification
остаются NOT RUN, certification instrumentation INCOMPLETE, PERF0.3-R2 STOP.

## Executive summary

Entry point: `scripts/perf/run_perf0_ab_offline.py`.
Внешний orchestration layer: `perf/offline_ab.py`.
Оба файла новые; production и существующие measurement functions не менялись.
Обычный пользователь запускает CLI через существующий `.venv/bin/python`
из терминала текущей Fedora Wayland session. Codex, ChatGPT, IDE, agent runtime,
cloud API или внешняя orchestration service не нужны.

Операции: `plan`, `dry-run`, `run`, `status`, `resume`, `verify`.
Параметры: только `--dataset {1000,50000}` и `--results PATH`.
Sample target, acceptance rule, cache/mode/seed не доступны как ослабляющие flags.
DS-50000 запускается отдельной командой пользователя только после DS-1000 PASS.
Launcher никогда автоматически не запускает baseline, competitors или full
certification diagnostic.

## Existing harness audit

Аудит выполнен до выбора CLI и реализации:

| Existing API / file | Role / retained behavior |
|---|---|
| `scripts/perf/validate_startup_child_fix1.py:timing_control` | Actual GUI startup, root terminal capture/ACK, normal wait, dedicated group drain/cleanup; raw milestones/probe/receipt/logs |
| same file: `args_for` | Existing runner flags: startup, runs=1, smoke/diagnostic, ISOLATED, WARM_OS, actual native build directory |
| `scripts/perf/run_perf0.py:preflight` | `capture(busy_seconds=5)`, strict aggregate CPU <5%; raw environment and INVALID preflight run on failure |
| same file: `execute(..., 'prepare', ..., warmup=True)` | Original scanner creates private indexed profile; prepare WARMUP retained |
| existing `ab()` body | OFF then ON primes, independently copied profiles; even repetition OFF/ON, odd ON/OFF; 30 matched pairs |
| `compare_pairs` | Ratio of medians; joint paired-index bootstrap, 10000 resamples, seed 1701; original median/variance/CV/descriptive nearest-rank p95 |
| `perf/evidence.py` | Actual content fingerprint scope, contract identity and INVALID evidence schema |
| `perf/cgroup.py` / `perf/terminal.py` | Original root identity, gate, lifecycle, resource and cleanup contracts |
| existing launcher main | Exclusive nonblocking `flock` on `perf/work/benchmark.lock` |

Прежний `ab()` не умел checkpoint/manual resume и переходил ко второму dataset
без отдельного явного запуска. Его `timing_control` уже имел `try/finally`, но
отдельной SIGTERM policy и защиты передачи Popen ownership не было. Новый слой
добавляет только orchestration; существующий launcher не переписан.

Contract не изменён:
`a00dedcf736ead0248e623a47e4aa5699391a20c32a934a9e8e7ac20e558a324`.
Создание двух новых source files меняет relevant source identity — это новый
homogeneous stratum. Ничего не исключено из source fingerprint ради старого hash.
Исторические 10 lazy pairs несовместимы; последний R1 имел 0 counted pairs.
Offline namespace поэтому начинается с **0/30**.

## Standalone architecture

Default destination:

```text
perf/results/perf0-ab-offline/lazy-v1/
  DS-1000/
    plan.json                    # immutable sealed identity/environment/rule
    checkpoint.json              # atomic cache of sealed completed-pair refs
    attempts/<unique UUID>/
      attempt.json               # immutable header, source snapshot/provenance
      initial-preflight/
      events.jsonl               # phase events, no live trace loop
      prepare/                   # original WARMUP evidence
      prime-False/               # original OFF prime, not in n
      prime-True/                # original ON prime, not in n
      pairs/00/
        preflight/
        off/
        on/
        pair-status.json
        commit.json              # immutable seal; full pair commit point
      status.json                # finalized once attempt stops/completes
    aggregate/
      pairs.csv
      comparison.json
  DS-50000/                      # created only by its separate explicit run
```

Completed attempt records are never edited by a later attempt. Failed arms,
INVALID runs and incomplete pairs remain in their original attempt directory.
Only the dataset-level checkpoint and active attempt status are mutable.

Each arm calls the original `timing_control`. Both use the same GUI readiness,
private-profile semantics, dataset and milestones. OFF refuses inherited spawn
instrumentation environment; ON receives the original lazy-ledger flags from
the original function. Product library discovery and natural helper cost are
untouched; no cost is subtracted from TTI.

All controls retain `diagnostic_only=true`, `resource_certification=false`.
The original timing controls intentionally lack the final paired resource
cross-check; their corresponding known cgroup error is retained, not relabelled
resource PASS. All additional cgroup/ledger/exit/cleanup failures reject an arm.
These records never add to PERF0.3-R2 startup n.

## Preflight behavior

`run` / `resume` acquire the same project-wide benchmark lock. Preparation and
validation happen before counted windows. The original five-second preflight
runs once at each required boundary:

1. New explicit attempt, before prepare and primes.
2. Immediately before the first counted pair, after prepare/primes.
3. Before every subsequent pair.
4. Initial boundary of the separate DS-50000 command.

Busy >=5%, unreadable mandatory collectors or any original preflight problem
means immediate STOP. No next arm, retry loop, waiting for CPU to settle,
threshold adjustment or termination of third-party processes. The full original
raw environment/INVALID row and external phase record remain available.
A later `resume` is a new user-invoked attempt with a new preflight.

No power profile, service, desktop configuration, mount option or system cache
is changed. Private profiles are recreated with the same prepare/prime procedure
on each compatible manual resume. Warmups/primes are never counted.

## Atomic pair handling

A pair ID is its global logical repetition 0..29, not a counter reset per attempt.
Alternation follows this ID across resume. A single successful OFF is never
combined with an ON from another attempt.

After both arms return, the layer validates their actual probe, milestone,
terminal receipt, root identity, ledger flag, group drain and cleanup. It also
checks source/dependency/native/manifest guards. Artifacts are hashed and fsynced,
then an immutable pair commit is atomically created; the checkpoint follows via
atomic replacement and directory fsync. A signal inside either arm leaves no
pair commit. No success flag alone substitutes for this proof.

A checkpoint that is a valid prefix behind the sealed pair journal can be
recovered by explicit resume, without re-running the sealed pair. Malformed,
ahead-of-journal, duplicate/noncontiguous IDs or changed artifacts are refused.
The raw data survives refusal. CSV/comparison are generated only at n=30 and
are atomically persisted and rechecked by `verify`. No heavy bootstrap is run
for progress or partial pairs.

## Resume / provenance contract

Resume requires equality of:

- Full relevant source content identity, contract and instrumentation files.
- Original measurement procedure and the two launcher file hashes.
- Dataset/manifest, actual native artifact and frozen spawn dependency sources.
- Python/Qt runtime, host/hardware identity and desktop/session environment.
- Original preflight environment stratum, including native build, display and
  effective power-profile evidence.
- Fixed n=30, acceptance rule, paired estimator, bootstrap seed and alternation.

Changed identities produce RESUME REFUSED before measured startup. A new
`--results` directory is required for a new homogeneous stratum. No automatic
migration, reset over a nonempty evidence directory, or historical pair import.
An invalidated attempt cannot qualify or resume merely because a prior
comparison JSON says PASS.

Source scope matches `perf.evidence.provenance` exactly (including the new
launcher); a test compares both algorithms. The implementation prunes excluded
`target` directories before traversal. Full inventory/content checks occur at
attempt boundaries, not in a watchdog. Between pairs it checks the fixed known
source/dependency/native files and manifest, outside arm timing. New inventory
entries and full dataset integrity are checked after cleanup before acceptance.

There is no Git executable dependency: commit HEAD/ref is read directly as
optional descriptive metadata, content digest is authoritative, dirty is
conservatively true. Original preflight INVALID rows use the cached actual
provenance, so their failure path does not launch `git status`. No Git index
refresh, package installation, compilation, tests, generation, agent calls or
network orchestration occurs in counted windows.

## Error handling / signals / cleanup

SIGINT and SIGTERM are handled. The external ownership registry wraps the
original cgroup class solely to retain launcher-owned process references and
defer interruption across constructor/launch ownership handoff and cleanup.
It does not modify cgroup counters, allowances or child validity semantics.
The original launch/finish methods still perform all accounting operations.

An interrupted arm retains its evidence and INCOMPLETE status. Original cleanup
runs; if safety cleanup remains necessary, its pre-cleanup record is saved
separately. Only the launcher's own workers/groups may be terminated. Forced
cleanup never turns that arm into a committed valid pair. Benchmark lock is
released on exit. A signal after the durable pair commit preserves that already
completed pair.

Exit codes: 0 for successful preparation/status or qualification PASS; 2 for
STOP/refusal/FAIL/INCONCLUSIVE; 130 for SIGINT; 143 for SIGTERM.

SIGKILL/power loss cannot be handled by a user process. Evidence is durable, but
an attempt left RUNNING is refused by resume until its ownership/cleanup state
has been reviewed. `status` can inspect it. Corrupt evidence is never repaired
by silently discarding successful pairs. Environment matching is deliberately
conservative: a new login/DBus, changed monitors, power profile, host, Qt or
native build can require a new stratum.

## Tests and preparation validation

**192 PASS / 0 FAIL** in the PERF0 regression suite, including **46 standalone
orchestration tests**. New tests use fake timings/synthetic preflights and harmless
Python workers for real signal/lock lifecycle. No 30-pair real startup series or
DS-50000 measurement was run. Existing functional test corpus runs are test
controls, not A/B qualification or R2 samples.

Required matrix coverage:

| Cases | Verified behavior |
|---|---|
| 1–2 | plan/dry-run without measured startup |
| 3–4 | pair 0, successful full-pair durable checkpoint |
| 5–7 | preflight failure at 0 and after 12; resume keeps 12 and adds only remaining pairs |
| 8–12 | changed source/contract/dataset/environment/instrumentation refuses resume |
| 13–14 | OFF success / ON failure and interrupted pair remain uncounted |
| 15–16 | no duplicate IDs; original alternation across attempts |
| 17–18 | DS-50000 refused without complete DS-1000 PASS, including DS-1000 FAIL |
| 19–20 | malformed evidence refused; separate processes cannot share benchmark lock |
| 21–22 | SIGINT/SIGTERM and launch-handoff cleanup; no preflight retry |
| 23–25 | no primes in stats, source guard, no Git/Codex/network orchestration dependency |
| Additional | lagging checkpoint recovery, missing plan protection, CSV corruption, statistics recovery without repeated measurements, no interim-median stopping |

Actual CLI `--help`, `plan`, `status`, and `dry-run` on DS-1000/DS-50000 were
checked. Dry-runs checked .venv, imports/runtime, all dataset content hashes,
Wayland/DBus sockets, delegated cgroup capability, output permissions and lock
availability. They did not call preflight or start product workload. Read-only
checks against both retained R1 prime records confirmed output-schema
compatibility of the arm verifier. Those old records were not imported into n.

Preparation evidence lives under
`perf/results/perf0-ab-offline0-preparation/`: test reports/JUnit, CLI output,
identity/preservation verification and evidence hashes. Existing product,
measurement sources, frozen contract and previous evidence were hash-checked
unchanged. Only new orchestration source changes the current source stratum.

## Exact user handoff

Open a normal Fedora terminal and use this actual checkout / existing venv:

```bash
cd '<repo>'
```

1. View plan:

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py plan --dataset 1000 --results perf/results/perf0-ab-offline/lazy-v1
```

2. Dry-run (no measured workload):

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py dry-run --dataset 1000 --results perf/results/perf0-ab-offline/lazy-v1
```

3. Start DS-1000 **after closing Codex/ChatGPT/IDE**:

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py run --dataset 1000 --results perf/results/perf0-ab-offline/lazy-v1
```

4. View status:

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py status --dataset 1000 --results perf/results/perf0-ab-offline/lazy-v1
```

5. Explicitly resume DS-1000 after a prior STOP, keeping the same compatible
source/environment and the completed pairs:

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py resume --dataset 1000 --results perf/results/perf0-ab-offline/lazy-v1
```

6. Verify DS-1000 qualification:

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py verify --dataset 1000 --results perf/results/perf0-ab-offline/lazy-v1
```

7. Only after that returns PASS, explicitly start DS-50000:

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py run --dataset 50000 --results perf/results/perf0-ab-offline/lazy-v1
```

8. Verify DS-50000:

```bash
.venv/bin/python scripts/perf/run_perf0_ab_offline.py verify --dataset 50000 --results perf/results/perf0-ab-offline/lazy-v1
```

For a DS-50000 STOP, use the same `status` / `resume` operations with
`--dataset 50000`. Do not change source, rule or dataset between attempts.
For an incompatible new stratum, explicitly select a new empty results path;
do not overwrite plan/evidence.

**Close Codex/ChatGPT and IDE → run from normal terminal → keep desktop otherwise
idle → inspect STOP or PASS → reopen Codex only after measurement.** Keep the
terminal open. A runner launched there has no Codex process/session dependency;
closing Codex does not terminate that independent terminal process. Do not run
Git, builds, tests or repository scans alongside counted measurement.

The preparation task ends here: **OFFLINE RUNNER READY**. No real `run` or
`resume` is automatically dispatched, and no follow-on infrastructure phase
or R2 collection is created.
