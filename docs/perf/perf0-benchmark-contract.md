# PERF0 benchmark contract v1 + COLLECTOR-FIX1 / CGROUP-FIX2A amendments

Frozen before the first performance sample on 2026-10-27 (Asia/Almaty).
The SHA-256 of this file is embedded in every run. Amendments create a new
contract identity and must explain the measurement correction; old runs remain.
No product optimization is authorized in PERF0.

## COLLECTOR-FIX1 measurement amendment (2026-10-27)

Previous frozen identity:
`014c28713f17e7a8d08cfe122d16ec0379263a546705cdee0bb400f707fda9b9`.
This amendment creates a new contract hash; retained evidence is never rewritten
or automatically merged across identities. This is a measurement infrastructure
correction, not PERF1/product optimization.

Backend scan/rescan/delete/rename/prepare workers publish TERMINAL_READY only
after the timed scanner call and correctness assertions. They remain live until
an identity/token-bound collector ACK. A complete final live tree snapshot,
taken after READY, must have the original root pid/starttime, live state before
and after metric reads, all required CPU/IO/memory/FD/thread/context-switch
fields, readable observed executable/cmdline matching the requested command,
and no unexpected descendants. Only then may the collector ACK and wait for
normal zero exit. Early exit, timeout, lost/reused identity, any missing field,
read error, unexpected descendant, missing ACK receipt, nonzero/signal exit or
forced cleanup remains INVALID/STOP-7. DONE alone never proves clean exit.

The protected resource observation boundary ends at final live capture; expected
root exit after ACK is outside this boundary and does not invoke the earlier
root-exit invalidation rule. Pre-ACK root exit still invalidates. The separately
recorded timed workload window excludes terminal publication, ACK waiting and
shutdown. Sampled launch-to-final resource deltas can include terminal waiting;
they are not pure timed-workload CPU/IO rates. Shutdown counters and exact exit
time are unavailable unless independently measured; never fill these with zero.
Final memory is live post-workload memory, not stable RAM or a lifetime peak.

Retain pid/ppid/starttime/comm/state, requested and observed executable/cmdline,
first and final observations, READY and ACK timestamps, actual wait returncode,
signal, timeout and cleanup. Exact exit timestamp may be null: wait observation
is an upper bound. `clean_observed_exit` and `accounting_complete` are separate.
The latter covers mandatory fields and identity continuity of the observed
tree only through final live capture; independent child-lifetime proof is a
separate unmet certification requirement. No observed descendants is not proof
that no child executed between samples. The cgroup accounting cross-check or
demonstrated no-child workload requirement below remains in force. Cgroup
memory cannot substitute for missing PSS/USS or other per-process metrics.

Targeted backend replay verifies all shared manifest file hashes outside timing.
Each rescan worker imports its private copy before the timed rescan. This is
WARM_OS backend measurement; it needs no GUI priming or global cache drop.

GUI worker behavior and timed scanner/scenario behavior are unchanged. Old
startup/search timings remain usable in their original stratum; old scan/rescan
timings remain partial comparable evidence in their original stratum, while
their resources lack the new terminal boundary. Do not count old runs toward
the new affected-scenario sample count. No full baseline rerun is implied;
resource certification still requires its original coverage and proof.

## Scope and phase order

Audit → contract → fixtures/harness validation → LitePlayer baseline → manual
Gate B sanity check → competitor preparation and manual Gate A → comparable
competitor baseline → gap analysis → evidence-based budgets → certification.
Partial coverage is not a successful full baseline. Missing evidence means D,
INCONCLUSIVE; it does not mean B, optimization required. Product targets in the
request are hypotheses, not acceptance limits. No composite performance index.

## Identity and environment

