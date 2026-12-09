# PERF0 certification — D / INCONCLUSIVE

## 1. Executive verdict

**PERF0 PARTIAL — STOP. Final choice D — PERF0 INCONCLUSIVE.**

FAST: **PARTIAL (unverified)**. QUIET: **PARTIAL (unverified)**. These are evidence
coverage states, not proof that the product is moderately fast/quiet. No public
Fast/Quiet performance claim is certified. No measured performance disadvantage,
stack failure or optimization requirement has been established either.

A second blocker was found while validating fixtures: the real metadata reader
raises ValueError on valid FLAC files with missing title tags. A separate 120-file
functional scan returned **3 metadata errors** (files 13/52/91); Mutagen recognizes
them as valid audio. This prevents treating the current mixed/missing-tag corpus
as a fully AVAILABLE indexed library. The corpus was not sanitized and product
code was not changed to hide this failure.

The controlled batch was rejected before any application baseline sample:
five-second system CPU busy was **19.2674% of total machine capacity**, exceeding
the frozen ISOLATED precondition of <5%. This is **system load**, not LitePlayer
CPU. The retained preflight is INVALID. Existing browser/desktop workload cannot
be relabelled deterministic REALISTIC_WORKLOAD. User applications were not closed
and power/display/audio settings were not changed.

## 2. Environment

Fedora 44 Workstation, kernel 7.2.10-200.fc44.x86_64; AMD Ryzen 5 5600X, 6 cores /
12 threads; RAM 8,231,153,664 bytes; Netac SSD 240GB, btrfs home/root. GNOME Shell
50.5, Wayland; monitor current mode 1920×1080 at 360.001Hz. Python 3.14.8, PyQt
6.8.1 / Qt 6.8.2; FFmpeg 8.1.3; PipeWire 1.6.9. Governor/EPP performance.
RAM speed unavailable. No battery/power_supply entries; physical AC status not
inferred. powerprofilesctl/tlp-stat unavailable; supplementary service/profile
probes retained separately. k10temp available; no thermal-zone temperature files.

HEAD `ef51859b9ea89ee9b640cab4ce2a7d775da57f73`, pre-existing dirty/untracked
product sources preserved. Harness has no separate committed SHA: HEAD + dirty
source digest identifies the working state. Existing native artifact is loaded
only via explicit --native-dir; binary hash/build fingerprint is retained;
source/toolchain/build-mode provenance is unverified. rustc/cargo are unavailable
in this host environment. These uncertainties are not a reason to switch engines.

Full fingerprint: `perf/results/audit/environment.json` and `source-identity.json`.
Supplementary power probes show tuned/tuned-ppd active, throughput-performance,
DBus performance profile, TLP and power-profiles-daemon inactive; see
`perf/results/audit/environment-supplement.json`. These are read-only observations.

## 3. Methodology

Contract: `docs/perf/perf0-benchmark-contract.md`, hashed into every run. Frozen
before application performance samples. Startup measures real product entry,
event-loop callback, Show, posted Qt input accepted by Library handler, expected
indexed-count publication. It does not measure physical input/compositor latency.
Memory uses /proc smaps_rollup and the observed process tree; CPU is one-core=100%.
Statistical, cache, stability, thermal, validity and sample-count rules are explicit.
No product optimization was performed. The phase order stops before PERF0.3;
later documents are pending ledgers, not completed analyses/budgets.

## 4. Dataset

DS-1K/5K/20K/50K generated locally, seed 1701, total 76,000 small real tagged
files. WAV/FLAC/M4A mix with Unicode/Cyrillic, varied album artists, compilations,
multi-disc, missing tags, long titles and duplicate titles. Separate 120-second
48kHz stereo playback corpus. 550 queries in 11 categories at each size (291–295
distinct strings; repeated broad queries explicitly retained), with expected
all-results/limit20 counts. No artwork: no real-cover cost claim. Manifests and
hash summaries: `perf/work/datasets/DS-*/manifest.json`,
`perf/results/audit/dataset-summary.json`. Generator reproducibility/readability
tests passed; the four production-size imports have not been benchmarked.

## 5. LitePlayer baseline

**NOT MEASURED in a controlled series.** See the generated baseline JSON/CSV/MD
and report; empty statistics are explicit and no zero values substitute for data.
Functional tests create a tiny isolated profile and exercise actual Qt UI/store/
scanner implementations, without timing acceptance assertions or mocked engine
substitution. Offscreen execution is harness validation, not product baseline.

