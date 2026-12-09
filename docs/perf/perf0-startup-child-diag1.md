# PERF0-STARTUP-CHILD-DIAG1

2026-10-27, Asia/Almaty. **A normal transient dependency child is directly
identified and its spawn origin proven. PERF0.3-R2 remains STOP.** No production
code, STOP-7 check or frozen accounting contract was changed. The historical
PID 37152 cannot be uniquely identified from the retained evidence; the
reproduction below must not be presented as recovered historical identity.

## Retained evidence first

The first audit used only the existing DS-50000 run
`2cb4ab9f3ce34777b6b02acee5d6604f`, root 37140. Full raw brackets and deltas are
in `perf/results/perf0-startup-child-diag1/retained-audit.json`.

| Boundary | CLOCK_MONOTONIC ns | cgroup.procs | pids.current / peak | CPU usage µs | block read / write bytes |
|---|---:|---|---|---:|---|
| Previous absence | 6965737501162–6965737763375 | 37140 | 8 / 8 | 249899 | 71716864 / 0 |
| Only retained presence | 6965992158792–6965992543765 | 37140, 37152 | 9 / 9 | 313973 | 80875520 / 0 |
| Next absence | 6966006397770–6966006648331 | 37140 | 8 / 9 | 327894 | 80875520 / 0 |
| After actual wait | 6967877035326–6967877426692 | empty | 0 / 24 | 1790970 | 81793024 / 847872 |

These are non-atomic multi-file read intervals. First/last retained presence is
one snapshot, **not** fork/exit time or a lifetime measurement. pids counts
tasks, including threads; the second PID in cgroup.procs is the separate
process witness. Whole-group CPU increments around presence are 64074 and
13921 µs; corresponding block-read increments are 9158656 and 0 bytes, writes
0 and 0. None can be assigned to PID 37152 individually.

T0=6963576969834. Presence begins at T0+2415.189 ms, before both
T2=6967056849100 and T1=6967065837738; T3=6967167111736,
T4=6967619194131, TERMINAL_READY=6967620797837. The root remains live until
the collector closes ACK; receipt is ACK_FAILED, actual wait returns 70 at
6967876852082. The group drains and is removed. Late DONE/count 50000/T3/T4
do not repair the missed terminal capture. Historical PPID, comm, starttime,
executable, command, child CPU/IO and child PSS remain UNKNOWN.

## Source and lifecycle attribution

The complete [STARTUP SPAWN CANDIDATES](perf0-startup-spawn-audit.md) inventory
covers direct process APIs, native/runtime helpers, metadata/covers, Qt/FFmpeg,
libVLC, yt-dlp, media/platform integrations, database bootstrap and harness.
The installed python-vlc lookup was a candidate from source inspection before
the real reproduction; a VLC backend log was not used as identity evidence.

One DS-50000 startup diagnostic was executed, following an independent backend
prepare and one fully exited successful priming launch. Both setup rows are
WARMUP and diagnostic-only. Fresh five-second preflights: prepare 0.6490%,
priming 1.4312%, target startup **0.8654%**, all below the unchanged 5% gate.
WARM_OS / ISOLATED, private indexed profile, no cache drop. Target run:
`be7afc66ef824ee4b46c10a8792172b1`, root **9916**.

Two independent mechanisms identify **PID 9926**:

1. Opt-in measurement-only Python audit hook plus Popen-return and waitpid
   records: exact argv, parent PID, Python stack and the `find_library` argument.
2. Non-root PTRACE_SEIZE while the original startup gate is closed, with
   fork/vfork/clone/exec/exit events and live proc evidence at event stops.
   The tracer is outside the workload cgroup. No high-frequency polling was
   used as lifecycle authority. strace/perf/bpftrace executables were unavailable;
   tracefs was inaccessible; local ptrace APIs were available and tested.

The source chain is:

```text
main.py:60 → ui/main_window.py:95 → audio/engine.py:58
→ audio/equalizer.py:300 import vlc
→ installed vlc.py:197 find_lib(), :182 find_library("vlc")
→ /usr/lib64/python3.14/ctypes/util.py:440 _findSoname_ldconfig
→ :401 subprocess.Popen(["/sbin/ldconfig", "-p"])
→ Python subprocess posix_spawn → observed OS vfork/exec → PID 9926
```

This is **D — DEPENDENCY CHILD**, a synchronous library-discovery helper before
AudioEngine construction/playback. It is normal workload on this installed
Linux dependency path. Its trigger does not depend on dataset size; cache and
scheduling affect whether a periodic sampler catches it. It is not a libVLC
playback helper or ffmpeg subprocess, nor a harness/environment command.
The source hook and OS trace agree on one process: Popen and posix_spawn audit
events are two APIs in the same spawn, not two children.

