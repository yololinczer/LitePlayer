# RCG-01 local Prepared experiment

Run from the repository root:

```sh
python3 tests/qualification/run_local_prepared.py
```

The runner builds a **runtime unit-test executable**, starts its own hardware-free
PipeWire child with private configuration/runtime/socket, and runs 41 bounded cases.
It never starts/stops the user's audio server, imports PyO3 for playback, edits a
profile, or accesses product SQLite/settings. Python only manages child processes.

The default development build settings use this machine's existing offline Cargo
cache and libclang installation; see `BUILD_ENV` in the runner. Build output stays
in `/tmp/liteplayer-rcg01-target`. Missing prerequisites produce `BLOCKED_ENV`.

Each run gets a new `reports/rust_core_migration_gate_review/rcg01/runs/` directory;
failed runs are retained. `latest-run.json` points to the newest run. Read
`result.json`, `executions.json`, `isolation.json`, and `evidence-sha256.json`.
Only the full default run, including isolation and regressions, can emit
`PASS_SOFTWARE_LOCAL_EXPERIMENT`. Subsets selected with `--cases` and runs using an
existing `--binary` are development evidence, not a gate PASS.

The private `cfg(all(test, feature="diagnostics"))` module supplies a source-bound,
non-Clone permit at both original admission checkpoints. The actual source
inspection certificate, single-use admission, budget, decoder, readiness,
selector, native queue acceptance, promotion and retirement stay shared. Normal
and all-features library/dependency builds do not contain the authority.

`accepted.f32le` contains stereo f32 little-endian samples staged in preallocated
diagnostic storage and published only after successful native buffer queueing.
`accepted-spans.tsv` binds frames/stream epoch/handoff plan and old/new prefixes.
`reference.f32le` is sequential A then B decode using the existing standalone
reference orchestration. It shares the FFmpeg decoder/converter primitives, not
the Prepared scheduler/selector; it is not an independent AAC implementation.
Exact sample bits, frame counts, switch boundaries and resource retirement are
asserted. Stop/Shutdown cases compare an exact accepted prefix.

The recording allocation is bounded to 3,000,000 stereo frames, 32,768 span
records and one 32,768-frame staging area, allocated outside callbacks. It is
validation overhead, not part of a calibrated memory budget. Acoustic output,
real hardware scheduling and production qualification are not claimed.

Fixtures are deterministic owned AAC at 44.1/48 kHz, ordinary and short-tail,
plus an invalid AAC payload and a copied historical owned long-silence fixture
for genuine resource-budget refusal. `fixtures/local-prepared/generate.py` records
the recipe and source of the latter. `manifest.tsv` pins their exact hashes in
the test binary. Regeneration requires rebuilding/requalifying that binary.

The software experiment does not qualify the legacy profile or close V2-F01.
RCG-02 (one Rust queue/product playback authority) is a separate subsequent gate.