| Metric | LitePlayer | Audacious | Strawberry | Tauon | Best | Verdict |
|---|---|---|---|---|---|---|
| Cold TTI | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| Warm TTI | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| PSS startup | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| PSS 50k | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| Search p95 50k | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| Idle CPU | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| Hidden playback CPU | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| Playback PSS | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| Full scan 50k | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |
| Queue op p95 | NOT MEASURED | NOT MEASURED | NOT MEASURED | NOT MEASURED | — | unverified |

## 6. Competitor baseline

No primary candidate is installed/configured in the audited native/Flatpak
inventory. No competitor measurement, Gate A confirmation or certified readiness
adapter exists. The configuration template is not a completed setup. See
`perf0-competitor-baseline.md`. No Wine comparison.

## 7. Startup

Hooks functionally verified; 20-run GUI baseline at each size, cache-state
series and instrumentation-on/off A/B remain pending. COLD_OS is privileged,
explicit and separate. WARM_OS uses an indexed isolated profile and retained
priming evidence; WARM_APP is refresh only. Physical interactive meaning needs
Gate B after actual baseline; no user confirmation is assumed.

## 8. Memory

Collector captures PSS/RSS/private/shared/mapped/swap, threads/FDs and per-process
RSS highwater. Sampled peaks are explicitly labelled. No 10-observation stable
profile, zero-library delta or memory-scaling fit is available. Summing per-PID
VmHWM does not produce simultaneous tree highwater; no such claim is made.

## 9. CPU / background

No idle/playback CPU baseline. Tree collector tested with a real child CPU/memory
allocation; identity reuse, counter regression and missing observations invalidate
accounting. Sampling cannot prove capture of every short-lived child: independent
cgroup/child-lifetime validation remains required. Main-thread context switches
are not total app scheduler wakeups; network is not attributable from namespace
totals. Static polling audit is separate from measured overhead.

## 10. Library / search

Runnable production scanner reimport, unchanged/1/100/1000-file rescan, delete100,
rename100; mutations restricted to private copies. Real query paths are separate:
SQL backend limit20, global local UI completion, loaded library filter all-results.
Expected counts checked. Search UI metric is publication, not compositor paint.
Harness tests verify 550 queries per path; real 1k–50k timed series pending.

Fixture validation additionally proves a correctness/readiness blocker:
`read_metadata()` falls through title aliases to the MP4-specific key `©nam`,
which Mutagen's FLAC/Vorbis mapping rejects with ValueError when title is absent.
The scanner then publishes ERROR rows. Reproduction (including exact input hash,
Mutagen audio facts, traceback and full actual 120-file scan counts):
`perf/results/audit/library-reader-reproduction.json`; retained synthetic input:
`perf/results/audit/fixtures/missing-tags.flac`. This is a functional correctness
finding, not a timing bottleneck or a statistically inferred performance result.
An explicitly labelled tagged control is used only to test harness success
paths; original unsanitized fixture has its own ERROR preservation test. No
sanitized control values enter product baseline or competitor comparison.

## 11. Queue performance

Runnable isolated 100/1K/10K queue tests for append1/100, Play Next1/100, remove,
remove-current, reorder, shuffle, persisted restore, clear-upcoming and stop-clear.
Handler/model-reset proxy and next-loop completion are distinct. Batch reorder
has no equivalent production API and is explicitly unavailable. Additional
identity/order/current-selection assertions and full per-operation coverage are
required before certification; existing correctness tests remain green.

## 12. Playback

Native local M4A resource probes assert committed NATIVE identity, active state,
monotonic progress and window visibility. No playback performance run was made.
Transport latencies, transition/gapless output capture, decoder/output statistics,
one-hour continuous playback and hidden 30-minute soak remain pending. Playing
state is not physical first audio. Long scenarios reject a short playback file.

## 13. Power

Optional extension not run. No battery/RAPL measurement available in this audit;
Gate C physical conditions not confirmed. Harness records available power counters
and rejects source/profile changes; it cannot certify controlled brightness,
Wi-Fi/Bluetooth or physical output/volume without prepared Gate C conditions.

## 14. Invalid runs

One retained INVALID preflight; **zero measured application baseline runs**.
Reason: ISOLATED CPU precondition failed (19.2674% vs <5%). No outliers removed,
no performance figures extrapolated. Raw row:
`perf/results/audit/liteplayer/preflight/0975637126af4c54a2fbce2f4e7f7d97.json`.
Its contract hash records the preflight-time identity; the contract's explicitly
documented pre-sample Qt scheduling/signal corrections occurred before any
application performance sample. Results generator preserves both identities.

