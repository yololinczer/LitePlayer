# PERF0-CGROUP-FIX2A — Btrfs Write Accounting Semantics

2026-10-27, Asia/Almaty. Measurement/accounting investigation only; not PERF1.

## Semantics decision

**Policy C: retain the zero-byte read compatibility gate; do not require write
byte equality between task dirty-page and cgroup block-bio counters.** The
choice was recorded in `perf/results/perf0-cgroup-fix2a-investigation/decision.json`
before the real replays. It is based on kernel documentation, source accounting
points, repeated controlled writes and filesystem extent evidence. No fitted
tolerance, ratio, normalization or filesystem-specific correction factor exists.

The old 3,764,224 vs 1,019,904 diagnostic remains INVALID under FIX2 contract
`ce9596982fff7ef062b6c5befeb8439c8376f59f970239370d3f903e17c0f036`.
Its numerical difference is not a measure of missed child IO, and its exact
compression/cancellation/metadata/writeback decomposition cannot be recovered
from its retained snapshots. The demonstrated measurement defect was requiring
equality of semantically different write quantities. The experiments establish
compression and delayed writeback effects independently; neither is claimed as
the exclusive byte-exact cause of that old run.

## Authoritative and local references

| Counter | Increment/accounting point | Meaning and limitations |
|---|---|---|
| `/proc read_bytes` | Storage submission, documented at `submit_bio()` | Task-attributed storage reads, not bytes returned by read syscalls or page-cache hits. |
| `/proc write_bytes` | Page/folio dirtying | Page bytes charged to the dirtying task, before compression and before delayed allocation/writeback; can include metadata dirtied by task activity. |
| `/proc cancelled_write_bytes` | Accounted dirty pages cleaned without writeback, where that path calls cancellation accounting | Separate task counter; truncation may cancel pages charged to another task. Subtraction is not a universal block-byte transformation. |
| `io.stat rbytes/wbytes` | Block cgroup bio accounting | Device bytes attributed to the bio's block cgroup; not logical syscall bytes, nor media-durability/NAND-byte counters. |
| `io.stat rios/wios` | Block bio accounting | IO operation counts, including effects of splitting; not write/read syscall counts. |