Raw evidence: `source-spawns.jsonl`, `lifecycle/9916.jsonl`,
`child-identity.json`, and the unmodified target row/probe/cgroup under
`perf/results/perf0-startup-child-diag1/`. Installed sources, binary hashes,
local ptrace documentation and the exact measurement scripts used for the run
are retained in `source-at-run/` and `ptrace-man-excerpts.txt`.

| Reproduced child field | Evidence |
|---|---|
| PID / PPID / starttime | 9926 / 9916 / 59780 ticks, clock tick 100 Hz |
| comm / exe / argv | ldconfig / `/usr/bin/ldconfig` / `/sbin/ldconfig -p` |
| Parent | Python 9916, starttime 59729; launch_probe.py executing real main |
| vfork event observation | 597801210044 ns, T0+428.026 ms |
| exec event observation | 597801641525 ns |
| exit-stop event observation | 597802226965 ns, exit status 0 |
| tracer wait / parent waitpid | 597802452459 / 597802811304 ns; both zero exit |
| Lifetime | vfork-observation→exit-stop 1.016921 ms; Popen-call-start→parent-wait 2.019116 ms; **uninstrumented exact lifetime unknown** |
| Phase | Before T1/T2; T3=598710948264, T4=598988315852, TERMINAL_READY=598989947990 |
| Containment | Inherited workload group; matching cgroup at vfork, exec and exit-stop, root group unchanged, final group drained. Tracer is in a different group |
| CPU | wait4 user 122 µs + system 420 µs = 542 µs, supplementary; exit stat ticks 0 at 10 ms resolution does **not** mean zero CPU |
| IO at exit-stop | task read_bytes/write_bytes/cancelled=0/0/0; rchar=928, wchar=104070 (pipe/logical IO, not block IO) |
| Live memory | exec-stop PSS 12 KiB; exit-stop RSS 992 KiB, PSS/USS 988 KiB; not a natural-time sample or lifetime PSS peak |

Event times are **observation timestamps while tracees are stopped**, not exact
kernel timestamps. Child initial-stop was delivered before the parent's vfork
notification was read; notification order is not substituted for causal order.
The raw wait4 maxrss is retained but not used as the helper's post-exec memory:
inherited pre-exec address-space highwater can contaminate that interpretation.
No diagnostic value is imputed to historical PID 37152.

The same command and source path strongly explain the historical observation:
it was also before T1/T2 with eight root tasks plus a transient process. This is
a **causal inference**, not PID-specific proof. No further present-day runs can
recover the old PID's missing proc identity. For that unique historical identity,
classification remains **F — INCONCLUSIVE**; the reproduced mechanism is proven D.

## Measured diagnostic overhead and limits

All new measurement rows have `diagnostic_only=true`; they never enter required
startup n. Seven matched synthetic repetitions per mode, eight `/usr/bin/true`
children per repetition, retained every traced exec and exit (112/112).

| Median, ms | No added instrumentation | Source hook | Lifecycle trace | Both |
|---|---:|---:|---:|---:|
| Python start→control ready | 19.563 | 20.169 | 19.838 | 20.377 |
| Eight-child work interval | 3.167 | 3.939 | 8.877 | 9.902 |
| Release→worker wait | 6.488 | 11.021 | 16.157 | 17.122 |

These are measured synthetic costs, not a correction factor for product TTI.
They omit the pre-release tracer attachment delay; imports move earlier with
sitecustomize. The real run logged at least **65.795 ms** of stop-handler time;
kernel-to-handler scheduling and an unlogged final failed resume add unknown
perturbation. Full tracer CPU/end-to-end overhead for that run is unavailable.
The calibration's complete traces retain handler duration and tracer CPU.

The target row is **INVALID**. Ptrace produced root state `t` at a periodic
membership read (598728708968 ns), which the unchanged checker correctly
rejects. Collector closure of ACK caused exit 70; late DONE/count 50000 does
not repair it. This diagnostic is an identity experiment, not evidence of a
product crash, an ordinary startup resource failure or a new performance value.

The tracer also hit ESRCH during later multithreaded exit-group shutdown and
returned 1, so the **whole-root trace is incomplete**. PID 9926's complete
vfork/exec/live exit-stop/OS wait/parent reap records precede this failure.
Original raw logs, script snapshots and the driver assertion failure remain.
The diagnostic-only tracer now preserves a failed CONT observation and drains
remaining waits on ESRCH; the driver now saves tracer returncodes before
reporting failure. Five synthetic 24-thread exit-group controls subsequently
drained all 125 wait statuses and completed; those controls did not reproduce
the ESRCH race and do not claim to certify the original trace. No extra product
startup was executed after identity was captured.

## Accounting and contract decision

The helper is workload, not contamination. In the reproduction its inherited
cgroup retains aggregate CPU and observed block IO through group drain, even
after it vanishes from proc. Task IO is supplementary; no equality conversion
from logical pipe bytes to cgroup block bytes is made. These are the existing
FIX2A observed-window semantics, not eventual writeback/durability claims.
Exact individual cgroup CPU/IO decomposition is not available. Historical
containment is witnessed only during its one presence snapshot, so complete
historical lifecycle coverage must remain UNKNOWN.

