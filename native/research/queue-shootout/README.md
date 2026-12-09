# NUI-02D0 isolated order-store experiment

This crate is a separate Cargo workspace. It neither depends on the audio engine
nor participates in the product workspace. It cannot raise native admission or
replace `QueueReducer` in the running application.

Build and check without changing product dependencies:

```sh
cargo test --manifest-path native/research/queue-shootout/Cargo.toml --locked --offline -j 1
cargo build --manifest-path native/research/queue-shootout/Cargo.toml --locked --offline --release -j 1
```

Copy that executable before building `--features count-alloc`. The first binary
measures latency without the counting allocator. The second measures Rust
requested allocations/live/peak bytes. SQLite's C allocator is measured separately
with `sqlite3_status64`; it is not counted as Rust heap memory. RSS/PSS include
the generator's input, the store, libraries and allocator retention. They are not
the isolated store's memory charge.

The self-sampled FD count includes its transient `/proc/self/fd` directory
descriptor. Source-lifetime FD deltas cancel that observer descriptor; the
production resource runner samples the child externally and has no such offset.

```sh
python3 tests/qualification/run_queue_architecture_shootout.py \
  --binary /absolute/path/to/timing-binary --out /tmp/shootout-timing \
  --kinds vec,chunk1024,sqlite
```

Every entry preserves the 128-bit occurrence ID and contains two 32-bit handles,
one for source identity/access metadata and one for insertion provenance. Duplicate
source handles are legal; duplicate occurrence IDs are rejected. These are logical
order projections, not complete production queue entries. The source/provenance
tables, credentials, source leases and audio resources are outside this experiment.
The measured 24-byte entry must not be advertised as their total memory cost.

Candidates:

* `vec`: contiguous storage, linear ID lookup, direct positional access.
* `chunk128`, `chunk256`, `chunk512`, `chunk1024`: small vectors with cumulative
  block ends. Positional selection uses binary search. Edits reindex block ends;
  they are **not** logarithmic worst-case edits. ID lookup remains linear.
* `sqlite`: a real file, WAL, `synchronous=FULL`, 2 MiB requested page cache.
  `rank INTEGER PRIMARY KEY`, unique 16-byte `id`, source/provenance handles.
  Initial integer ranks are spaced by 2^32. Insertions subdivide a gap. Exhausted
  gaps cause transactional rank compaction, with a temporary indexed ID/rank
  table and a collision-free two-phase rank update. `OFFSET` and counting the
  rank of an ID are linear work, not order-statistic indexing. Every edit, including
  a move that removes and reinserts a range, has one enclosing transaction.

`micro` measures the order structure with equivalent input creation and SQLite
transaction costs. `contract` is a **research cost proxy**, not an implementation
of production NUI-02B1. It adds revision/counter checks, identity/provenance
validation, full validation snapshots and bounded inverse metadata (8 records /
64 KiB). Its fence includes accepted occurrence/generation/epoch/source revision,
pending occurrence/intent/generation, native generation/epoch and exits. It owns
no playback state machine. It has no authorization, source restoring Undo, waiting
classification, history, native prepare tokens or owner publication. Production
regression tests must be reported separately.

The proxy's inverse stores the changed span, whereas production B1 reorder
metadata stores the full ID order. Their charge/Undo availability can differ on
a short reorder of a large queue. This is not an exact production B1 contract
benchmark. It compares identical research semantics between stores only.

Timing excludes restoration to the starting logical order and journal reset.
Local inverses restore edit samples; full replacements restore shuffle/mixed
samples. SQLite's physical ranks, WAL and warm page cache can evolve, so samples
are warm, serial observations rather than independent process trials. All input
identities and operations are deterministic. Source handles repeat every 97
entries and origin handles every 7 entries. Shuffle seed is `0x02d0`.

Operations cover single/batch append, single/scattered removal, adjacent/far/end
moves, a group of eight, positional/ID lookup, windows of 50/500, full snapshots,
shuffle, restoration, journal Undo and a sequence of 256 mixed moves. In the micro
suite, Undo necessarily exercises the same research journal as contract Undo.
The mixed benchmark is a dependent edit stream, not 256 independent latency trials.

Large/durable operations deliberately have fewer samples; inspect raw rows for
actual counts. A 1001-sample warm far-move row does not establish a system p99 or
a p99 across independent native runs. Never combine instrumented timings with
the uninstrumented timing results.

Correctness uses a separate slow VecDeque/BTreeSet model, three fixed seeds and
3000 operations per seed per candidate, comparing order, metadata, lookup/window,
revision and rejected-state preservation after every step. Additional tests cover
fence invalidation, token rejection, counter exhaustion, SQLite compaction,
rollback and close/reopen recovery. This is neither native admission nor audio
qualification at 100k/1M.

The supplemental `mixed-check` mode uses a pre-generated, fixed-seed sequence of
append 1/10, remove 1/10, occurrence replacement and single/group moves. It
compares the full order with a reference after every step, excluding that check
from operation timings and allocation counters. The runner's `--mode mixed-check`
selects 1000 steps at 256/1k/10k, 256 at 100k, 128 at 500k and 64 at 1M. Its raw
per-step timings and total operation time are separate from the primary grid's
256-move sequence. They do not establish independent-sample percentiles.