Every batch records UTC timestamp, local timezone, application/harness git HEAD,
dirty flag and source content digest (including untracked Python/Rust sources),
native binary path/hash/build fingerprint/build provenance when available,
interpreter and Qt versions, OS/kernel/CPU/RAM/storage, desktop/display session,
monitor modes, governor/EPP, power source/profile, thermal/frequency state,
output route, load/memory pressure and active processes. Unknown is explicit.
An existing native binary with unknown source/build provenance cannot certify
the current Rust sources. Native playback must verify actual backend identity.

ISOLATED requires no unrelated foreground workload, no update/compile/container
jobs, and pre-batch five-second aggregate non-idle CPU <5% of machine capacity.
REALISTIC_WORKLOAD requires an isolated base plus the supplied deterministic
fixed CPU/RAM worker; it is a separate series. Existing arbitrary desktop load
is UNCONTROLLED and supports diagnostics only. Never kill user workloads or
change power/display/audio configuration to pass preflight. Benchmark suites
serialize using an exclusive advisory lock. Record system state before/after
each run and resource observation. Audio route must be identical before/after.

Thermal invalidation: any readable CPU/package sensor >=85°C or increased
hardware throttle counter; unavailable sensors mean thermal control unverified,
which prevents a CPU-sensitive certification. Frequency alone is not proof of
throttling. Power source/governor/EPP/profile changes invalidate the run. A
collector failure, unreadable live tree member, root PID reuse/exit, unaccounted
child lifecycle, missed GUI target, wrong count, app/decoder error, unexpected
scan, recovery/setup dialog, wrong cache mode or timeout also invalidates a run.
Preserve INVALID JSON and reason. Stop a contaminated batch; never discard
outliers silently. Safety checks do not silently change the host.

## Cache and startup

COLD_OS is a separate optional privileged run, never the normal baseline. The
operator must run the supplied explicit cache-drop helper immediately before
each run; cache-drop evidence must be logged. Do not invoke sudo automatically.
WARM_OS uses the existing page cache, a fully exited application, and an indexed
dedicated profile primed by one unreported launch. Record the priming run as
WARMUP, not a measurement. SQLite connections are reopened (no retained SQLite
connection cache); app/cover caches and index are preserved. Unprimed initial
startup is not WARM_OS. WARM_APP is a same-process LibraryService refresh only,
not a restart or startup result. All fixtures use isolated writable profiles;
no user database/config is read, migrated or replaced.