[Linux proc documentation](https://docs.kernel.org/filesystems/proc.html)
explicitly distinguishes the read submission and write dirtying points.
[Linux cgroup documentation](https://docs.kernel.org/admin-guide/cgroup-v2.html)
defines the device-keyed counters and describes asynchronous writeback,
Btrfs support, inode ownership and shared-inode attribution limitations.
The [Btrfs compression documentation](https://btrfs.readthedocs.io/en/latest/Compression.html)
describes compression of extents selected by mount options/properties and
possible uncompressed extents in the same filesystem. An enabled option is
eligibility, not proof that every individual file compresses.

Retained sources are under `perf/results/perf0-cgroup-fix2a-investigation/sources/`:
original upstream snapshots, a separate `v7.2/` reference set, URL/SHA256 indexes,
and the running kernel's local `task_io_accounting_ops.h` and `.config`.
Upstream v7.2 is not claimed byte-identical to Fedora's 7.2.10 patch set. Local
headers confirm direct additions to the three task counters and enabled
`CONFIG_CGROUP_WRITEBACK`; the host experiments confirm the relevant behavior.

Relevant implementation paths:

- [`mm/page-writeback.c`](https://raw.githubusercontent.com/torvalds/linux/v7.2/mm/page-writeback.c):
  `folio_account_dirtied` charges `nr * PAGE_SIZE`; `folio_account_cleaned` updates
  the separate cancelled field. The Btrfs folio path reaches filemap dirtying.
- [`block/blk-cgroup.c`](https://raw.githubusercontent.com/torvalds/linux/v7.2/block/blk-cgroup.c):
  `blk_cgroup_bio_start` adds `bio->bi_iter.bi_size` and increments the IO count;
  io.stat reads flush cgroup rstat, rather than initiating filesystem writeback.
- [`fs/btrfs/inode.c`](https://raw.githubusercontent.com/torvalds/linux/v7.2/fs/btrfs/inode.c)
  and [`compression.c`](https://raw.githubusercontent.com/torvalds/linux/v7.2/fs/btrfs/compression.c):
  compressed extent submission uses the compressed bio size and carries cgroup
  attribution through the filesystem's writeback path.
- [`fs/btrfs/fiemap.c`](https://raw.githubusercontent.com/torvalds/linux/v7.2/fs/btrfs/fiemap.c)
  sets `FIEMAP_EXTENT_ENCODED` when extent compression is nonzero. FIEMAP is used
  read-only, without interpreting its compressed logical lengths as disk sizes.

## Filesystem facts

Raw: `matrix/host.json`, `filesystem-supplement.json`, `matrix/fiemap-supplement.json`.

| Fact | Current host |
|---|---|
| Kernel | `7.2.10-200.fc44.x86_64`, x86_64 |
| Filesystem | Btrfs, `/home`, subvolume `/home`, subvolid 257 |
| Mount options | `rw,relatime,seclabel,compress=zstd:1,ssd,discard=async,space_cache=v2,subvolid=257,subvol=/home` |
| FS UUID | `28eb0931-1b39-41ad-8b0b-28eaecf11527` |
| Mapping | Btrfs sysfs device `sda3` → partition `8:3` → disk `sda`, IO accounting `8:0`; no dm/stacked-device sum |
| Page / filesystem sector / statfs block | 4096 / 4096 / 4096 bytes |
| Btrfs nodesize | 16384 bytes |
| Device logical / physical sector | 512 / 512 bytes, as reported by lsblk |

No mount options, compression properties or benchmark file flags were changed.
Ordinary matrix writes use default inherited Btrfs semantics. The independent
direct-read positive control alone uses the existing disposable NOCOW test
fixture, permitting direct reads without compression fallback; it is not the
compression experiment or a benchmark dataset change.

`compsize -b` failed with `SEARCH_V2: Operation not permitted`; dump-super/raw
device access was also unavailable. These errors are retained, and no privileged
workaround was used. FIEMAP succeeds: each repeated compressible 8 MiB file has
64 encoded extents; the random files have unencoded extents. `st_blocks*512`
reports 8 MiB for both classes here and is **not** used as compressed physical
allocation evidence. No exact compressed-allocation byte count is asserted.

The production diagnostic's `shutil.copytree` creates private copies on this
same mount and preserves source metadata. The original validation driver
interrupted before retaining its real rescan private-file extent observations;
its temporary profile was disposed. A separate `private-copy-control/evidence.json`
uses the same `shutil.copy2` implementation, one representative of each dataset
format (.wav/.flac/.m4a), and diagnostic fsync on copies only. All three copies
have encoded extents, unchanged source hashes, inherited mount compression and
no explicit compression override. This establishes the copy method's inherited
semantics, without claiming every real copied extent is compressed. Mount
inheritance alone is not substituted for extent evidence.

## Controlled experiments

All cases are diagnostic-only scratch work, never PERF0 product samples.
`scripts/perf/investigate_btrfs_io.py` uses a fresh cgroup and pipe handshakes:
READY baseline → write/read → immediate observation → TERMINAL observation →
optional diagnostic per-file fsync → observation → worker exit → observation →
external per-file diagnostic fsync with the original cgroup still present.
No global sync, sleeps or global cache drops establish these boundaries.

Raw `/proc/io` before/after, self-reported immediate `/proc/io`, actual syscall
byte counts, cgroup brackets, all actual io.stat fields and pids witnesses are
retained. New truncate/delete witnesses additionally report fstat logical sizes
at every live boundary. Retained post-fsync files have logical size and read-only
allocation/extent evidence. Payload is deterministic: repeated `A`, or
`Random(20261027).randbytes`; no preallocation/compression override.

Each following row writes exactly 8,388,608 syscall bytes, logical size 8 MiB.
Values are READY-to-diagnostic-fsync deltas; fsync can add task/metadata work.
Cancellation is zero in every row.

| Case | `/proc write_bytes` | `cgroup wbytes` | `wios` | Extents |
|---|---:|---:|---:|---|
| compressible 0 | 8,421,376 | 299,008 | 68 | encoded |
| compressible 1 | 8,404,992 | 331,776 | 70 | encoded |
| compressible 2 | 8,454,144 | 331,776 | 70 | encoded |
| random 0 | 8,437,760 | 8,458,240 | 8 | unencoded |
| random 2 | 8,437,760 | 8,491,008 | 10 | unencoded |
| random 3 | 8,404,992 | 8,425,472 | 6 | unencoded |

This repeated class difference survives fsync, exit and a second fsync. Together
with Btrfs encoded extent evidence, **compression effect PROVEN**. The remaining
small random-write differences are not normalized away. Exact metadata byte
attribution would require tracing and is not established by these counters.

The original random repetition 1 encountered raw `io.stat = "8:0 \n"` at its
immediate-before snapshot. The old parser rejected it; the full raw observation
and error are retained. Source inspection explains this legitimate kernel state:
`blkcg_print_one_stat` prints a device prefix even when its IO vector is zero,
and omits the four fields until activity is nonzero. The new parser preserves
an explicit `{}` device vector and evaluates it as zero. Partial populated
vectors still fail. A separate random repetition 3 supplies the third complete
case; no real product diagnostic was retried.

Additional controls:

| Case | Observations / result |
|---|---|
| Small buffered, 257-byte writes | `/proc write_bytes=8,388,608`; cgroup writes 0 at terminal and after exit, 262,144 after external per-file fsync. |
| Large sequential buffered random | `/proc write_bytes=8,388,608`; cgroup writes 0 at terminal and after exit, 8,388,608 after external per-file fsync. |
| Write + explicit fsync | Six complete repeated cases above; compressed writes do not converge to task write bytes. |
| Dirty → truncate | New size witness: 8 MiB → 0; task writes 8,404,992 including fsync work, cancellation 0, cgroup writes 36,864. Earlier independent truncate: 8,404,992 / 0 / 69,632. |
| Dirty → unlink + close | File disappears; task writes 8,388,608, cancellation 0, cgroup writes 0. Reproduced twice. No fsync is claimed on the removed inode. |
| No-child read control | Four 1 MiB direct reads requested; actual task and cgroup storage reads both 3,145,728, `rios=6`. Requested bytes are not assumed equal to actual device reads. |
| Pure IO child | Fork, inherited FD/aligned buffer, four direct reads, `_exit`, wait/reap before next /proc boundary. No CPU burn or interpreter exec. Nonzero cgroup reads 3,145,728 retained. |

**Delayed writeback effect PROVEN** for buffered controls. The random control
catches up after fsync; the compressed control catches up only to its compressed
block-byte quantity. This does not prove delayed writeback explains the old
rescan difference: that old run had unchanged live/after-wait counters and no
retained diagnostic fsync of its inodes.

**Cancellation normalization NOT VALIDATED**: this Btrfs path discarded data
without incrementing the task cancellation counter. `write_bytes-cancelled`
therefore explains none of the observed cancellation-case discrepancy and is
not an accounting conversion. The generic kernel mechanism and its attribution
limits are documented independently of whether this path invokes it.

The pure-IO child PID is absent at both process boundaries, reaped before the
second; `pids.current 1→1→0`, `pids.peak 1→2`, procs root-only at live boundaries
and empty after exit. Root `/proc/io` happens to inherit its read accounting on
this kernel. No equality requirement or per-child reconstruction is imposed on
this proof. Child PSS/USS/context switches remain null/UNKNOWN; a task peak can
include threads. The previous CPU-child detection/failure tests remain intact.

## Hypothesis disposition

| Hypothesis | Evidence/conclusion |
|---|---|
| H1 dirty-page vs block accounting | PROVEN documentation + implementation points + raw controls. |
| H2 transparent compression | PROVEN repeated content classes + encoded/unencoded FIEMAP + persistent post-fsync difference. Exact old-run compressed bytes unavailable. |
| H3 delayed allocation/writeback | PROVEN in separate buffered controls; not a complete explanation of fsynced compressed differences or proven decomposition of the old run. |
| H4 metadata attribution | PARTIAL: fsync adds counters beyond payload and kernel paths permit metadata attribution. No separate metadata trace, no exact byte assignment. |
| H5 cancelled/truncated writes | Discard PROVEN, cancellation counter stayed 0; subtraction fails as a universal normalization. Old run did not record the cancellation field. |
| H6 kernel/filesystem work attribution | Documented inode/bio ownership, observed retained-group writeback after root exit; exact metadata ownership not traced. No full causal IO claim. |
| H7 boundary issue | Buffered exit is not a flush, PROVEN. No evidence that waiting alone would make the old incompatible quantities equal. No arbitrary sleep/boundary repair applied. |
| H8 collector/cgroup bug | Original numeric equality defect is in the model. Independent device-only parser bug also found/fixed by source semantics. No evidence of a cgroup byte-loss bug from this mismatch. |

## New contract and limitations

The FIX2A amendment creates a new hash in every result. Cgroup aggregate
`rbytes/wbytes/rios/wios` are observed block-device metrics over named boundaries.
`metrics.cgroup_io_observed` publishes creation-to-after-wait per-device deltas;
it is not scanner-only. `/proc` writes/cancellation remain supplementary and
mandatory. Write `byte_equal` remains visible; `equality_required=false`,
`compatible=null` accurately records non-equivalence. Read compatibility still
uses zero-byte brackets and fails closed if it does not hold on another path.

Malformed/partial/negative/duplicate counters, byte-without-operation vectors,
per-device regressions hidden by another device, stacked devices, missing
fields, CPU contradiction, observed children/escape, bad identity, failed
terminal/live PSS, residual tasks or cleanup failure remain INVALID. This
policy does not accept arbitrary corrupt accounting as a write mismatch.

Final task drain is not IO persistence or eventual writeback drain.
`eventual_writeback_complete=null` explicitly preserves that limitation. Deferred
writeback after after-wait, filesystem/kernel IO attributed elsewhere, and
shared-inode ownership cannot be reconstructed from snapshots. No post-hoc
counter stabilization or sleep is claimed to solve those limitations. If future
work requires all eventual durable bytes, it needs a separately specified
completion boundary; these metrics must not be relabelled as that quantity.

No LitePlayer/scanner/metadata/dataset/queue/audio/UI sources, production fsync,
mount options or preflight threshold were changed by this investigation.
All existing result-directory inventories are checked against the initial
session snapshot and again across validation.

## Tests and real replay

Final results and new contract/source identities are recorded in
`perf/results/perf0-cgroup-fix2a-validation/verification.json`. The validation
driver enforces: semantics decision → all targeted tests PASS → fresh <5%
preflight → exactly one DS-1000 rescan, changed=1, WARM_OS, ISOLATED,
diagnostic_only=true → only if VALID, a fresh preflight and exactly one DS-1000
full scan diagnostic. No full baseline suite, startup batch, soak, 50k matrix
or competitor run is part of FIX2A validation.

Deterministic tests replay compact retained kernel vectors for compressible,
incompressible, delayed buffered, fsync, cancellation and IO-child cases.
They also cover the exact old semantic mismatch, actual read contradiction,
counter regression, malformed io.stat, explicit empty device, impossible
bytes/operation evidence, stacked-device rejection, and all previous FIX1/
FIX2 terminal, CPU, membership, cleanup and memory checks.

## Validation result

**FIX2A COMPLETE. FIX2 COMPLETE under the new accounting contract.
PERF0.3-R1 may resume.** No baseline suite was launched as part of this task.

113 targeted tests passed, 0 failed/errors/skipped/warnings. Before the sole
rescan, all 109 then-existing tests passed; before the sole scan, 113 passed,
including four added source-guard fault cases. These are infrastructure and
diagnostic controls, not product performance certification.

| Gate/observation | DS-1000 rescan | DS-1000 scan |
|---|---|---|
| Run ID | `5cd4a8e311474268ab6ac341a38c983d` | `caceb3e3732a494b82daaddfe7d8323f` |
| Validity | VALID, diagnostic only | VALID, diagnostic only |
| Fresh preflight CPU busy | 1.994017946% | 2.124481328% |
| Correctness | changed=1, unchanged=999, errors=0 | new=1000, errors=0 |
| Terminal / final live PSS | PASS / 34,536,448 bytes | PASS / 32,716,800 bytes |
| Containment / membership before work | PASS / PASS | PASS / PASS |
| CPU task / cgroup seconds | 0.570000 / 0.567288, PASS | 0.370000 / 0.374309, PASS |
| Task / cgroup read bytes | 1,363,968 / 1,363,968, PASS | 0 / 0, PASS |
| Task dirty / cgroup block write bytes | 3,796,992 / 1,024,000, unequal diagnostic | 2,072,576 / 745,472, unequal diagnostic |
| Task cancelled bytes | 0 | 0 |
| IO policy / final task drain / cleanup | PASS / PASS / PASS | PASS / PASS / PASS |
| Returncode | 0 | 0 |

Zero reads in the warm scan are not used as nonzero IO calibration; the separate
read control and real rescan supply that positive evidence. Scanner timings
(91.014941 ms rescan, 341.971197 ms scan) are retained diagnostic observations
only and establish no baseline/performance claim.

New contract identity, identical for both diagnostics:
`afd7dc39ebe754a541b4c246a4ed0908e7a41085a2a337af80bbaf5b36219c15`.
Rescan source identity:
`cc1338277a66aac2a33bf0f30f480bbab390ff6cde9b1aed3a6067a5d1e72667`.
Scan source identity:
`128f5a4fa0284e64e9224f79ac80c2e37b496e15783ce6f0a006ce1bc97d5075`.
Full per-run provenance stays in the original result JSON; none was rewritten.
Both diagnostics use identical collector/product sources and the same contract;
the only source-fingerprint difference is the validation driver described below.
They remain separate diagnostic evidence, not a pooled baseline series.

### Validation driver interruption and continuation

After the rescan had already returned VALID, its driver hit a source-hash
assertion before saving the brief. `provenance()` includes `.lock` files under
`perf/work`; creating the private database adds `liteplayer.db.lock`, so the
transient profile changes that hash despite unchanged source files. After
temporary-profile removal, the full hash exactly matched the pre-test identity.
`source-guard-proof.json` reproduces the mechanism without invoking the scanner;
the original driver/log and pre-fix path/hash manifest are retained.

The driver was corrected to audit original source paths/content and permit only
additional `.lock` files inside its own temporary profile. Added code, modified
or removed source still fails; complete original hash equality is required after
profile removal. Four deterministic faults cover this distinction. A source
manifest audit confirms that only `scripts/perf/validate_cgroup_fix2a.py` changed
between rescan and scan. The explicit scan continuation reran tests and fresh
preflight, accepted the retained VALID rescan, and launched exactly one scan.
It did not repeat or reclassify any product diagnostic. The actual scan audit
observed precisely an empty `scan/liteplayer.db.lock`; full hash equality after
cleanup passed. A subsequent reporting-only correction selects the continuation
JUnit file for counts instead of the first test run's file; the original XML
files and logs remain the authoritative test counts.

Existing raw result inventories match the initial session inventory. Shared
dataset manifest/content hashes remain unchanged. No dedicated workload cgroups
remain. Remaining limits are explicit observed-window IO, metadata/foreign-inode
attribution, unavailable vanished-child per-task resources, and no assertion of
eventual writeback/durability. They are not new planned collector phases.

Final audit: 14 pre-existing result directories / 463 files unchanged. An empty
cgroup left from the earlier development-test interval was found separately
from both diagnostic cgroups. Its procs=[], pids.current=0, populated=0 and raw
counters were persisted in `empty-development-cgroup-cleanup.json` before an
empty-directory rmdir; no process was terminated. The final inventory contains
no remaining perf0 workload cgroups. Final post-reporting-fix validation again
passed all 113 tests (32.97 s), with current source identity
`902f8001be41ab770d1ab4c7fa47a51c680955da62d9a16735c23961768670ab`;
the two diagnostic result identities above are preserved unchanged.
