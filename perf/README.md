# PERF0

Status: harness foundation and functional validation; controlled baseline is
blocked by host load. Read docs/perf/perf0-certification.md before interpreting
any results. `VALID` describes one collected sample; it is never certification.
Offscreen tests, smoke and UNCONTROLLED results are diagnostic only.

Fixture validation also exposed a product metadata correctness blocker: valid
missing-title FLAC causes ERROR rows. The production corpus is kept unchanged;
worker/runner preserve the error and reject the batch. See the retained reader
reproduction in perf/results/audit. Tagged control fixtures in tests are labelled
and are never product baseline data. A controlled host alone will not close this
second blocker; it needs a separately scoped correctness fix before full import.

Use the project's `.venv/bin/python`. No root or psutil is needed for ordinary
collection. `ffmpeg`, Mutagen and the application's existing Qt dependencies
are required. No online data is used to generate fixtures.

## Recreate datasets

```bash
.venv/bin/python scripts/perf/generate_dataset.py perf/work/datasets/DS-1000 --count 1000
.venv/bin/python scripts/perf/generate_dataset.py perf/work/datasets/DS-5000 --count 5000
.venv/bin/python scripts/perf/generate_dataset.py perf/work/datasets/DS-20000 --count 20000
.venv/bin/python scripts/perf/generate_dataset.py perf/work/datasets/DS-50000 --count 50000
```

Destinations must be empty; the generator refuses to overwrite data. Each has
valid tiny WAV/FLAC/M4A library files, portable hash manifest and 550 queries
across 11 categories with expected result counts. Repeated broad queries are
intentional; manifest reports distinct query count. Cover-free corpus, synthetic
metadata (not a real artwork/codec mix). Playback is a separate 120s, 48kHz stereo
tone set. For long playback generate a **new** dataset with
`--playback-seconds 3660`; a shorter file cannot validate a one-hour scenario.
Generated datasets/work profiles are local scratch; raw evidence is retained.

## Preflight and run

```bash
.venv/bin/python scripts/perf/run_perf0.py --preflight \
  --native-dir build/lib.linux-x86_64-cpython-314 --results perf/results/new-baseline
.venv/bin/python scripts/perf/run_perf0.py --app liteplayer --scenario startup \
  --dataset 50000 --runs 20 --native-dir build/lib.linux-x86_64-cpython-314 \
  --results perf/results/new-baseline
```

No user profile is changed. A private indexed profile is created with the real
production scanner; priming launch retained as WARMUP. App exits normally after
each run. T0 and T1–T4 hooks are defined in the frozen contract, not a sleep.
GUI runs use the actual display session; no silent switch to X11/offscreen.

Other runnable scenarios: search (550 each backend/global UI/library filter),
navigation, queue (`--queue-size 100`, 1000, 10000), scroll, reload (WARM_APP),
scan, rescan (`--changed 0`, 1, 100, 1000), delete/rename 100, idle_visible,
idle_hidden, playback_visible, playback_hidden, hidden_soak, playback_soak,
power. `--runs` controls independent runs; a valid resource run requires ten stable
memory observations plus ten windows targeting at least 5s actual elapsed time
each (achieved duration is recorded, >6.25s sampler delay invalidates the run).
The run is INVALID if too few windows fit. Default long scenarios are 1800/3600s.
`--duration`, `--operations`, `--smoke` are for functional diagnostics; insufficient
samples never complete certification. Playback samples assert native identity,
visibility and continuous state/progress; source_started is only Playing proxy.

```bash
.venv/bin/python scripts/perf/run_perf0.py --suite liteplayer-baseline \
  --native-dir build/lib.linux-x86_64-cpython-314 --results perf/results/new-baseline
```

The suite is a **partial baseline runner**, not a completed certification matrix:
it does not yet sweep queue sizes and all incremental change counts automatically;
run those explicit commands above. One-hour playback, complete navigation paths,
transport/gapless output capture, cgroup child cross-check, instrumentation A/B
and competitor adapters remain required coverage. No certification can be granted
by this command alone. See the coverage ledger in the certification report.

ISOLATED preflight records five seconds of system busy CPU and fails at >=5%.
Do not run tests/generation/compiles alongside a measured batch. Existing random
browser/IDE workload is not deterministic REALISTIC_WORKLOAD. The explicit
`--mode REALISTIC_WORKLOAD` checks an isolated base then starts the versioned
two-worker/256MiB synthetic workload in perf/config/realistic.json (kept outside
the app's process tree). Fixed configuration does not claim exact achieved CPU.
Record its readiness/config with each series. `UNCONTROLLED --smoke` is strictly
diagnostic and must never rescue a rejected baseline or be compared to ISOLATED.

Optional COLD_OS: only on a dedicated controlled host, explicit root execution
and `--allow-global-cache-drop` are required; this globally syncs and drops clean
page/dentry/inode caches immediately before each run, records the action and is
never invoked with automatic sudo. Keep this series separate. WARM_OS preserves
page/app/cover caches and reopens SQLite connections. WARM_APP supports reload.

## Invalid evidence and reports

Each run records validity/reason, timestamps, commit+dirty/source digest,
contract hash, manifest hash, environment, samples for every observed process,
CPU deltas and log/probe paths. Inspect `invalid_reason`, collector completeness,
resource lifecycle gaps and GUI correctness checks. A missing child or negative
counter is not silently treated as zero. Sampled PSS peak is not lifetime peak.
Context switches are main-thread counters, not scheduler wakeup counts; network
bytes are unavailable without per-process attribution. Optional RAPL/battery
readings are raw; Gate C physical conditions are not auto-confirmed.

```bash
.venv/bin/python scripts/perf/generate_report.py \
  --results perf/results/audit --docs docs/perf
.venv/bin/python -m pytest -q tests/test_perf0_*.py
```

Report regeneration retains INVALID rows, rejects malformed evidence, separates
cache/environment/source/contract/dataset/operation strata, excludes WARMUP and
separates diagnostics. CSV includes sample counts, all required timing statistics
and variance flags. High variance requires extra samples under the contract.

Competitor commands fail closed until isolated setup, Gate A and reliable app
readiness adapters exist. Candidate inventory is in environment evidence and
perf/competitors/setup-template.json. Generic launching/MPRIS Playing is not GUI
TTI. No competitors have yet been measured. Do not install/configure against a
different corpus or silently use Wine. Native Windows work is pending.