## 15. Gap analysis

No measured competitor deltas. `perf0-gap-analysis.md` lists measurement blockers
only; no P0/P1 performance attribution or optimization shortlist is invented.

## 16. Product thesis evaluation

FAST: PARTIAL/unverified. QUIET: PARTIAL/unverified. Reliable measurement of
PREDICTABLE latency/correctness is incomplete; queue UX is outside this phase.
No authorization for public performance claims.

## 17. Python / PyQt verdict

**PENDING — insufficient evidence to select KEEP / OPTIMIZE / INVESTIGATE REWRITE.**
No language/framework blocker is demonstrated. D does not justify guessing a
stack verdict or rewriting the UI. Architecture is unchanged.

## 18. Native engine verdict

**NO ACTION in PERF0.** No native performance conclusion is possible from the
available data. Existing artifact provenance must be verified before attributing
measurements to current Rust sources. No AE3 redesign is authorized.

## 19. Top bottlenecks

No measured TOP 10. Three immediate blockers: uncontrolled host load; real FLAC
missing-tag indexing errors; absent fair competitor setup/adapters. Instrumentation
A/B/build provenance/required coverage also remain incomplete.
Eager construction/backfill, polling timers and search paths are audit leads,
not proven causes or estimates of expected optimization gains.

## 20. Performance budget v1

**NOT FROZEN.** `performance-budget-v1.md` records missing inputs only. Reference
targets are hypotheses; no numeric target is adopted to fit absent results.

## 21. PERF1 recommendation and continuation

**Do not start PERF1, QUEUE-UX0 certification or architecture investigation on
this evidence.** Next is continuation of PERF0.3 on a controlled host:

1. Re-run prepared preflight with unrelated user workloads settled, without
   changing the recorded power/session configuration; use a new results directory.
2. Resolve the missing-tag metadata correctness blocker in a separately scoped
   product change; preserve corpus semantics and do not suppress the failure.
   Verify native artifact build provenance and instrumentation A/B; complete
   required LitePlayer matrix and sufficient valid samples. Full matrix ledger below.
3. Gate B: perceived TTI, visible scrolling, hidden playback, indexed-state sanity.
4. Prepare actual competitors, then request Gate A; run comparable scenarios.
5. Produce deltas, freeze evidence-based budgets, then choose A/B/C/D.

Commands and limits: `perf/README.md`. No manual approval requested for an
unprepared competitor installation. User confirmations are never inferred.

### Coverage ledger

| Requirement | Implemented / validation | Baseline evidence |
|---|---|---|
| Environment, static audit, frozen terms | yes, retained raw fingerprint | audit only |
| Deterministic 1k/5k/20k/50k corpus | generated, hashes, tests | no scan series |
| Statistics/schema/invalid aggregation | tested | no performance aggregates |
| Complete process tree accounting | observed-tree collector tested; independent short-lived-child check pending | none |
| Startup T0–T4 | opt-in Qt input hooks tested; A/B pending | 0/20 per size |
| RAM scaling | collector ready; zero-library orchestration pending | 0/10 stable observations |
| Search | 550 × three paths functional tests | 0 real-series queries |
| Scan/rescan/delete/move | production worker ready; suite change-size sweep manual | 0/5, 0/10 per case |
| Navigation | six local operations tested; remaining search/result/album-list paths pending | 0/200 |
| Queue | 11 operations tested; automatic size sweep pending | 0/500 per size |
| Scroll | documented loop proxy tested; compositor frame timestamps unavailable | no real display series |
| Idle A–D | orchestrator/progress checks prepared; resource collection integration pending | 0/10 windows |
| Hidden E / 1h playback | duration hooks, corpus-length rejection; not executed | none |
| TTFA/seek/transitions/gapless/XRUNs | output-capture and transport scenarios pending | none |
| Realistic workload | deterministic helper prepared; achieved-load validation pending | none |
| Competitors | inventory and setup schema only; adapters pending | none |
| Gate A / B / C | not reached | no confirmation |
| Power | optional raw collection; physical setup pending | none |

Validation recorded in `perf/results/audit/validation.json`. Focused product and
harness regression checks are detailed in that retained validation record. No Rust changes; Rust
tests unavailable because rustc/cargo are absent. No unrelated long soak run.