Use CLOCK_MONOTONIC/perf_counter_ns throughout. T0 is Popen successful return
(OS spawn completed); also record pre-spawn time and launch overhead. A child
can theoretically execute before T0; reject negative milestone deltas. T1 is
the first callback dispatched by the real QApplication event loop, T2 the first
main-window Show event (logical visibility; compositor presentation unavailable),
T3 the handler receiving a posted Qt mouse release on the visible Library
button after a posted press (button's production clicked signal accepted),
T4 the later of T3 and expected-count library snapshot publication. Assert the
Library navigation target after input. TTI = T3−T0; library-ready = T4−T0.
Record raw milestone timestamps, including Show possibly preceding T1.
Gate B must confirm whether T3 agrees with perceived interactivity. This is an
instrumented synthetic Qt input, not a hardware input/compositor latency claim.
Instrumentation is opt-in, absent by default, and must be A/B checked against
uninstrumented launches before startup certification. No offscreen results are
product GUI evidence. Wayland and X11 remain separate environments.

## Datasets and fairness

Seed 1701; DS-1K, DS-5K, DS-20K, DS-50K (100K optional). Real tiny tagged WAV,
FLAC and AAC/M4A files, varied metadata, missing tags, duplicate titles, Unicode,
Cyrillic, album artists, multi-disc and compilations. Manifest contains relative
paths, content hashes, expected counts/distribution and fixed query corpus.
Metadata-heavy corpus has tiny audio and no cover artwork: scan/covers/codec
results must be labelled synthetic and cannot certify real collection artwork
cost. Separate deterministic 48kHz stereo playback corpus; never present these
short library files as ordinary music for continuous playback. Same exact files
for competitors, validate count and fallback semantics before comparison.

Initial import starts with an empty library table and real production scanner.
Full scan forces metadata reread by clearing the isolated index, labelled
reimport; unchanged rescan is separate. Incremental 1/100/1000 modifies file
mtime by a known fixed increment outside timing; count assertion is mandatory.
Delete 100 and rename/move are measured on private dataset copies only and
restored outside timing. Missing rows retained by the product are not silently
treated as deleted index rows. Startup uses fully indexed files, no scan active.

## Metrics and samples

Startup: 20 measured restarts per size/cache/environment. Memory: >=10 stable
observations; stable means final ten 1-second samples with PSS range <=5% of
median and no scan. Sampled peak PSS/RSS must be called sampled, not lifetime
peak. Report VmHWM separately (root per-process highwater, not simultaneous
tree highwater). Scale delta and approximate bytes/track against a measured
zero-library profile. Do not infer superlinearity from a single point.

Search: >=500 sequential fixed queries per size, raw per-query timings and
result counts. Backend calls LibraryStore.tracks(query,limit=20); global UI
search measures setText to search_ready/render publication separately; library
filter is a distinct in-memory all-matches path. No debounce is assumed; record
the audited behavior. Keep backend and perceived latency separate. Use expected
counts to detect wrong results. Repeated corpus queries are intentional, report
counts by category, no hidden random sampling or excluded slow queries.

Navigation: >=200 operations across Library→Artist, Artist→Album, Album list,
Back, Search→Result, Result→Album and Queue open/close. Completion is a verified
target with one event-loop return; layout/paint proxy is distinct from compositor
frame presentation. Unsupported paths are NOT MEASURED, never substituted.
Queue: >=500 operations per size (100/1K/10K stress), stratified per operation:
append 1/100, Play Next 1/100, remove/noncurrent, remove current, reorder, batch
reorder if supported, shuffle, persisted restore, clear upcoming, stop & clear.
Restore original size/state outside each timed operation. Backend, synchronous
model reset and next-event-loop UI completion must be separate measurements.
Preserve existing queue correctness tests. A model-only result is not UI latency.

Scroll: DS-1K/20K/50K, 10 seconds per trial, one step per 17ms Qt timer tick.
Step is 120 logical pixels for pixel scrolling, or two 48px rows for the product's
item scrolling (nominal 5647px/s). Direction reverses at bounds. Record actual distance/timestamps,
event-loop intervals, CPU and intervals >16.7ms/>33ms. Qt timer intervals are
event-loop proxies, not frame times; compositor frame time is unavailable unless
separately instrumented. Host display refresh (currently 360Hz) remains recorded.

Idle A/B/C/D: visible idle, hidden idle, visible playback, hidden playback.
Ten 5-second CPU/IO windows after ten 1-second stability observations for each.
Idle E hidden playback >=30 minutes; continuous playback >=1h is a separate
required coverage item. Local native M4A; same output/volume, no online search.
Open/pause/resume/seek/source transition report confirmed native state/position;
source_started is a backend Playing-state proxy, not confirmed physical first audio.
Physical TTFA/gapless silence/XRUNs require captured output; mark unavailable
until measured. Check decoder errors, backend identity and progress each window.

All CPU percentages normalize one logical core to 100%, tree can exceed 100%.
/proc stat deltas include user+system for parent and all observed descendants;
sampling alone cannot prove capture of short-lived children. Any observed
unaccounted lifecycle invalidates resource metrics; certification additionally
requires a cgroup accounting cross-check or demonstrated no-child workload.
/proc smaps_rollup is memory truth: RSS/PSS/private clean+dirty (USS), shared,
Swap/SwapPss, plus virtual mappings; unavailable fields are null. Disk IO
read_bytes/write_bytes distinct from rchar/wchar. Context switches are not
wakeups. Network counters in a shared namespace are system totals, not per-app
network bytes; per-app network/wakeups are unavailable unless attributable.
Include threads, FDs and opt-in active QTimer inventory. QTimer inventory misses
native/internal timers and does not by itself prove wakeup counts.

Scan >=5 complete timed reimports per size; incremental >=10 per change size.
Resource windows >=10; RAM >=10 stable observations; search >=500; queue >=500;
navigation >=200. Coefficient of variation >20% flags variance and requires at
least double the planned valid sample count before certification, retaining
all earlier samples. No sample count reduction for inconvenient results.

Timing summary: min, median/p50, mean, p90/p95/p99, population stddev, n.
Percentiles use linear interpolation at (n−1)*p. Primary comparison median/p95.
Only VALID homogeneous app/scenario/dataset/cache/environment/contract/build
rows aggregate; INVALID/WARMUP and incomplete sample counts stay visible.
Memory reports median stable PSS, steady final PSS and sampled peak separately.

## Competitors and manual gates

Candidate classes: Audacious (classic), Strawberry (native), Tauon (Python),
DeaDBeeF fallback. Availability must be probed locally; do not claim installed
or configured without evidence. Optional heavy apps use local library only.
Before any measured competitor run prepare an isolated config recording version,
theme, same dataset, output, online services, covers/lyrics/visualizations/plugins,
startup/session restore and settled scan. Gate A requires user confirmation of
launch, full index, audible music, no wizard/scan, same output and fair state.
No confirmation by timeout. Generic process spawn is never competitor TTI.
Unsupported feature is N/A; unreliable automation is NOT COMPARABLE and STOP-2.
An adapter must prove readiness/count/input; MPRIS alone cannot prove GUI TTI.

Gate B after LitePlayer baseline: user sanity-checks TTI, visible scroll stutter,
hidden playback and library assumptions. Gate C optional power: physical screen,
Wi-Fi/Bluetooth/output/volume controlled, >=30min (prefer 60), repeated runs.
RAPL/battery counters are optional, no single-run battery marketing conclusion.

## Decisions

FAST and QUIET remain PARTIAL until full equivalent valid coverage exists.
No automatic PASS from smoke tests. A/B/C/D decision needs the stated evidence;
D applies to methodology/environment blockers. Budgets remain PENDING until
LitePlayer plus fair competitors measured, freeze before PERF1. Gaps use P0/P1/
P2/P3/INFO only with raw evidence, confidence and probable subsystem; no fixes.
Python/PyQt rewrite cannot be inferred from missing data. Stack verdict pending
coverage, no rewrite authority. Native verdict NO ACTION pending measurement.
Windows: native future pass only; never Wine comparison.

Pre-sample implementation correction: Qt integer timer scheduling and the
product's ScrollPerItem mode determine the documented scroll schedule above;
the native source_started signal observes Playing state only. These definitions
were corrected before any performance sample. Preflight is environment audit,
not an application performance sample.

Additional pre-baseline collector clarification: resource windows use actual
monotonic boundaries >=5 seconds, not a count of nominal one-second samples;
>6.25s achieved duration invalidates the run as sampler delay. Shortened CLI
sample/operation/duration overrides are diagnostic and excluded from baseline
aggregates. ERROR rows on valid missing-tag audio are retained as fixture/product
readiness failures; the corpus must not be sanitized to manufacture equivalence.

## CGROUP-FIX2 measurement amendment (2026-10-27)

Previous FIX1 contract identity:
`7fa9e8a4b29bb67c7396c1080e7a2d7c08e01df90bfc79128e2fe0bfcda2a939`.
This amendment supersedes the previous cgroup blocker and T0/GUI terminal
paragraphs. Old evidence remains unchanged and cannot automatically merge into
this contract identity. Old timings remain observations in their original
stratum; none has dedicated workload accounting. FIX1 rescan retains its live
terminal memory proof, but needs new resource evidence for this contract.

Each worker (including prepare and GUI workers) has a fresh tracked cgroup v2
under an empty delegated parent with cpu, io and pids enabled. The runner stays
outside it. An exec gate announces readiness, blocks on a private pipe, then
executes the original worker only after PID/starttime and cgroup membership are
confirmed, initial raw counters and a paired /proc baseline are captured.
EOF/failure never releases work. No correctness sleeps. T0 for new startup
observations is the recorded gate release immediately before exec, with gate
setup duration retained separately. This differs from old Popen-return T0;
startup timings cannot be pooled automatically across the amendment. Product
code, scanner timing and scanner behavior are unchanged. GUI probes now use the
same identity-bound terminal READY/live capture/ACK protocol as backend probes.

Every /proc sample is bracketed by dedicated cgroup reads. Capture all actual
cpu.stat and per-device io.stat fields, procs, pids.current, populated and
optional pids.peak/memory.current/memory.peak. For a no-child CPU comparison,
/proc utime+stime delta must intersect the cgroup delta interval from these
brackets, allowing exactly 2/CLK_TCK seconds for the two individually quantized
CPU fields at the two endpoints (each difference error is less than one tick).
There is no additional percentage or post-hoc scheduling tolerance. The wider
interval is cg_after_final minus cg_before_initial; the lower endpoint is
max(0, cg_before_final minus cg_after_initial). All counter regressions invalidate.
A hidden CPU child exceeding this resolution/bracket uncertainty invalidates
as unexplained aggregate work; its per-process metrics remain unavailable.
Observed children remain unexpected and invalidate even if aggregate CPU fits.
Cgroup containment inherits through fork/exec; observed membership escapes and
residual members invalidate. This is cooperative workload instrumentation, not
a sandbox against a malicious worker migrating itself between observations.

IO comparison uses /proc read_bytes and write_bytes ONLY, versus cgroup rbytes
and wbytes over the same brackets, with zero empirical byte tolerance. Empty
io.stat is the kernel's sparse zero-activity device set; unreadable or malformed
io.stat is never zero. rios/wios and all other actual fields are retained, not
invented for absent devices. Stacked device attribution requires an explicit
adapter and fails closed instead of summing multiple accounting layers. Buffered
writeback, compressed filesystems, metadata IO, cancellation or differing kernel
attribution can make /proc and cgroup block bytes incompatible. A nonintersecting
interval is an IO accounting failure, not evidence of a product regression;
no broad tolerance may conceal it. Passing zero-byte comparisons alone does not
prove nonzero IO capture: a separate deterministic synchronous no-child IO test
must demonstrate nonzero compatible bytes on the actual host. Calibration and
synthetic tests never count as certification samples.

Workload_window timestamps remain scanner-only. Launch/release-to-final-live
cgroup totals include imports, setup, correctness checks and terminal publication.
READY, final-live, ACK, receipt and wait boundaries are separately retained;
post-wait final counters additionally include ACK/shutdown. No aggregate cgroup
CPU is labelled scanner-only. Final cgroup.procs must be empty, pids.current=0
and populated=0 after wait. Persist final counters, membership, drain and raw
wait status before any residual kill or rmdir. Cleanup failures preserve all
evidence and invalidate. Setup/controller/membership/read/identity/counter or
cross-check failure has no proc-only fallback. Required unsupported capability
means PARTIAL—STOP. /proc smaps_rollup remains authoritative for PSS, RSS,
USS/private, shared, Swap and SwapPss; cgroup memory is supplementary only.
Short-lived unseen children have UNKNOWN per-process CPU/IO/memory/context
switches; aggregate evidence never reconstructs these, and cannot certify
complete descendant memory. A matching aggregate within resolution is not a
proof that no child ever existed.

Linux may fold reaped-child IO into the root /proc/io counters after wait();
that remains aggregate evidence, not observed per-child IO. A short-child test
therefore requires its PID to be absent from both /proc snapshots and additional
cgroup CPU beyond tick/bracket uncertainty; its block IO must also be visible
in io.stat, even if root /proc/io inherits it. The no-child IO calibration uses
a known 4 MiB synchronous read workload against a disposable prewritten scratch
file. Actual nonzero physical bytes are checked for agreement, without assuming
that every requested byte causes physical IO. Scratch setup is outside that
calibration window. No fsync, direct-IO or filesystem flags are added to product
scanner work.

## CGROUP-FIX2A accounting amendment (2026-10-27)

Previous FIX2 contract identity:
`ce9596982fff7ef062b6c5befeb8439c8376f59f970239370d3f903e17c0f036`.
This amendment supersedes FIX2's IO equality rule and its CPU-required
short-child IO proof, only. All containment, CPU, terminal, live memory,
unexpected-child, regression, final task drain, preflight <5%, dataset and
correctness gates remain. Old INVALID evidence stays INVALID under its old
contract. No old result is upgraded or pooled automatically.

Chosen policy **C**: read compatibility remains a strict gate; task write
accounting is semantically different from block write accounting. The read gate
is demonstrated on this host's single-disk block-backed calibration and real
workload, not a universal promise about all read paths/filesystems. A read
mismatch still fails closed and requires investigation; successful reads never
establish write equivalence. Read comparison retains actual brackets with zero
byte allowance. No ratio, scaling factor or absolute write tolerance is used.

Linux documents `/proc/<pid>/io write_bytes` at page-dirtying time, whereas
`io.stat` reports device IO. `folio_account_dirtied` charges page bytes;
`blk_cgroup_bio_start` charges bio bytes and counts IO operations. Btrfs
compresses file extents before submission. Three repeated compressible and
three complete incompressible 8 MiB fsync cases, and FIEMAP encoded flags,
demonstrate that these write quantities differ even after explicit completion.
See [FIX2A investigation](perf0-cgroup-fix2a.md), including retained raw evidence,
source URLs/hashes and the device-only observation rejected by the old parser.

Authoritative aggregate write metric: dedicated cgroup `io.stat wbytes`, by
device and at the recorded boundary. `rbytes/rios/wios` are also retained as
aggregate device counters. `metrics.cgroup_io_observed` publishes creation to
after-wait deltas, explicitly including setup/imports/shutdown and excluding
any promise of eventual writeback completeness. /proc `write_bytes` and
`cancelled_write_bytes` are mandatory supplementary task diagnostics; both
must be present, nonnegative and monotonic. Their difference is retained,
can be negative, and is NEVER normalized into cgroup writes. Linux permits
cancellation of pages dirtied by another task; this host's Btrfs truncate/delete
controls did not increment the cancellation field despite discarded data.

The write byte-equality observation remains visible (`byte_equal`), with
`equality_required=false` and `compatible=null`: this is not a fabricated
equality PASS. IO policy PASS means readable coherent cgroup evidence and
read compatibility, with valid independent containment/CPU/lifecycle gates.
It does not prove that no unseen IO-only child existed, nor reconstruct its
per-task resources. An IO-only fork/read/reap proof demonstrates nonzero IO
retained by the cgroup while the child is absent from both /proc boundaries;
root IO equality and detectable child CPU are not required for that proof.
PSS/USS/context switches of that child remain UNKNOWN. pids.peak counts tasks,
including threads, and is a lifecycle witness rather than a process log.

No counter regression may hide in sums across devices or between bracket
reads. Missing required fields in a nonempty vector, duplicate/negative/bad
values, bytes without corresponding operations, and stacked devices without
an adapter invalidate. An entirely empty io.stat remains a sparse zero set.
The kernel can also emit a device-only `MAJ:MIN ` line before activity:
`blkcg_print_one_stat` prints its device prefix unconditionally and the four
fields only when at least one is nonzero. Preserve this explicit empty device
vector as `{}`; evaluate it as zero, without inventing observed fields. A
partial populated vector remains an error. This is a source-documented parser
correction, not a retry, a tolerance or reinterpretation of malformed evidence.

Task drain (`procs=[]`, `pids.current=0`, `populated=0`) and writeback completion
are distinct. Worker exit does not flush all buffered files. The micro controls
showed writes appearing in a retained cgroup after worker exit when a diagnostic
helper fsynced that individual file. Product sampling does not add fsync, global
sync, sleeps, cache drops or mount/property changes. Its authoritative metric
is **observed block IO through the named boundary**, not all eventual disk IO
caused by the workload, nor storage-device durability. Unattributed filesystem
metadata/kernel IO and shared-inode writeback ownership remain limitations.
Stable snapshots alone do not prove future writeback is complete. No outcome-C
boundary repair is asserted for the old rescan; its unchanged after-wait bytes
do not prove eventual writeback and cannot explain a precise compression ratio.

Semantics references:
[Linux proc IO](https://docs.kernel.org/filesystems/proc.html),
[cgroup IO/writeback](https://docs.kernel.org/admin-guide/cgroup-v2.html),
[Btrfs compression](https://btrfs.readthedocs.io/en/latest/Compression.html),
[page accounting](https://raw.githubusercontent.com/torvalds/linux/v7.2/mm/page-writeback.c),
[Btrfs FIEMAP](https://raw.githubusercontent.com/torvalds/linux/v7.2/fs/btrfs/fiemap.c).

## STARTUP-CHILD-FIX1 accounting amendment (2026-10-27)

Previous contract identity:
`afd7dc39ebe754a541b4c246a4ed0908e7a41085a2a337af80bbaf5b36219c15`.
Old: any observed descendant invalid. New: expected source-bound contained
and lifecycle-proven dependency descendant allowed; unknown/unaccounted
process remains INVALID / STOP-7. This is measurement infrastructure only.
Old INVALID run 2cb4ab9f3ce34777b6b02acee5d6604f remains INVALID. Historical
PID 37152 stays UNKNOWN. The old 66 VALID startup timings remain USABLE in
their original strata; resource certification is incomplete under the old
policy. No automatic pooling or continuation of old sample counts: the T0,
source/instrumentation and descendant-contract strata differ.

Frozen expected spawn: measured LitePlayer root PID AND starttime; stack frames
in the exact hashed installed python-vlc find_lib and ctypes.util.find_library
and _findSoname_ldconfig, with name == vlc; requested executable and argv[0]
resolve to /usr/bin/ldconfig; exactly argv=[resolved-equivalent ldconfig, -p].
The audit source category, successful Popen exec, post-spawn child PID/starttime,
PPID and cgroup, pre-wait child identity/membership and raw successful waitpid
status 0 must all be retained. Popen success proves exec of the requested
canonical executable (the error pipe/posix_spawn failure raises); this is
cooperative instrumentation, not protection against a malicious binary swap.
The child may already be a zombie at the post-spawn observation; it is not
reaped until the original wait. No ptrace, injected child stop, extra wait,
correctness sleep or production change is used. Additional process APIs fail
closed. Every observed descendant/member must match one ledger identity;
every spawn must have its own contained identity and successful reap. Repeated
matching helpers are allowed with separate counts/events, never auto-learned.
Membership at spawn and pre-reap plus inherited dedicated cgroup and final
empty task group prove cooperative containment; arbitrary between-observation
malicious migrations are outside this existing cooperative model.

Root PSS is authoritative only at the defined live terminal READY/capture/ACK
boundary. Periodic sampled root peaks are labelled root only. Vanished child
PSS/individual CPU/individual IO remain UNKNOWN, never zero. No total startup
process-tree PSS peak or full descendant-memory claim is supported. Optional
memory.current/peak remain supplementary aggregate evidence. Aggregate cgroup
CPU and observed-window IO remain authoritative through final drain. For CPU
cross-check with proven reaped children use root utime+stime+cutime+cstime;
these are four individually quantized fields, allowing exactly 4/CLK_TCK across
the endpoint differences. This is aggregate reaped CPU, not per-child CPU.
The old no-child path keeps 2/CLK_TCK. Strict read compatibility, FIX2A writes,
counter monotonicity, root terminal protocol and final drain remain gates.
The synchronous helper's natural time belongs to TTI without subtraction.

Pre-result spawn-ledger A/B rule (no numeric prior overhead rule existed):
30 matched repetitions on EACH DS-1000 and DS-50000, alternate OFF/ON then
ON/OFF, independently copied private indexed profiles, WARM_OS actual GUI,
ISOLATED preflight <5% before each pair. Both arms retain the existing GUI
milestone probe; only the new spawn instrumentation varies. OFF is timing-only
control, never resource certification. Require complete correct normal exits
in both arms, median TTI increase <=5%, and the 95% paired-bootstrap upper
bound of relative median increase <=5% (10000 resamples, seed 1701). Report
median, descriptive nearest-rank p95, sample variance, absolute/% deltas and
raw pairs. CV >20% in either arm makes this experiment inconclusive/STOP;
no post-result threshold adjustment or correction factor. Inconclusive or
material perturbation blocks real certification and R2. A separate original
GUI-probe-versus-uninstrumented-launch A/B remains a broader certification
requirement; this experiment isolates the newly added ledger only.

After tests and acceptable A/B: fresh preflight <5%, one DS-50000 startup
WARM_OS ISOLATED diagnostic_only=true must pass full expected-child/root
terminal/live PSS/group drain and unknown-child negative validation. Only then
resume PERF0.3-R2 with new contract/source strata and original count/variance
rules; other certification gates are not waived.

FIX1 instrumentation revision, frozen before replacement A/B: the global
Python audit-hook prototype was rejected after DS-1000 median +32.7364%
(30 pairs; old experiment retained, DS-50000 stopped incomplete). No resource
certification or R2 was authorized by it. The replacement uses controlled
Popen initialization with source-stack capture only on spawn, plus process-API
and original waitpid wrappers; it installs no global Python audit callback.
The source-bound identity, successful exec, retained proc identity/membership,
raw reap, unknown-process rejection and all A/B thresholds/sample requirements
above are unchanged. Exact installed util.py, vlc.py and subprocess.py hashes
are frozen in perf.spawn.FROZEN_SOURCES; changed dependencies fail closed.
This controlled instrumentation remains cooperative, with native process APIs
limited by cgroup observations/aggregate cross-checks as before, not a malicious
workload sandbox. The rejected contract/source experiment is kept separate.

FIX1 lazy instrumentation revision (frozen before its A/B): the eager
controlled prototype failed DS-1000 (ON CV 21.7427%, median -18.3097%). Its
incomplete DS-50000 controls remain diagnostic. The final candidate bootstraps
only an installation marker and lazy wrappers; detailed imports occur at the
first natural process call. No global audit hook and no eager import of
subprocess/ctypes/json/pathlib. The transient import wrapper is restored when
subprocess naturally loads. Full source frames must match the frozen chain in
order, not merely a category string.

Original waitpid semantics are preserved with wait4 on that same call/flags,
returning the same PID/status to Popen and retaining its directly observed
user/system CPU. Only the CPU of individually matched expected ledger children
may supplement root /proc CPU. Never include arbitrary root cutime/cstime:
that could hide an unknown reaped child alongside the expected child. CPU
comparison retains 2/CLK_TCK for root fields plus exactly two microseconds per
matched wait4 CPU value (the two microsecond-quantized rusage fields). Child
CPU may now be directly observed via wait4; child IO and PSS remain UNKNOWN.
No individual /proc CPU/IO or vanished memory reconstruction is required.

This supersedes the earlier four-tick/root-cutime proposal, which was never
certification-approved. At the user's requirement to reject any material
*distortion*, the same 5% limit applies symmetrically before this new experiment:
absolute median change <=5%, paired-bootstrap 95% interval wholly inside
[-5%,+5%], both CV <=20%. Same 30 matched pairs per required dataset, fixed
seed/resamples/order/preflight rule. This tightens the prior one-sided prototype
rule; it never rescues a rejected result or changes a correction factor.