**Current policy needs amendment, but none is enacted here.** Existing checks
reject observed descendants even when fully contained. A legitimate dependency
cannot be forbidden solely for existing. A separate reviewed measurement change
must recognize a source/identity-bound expected spawn, retain parent and wait
lifecycle evidence, prove membership/no escape and group drain, and preserve
fail-closed STOP-7 for unknown members, missing events, corrupt counters or
terminal failure. Diagnostic ptrace cannot become certification instrumentation
by default: its stops interfere with live-state checks and its timing cost is
nonzero. Any replacement must measure overhead and undergo startup A/B.

**Separate memory-contract decision:** for startup timing plus root steady
memory, root stable PSS + contained aggregate lifecycle/CPU/IO + an explicit
vanished-child-memory limitation is a defensible metric scope. Per-child PSS is
not necessary to label that limited scope, but it cannot certify total workload
PSS, startup tree peak or “all descendants' memory accounted.” If certification
continues to require those whole-tree claims, per-child memory evidence is
required and remains unmet. This is a proposed scoped contract decision,
**not an ad-hoc exception, frozen-contract edit or granted certification**.
The old child's PSS is UNKNOWN, never zero; new diagnostic PSS cannot fill it.

TTI/T4 can include this synchronous library lookup because startup waits for
it before T1. Its CPU belongs to startup CPU; transient allocation can affect
startup tree memory. No uninstrumented cost or material regression is inferred
from the traced duration. The issue demonstrated by the old stop is resource/
lifecycle evidence and strict policy, not a corruption of previously recorded
milestone clocks. **All 66 old VALID timings remain usable in their original
provisional stratum**; their resource coverage gains no certification. Pending
startup A/B, stable-memory observations, sample expansion and other original
gates remain pending.

Findings:

- **F-03, INFO:** dependency library discovery spawns synchronous ldconfig during
  import before playback. Direct stack+OS lifecycle evidence; expected behavior;
  no optimization or claim of excessive cost in this phase.
- **F-04, MEASUREMENT BLOCKER:** current blanket descendant rejection conflicts
  with this expected workload; source-bound lifecycle/accounting and the memory
  scope need a separate contract/collector change before R2 resume.
- **F-05, DIAGNOSTIC LIMITATION:** ptrace stops violate the current live-state
  gate and original tracer shutdown is incomplete. Identity evidence remains
  local to the fully recorded helper; diagnostic metrics cannot certify startup.

## Required output

| Field | Historical PID 37152 | Directly reproduced analogue |
|---|---|---|
| Identity | UNKNOWN; probable same mechanism, not proven | PID 9926, ldconfig lookup of libvlc |
| Origin | UNKNOWN | DEPENDENCY (D) |
| Parent | UNKNOWN | LitePlayer Python PID 9916 |
| Executable | UNKNOWN | `/usr/bin/ldconfig` |
| Lifetime | UNKNOWN | ~1–2 ms under instrumentation; exact natural lifetime UNKNOWN |
| Startup phase | before T1/T2 | before T1/T2 |
| Expected behavior | UNKNOWN for unique PID | YES |
| Fully cgroup-contained | UNKNOWN over lifetime | YES at recorded lifecycle boundaries, inherited membership and drain |
| CPU accounted | UNKNOWN individually; group counters retained | YES, aggregate; individual wait4 retained |
| IO accounted | UNKNOWN individually; group counters retained | YES, aggregate observed-window; task block bytes zero in this diagnostic |
| Per-process memory recovered | NO | YES, live diagnostic samples only |

```text
Was STOP-7 correct: YES
Does current descendant policy need amendment: YES
Do old 66 VALID startup timings remain usable: YES (provisional timing evidence)
Can PERF0.3-R2 resume: NO
```

DIAG1 provides a defensible identity/origin for the reproduced transient startup
process and establishes normal dependency workload plus an accounting-policy
blocker. Exact historical PID attribution remains unresolved, explicitly rather
than filled by analogy. No 40-run batch, reproduction series, sample recount,
optimization or rest of the baseline matrix was launched. R2 resumes only after
the existing accounting can safely handle the proven expected descendant.

Validation: 113 existing PERF0 tests passed before the real diagnostic; all 112
short synthetic child execs/exits captured; five later threaded shutdown controls
passed. All **539** pre-existing R2 files and **115** production files are hash
unchanged; the frozen contract hash remains
`afd7dc39ebe754a541b4c246a4ed0908e7a41085a2a337af80bbaf5b36219c15`.
Every DS-50000 manifest/content hash rechecked successfully after the diagnostic;
no dedicated perf0 cgroups remain. See `verification.json`, `overhead.json`,
`targeted-junit.xml`, `diagnostic.json` and `required-output.json` in the evidence
directory. The original R2 STATUS and raw evidence were preserved without edits.
