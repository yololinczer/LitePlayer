# UX-Q01.2 — playback lifecycle audit and verification

## Initial audit (2026-11-04)

- HEAD: `f7485adf555afee10539ead88284c1425353504c`. No Git remote is configured.
- Working tree was dirty before this task: `native/liteplayer-app/src/{adapter,main,ui}.rs`, `native/liteplayer-queue/src/reducer.rs`; untracked `liteplayer-queue-focus.html`, FFmpeg `full441.mp3`, `full48.mp3`, `probe_mp3_frames.rs`, runtime `eof_endtoend_probe.rs`. These are pre-existing work, not this task's changes. A binary diff was saved to `/tmp/liteplayer-uxq012-before.patch`.
- No applicable `AGENTS.md` was found in the checkout or its parent directories.
- Graphify was explicitly attempted: `list_repositories` returned `no_workspace`; `list_workspaces` returned an empty list. Indexed dependency/impact analysis is unavailable; the following audit uses current local source, not a historical graph.

## Actual contracts and event flow

`media worker (demux/decoder/converter EOF, finite summary, sealed epoch)` → `Control::natural_progress` → `PipeWireOutput::seal_media` → `Control::commit_ready` → native matched drain → `SessionController::terminal(identity, endpoint)` → `PlaybackState::Ended` → `ApplicationOwner::observe` → `QueueReducer::ended(generation)` → `Effect::Open` → native Open/bind/activate → published `SessionSnapshot` → adapter projection → Slint.

The native control owner owns playback state and runs independently of UI lifetime. `QueueReducer` alone owns occurrence order, pending and accepted occurrences, history and generation exit deduplication. The adapter translates library insertion intentions into revision-checked queue updates. Slint issues commands and renders snapshots; it must not choose an automatic successor.

Real states: `Closed → Opening → Ready → Playing ↔ Paused`, with `Seeking`, `Ended`, `Failed`, `ShuttingDown → Shutdown`. Execution barriers (`Pausing`, `Resuming`, etc.) are separate existing native states. No new state machine is needed.

Current EOF guards: matched native terminal identity (generation/stream epoch/batch), current facts, accepted generation, no pending occurrence, monotonic `last_exit`; gapless adoption consumes the old logical exit. These contracts must remain intact.

Slint sends Play Now, Play Next, Add, Previous, Next, Pause, Resume, Stop, seek and revision-addressed queue operations through the bridge. `Control::intent` rejects non-active/Ended instances with `InvalidPlaybackState`, and pause after terminal commitment with `TerminalCompletionCommitted`. Seek has independent capability/state checks. `playback_label` shows `Playback error` only for `SessionSnapshot.failure`; rejected user commands use the separate application error text. Therefore an Ended command rejection does not itself prove the historical GUI `Playback error` cause.

## Suspected defects before reproduction

- Product Pause/Resume are unconditionally translated to native pause intents even when the instance has ended. They require real-runtime reproduction before being called confirmed defects.
- Slint toggle routes Closed/Ended to library Play Now, bypassing the waiting queue. This is visible in source; a regression must drive the callback with a conflicting library selection.
- Add and Play Next already use `play: None`; EOF deduplication intentionally prevents additions after final EOF from starting by themselves. Preserve that behavior.

## Existing verification

Queue reducer tests cover history/backwalk, Play Now future order, stale/duplicate EOF, gapless adoption and revision/identity validation. Native runtime tests cover terminal identity and pause/drain races. `qualification::application_tests::headless_authority` uses the existing isolated PipeWire harness, independent FFmpeg PCM references and receipt/event/resource checks. Slint `rcg07-tests` use the testing backend for callbacks and hide/reattach. `tests/qualification/run_slint_application.py` supplies the real product/UI control-socket harness; `isolated_pipewire.Server` supplies a private owned audio daemon. The pre-existing EOF probe prints diagnostics but has no correctness oracle.

Baseline command started: `SLINT_STYLE=fluent cargo test --manifest-path native/Cargo.toml -p liteplayer-queue -p liteplayer-app --features liteplayer-app/rcg07-tests -- --test-threads=1`.

Verification results and final scope are appended below after execution.

## Baseline reproduction

- Existing queue/app baseline: 20 queue tests and 21 app tests PASS (including the pre-existing UX-Q02 work).
- Added real-runtime cases were compiled against the unchanged ApplicationOwner, then run using `run_local_prepared.one_case`, `run_headless_authority.TEST/validate` and the existing authorized `rcg07-native-slint/raw-native` evidence root. `ended-pause`, `ended-replay`, `ended-add` each FAIL with `Rejected(Native(InvalidPlaybackState))`, after a real complete A → B → C chain. Logs: `reports/rust_core/rcg07-native-slint/raw-native/ux-q01-2/before/<case>/native.txt`.
- An initial orchestration attempt used an unauthorized evidence directory and was correctly refused; the existing qualification authorization was preserved and the scenarios rerun under its authorized root.

## Product transport contract

Native `PlaybackRuntime` pause/drain validation is unchanged. At the product `SessionCommand` boundary, Pause in Ended is completed without a native intent and does not latch a paused state. Resume/Play in Ended opens the reducer's next candidate, or reopens the completed accepted occurrence if it is still in the queue. A detached final occurrence is not resurrected. Resume in Closed starts the first queued occurrence; an empty queue rejects with `QueueError::NoNext`. Pause in Closed/Opening retains the existing native rejection contract. Add and Play Next only edit the queue. Play Now remains an explicit library action. Slint's transport toggle sends Resume for Closed/Ended/Paused and Pause for active playback; library selection is independent.

## Confirmed root causes and local corrections

1. **Product Resume/Pause forwarded to a retired native instance.** Real PCM runs reproduced `InvalidPlaybackState` for Ended → Pause, Ended → Resume and Ended → Add → Resume. `ApplicationOwner::execute` now resolves product Play through the reducer's next candidate or final live occurrence and opens a new generation. Product Pause in Ended completes without sending an impossible native intent.
2. **Transport toggle used library Play Now after Ended/Closed.** The new Slint callback regression failed against the old callback (`Closed: Err(Empty)` with no library selection). The callback now sends Resume and leaves selection independent. Real product qualification additionally keeps A selected while replaying completed C.
3. **Terminal commitment race.** With the real drain completed and Ended publication held by the existing test hook, product Pause failed with `TerminalCompletionCommitted` and Resume with `InvalidPlaybackState`. The owner now treats commands on a healthy committed terminal instance as no-ops, allowing matched completion to win. Native `Control::intent` guards and native errors are unchanged. There is no retry, timer, polling workaround or output mutation in product code.
4. **Replay polluted Previous history.** A new reducer regression reproduced `[A,B,C]` history after replaying final C, instead of `[A,B]`. The shared `begin` path now records history only when targeting a different occurrence, consistent with its existing documented contract. A regression checks replay then Previous B → A and exhausted history; a real PCM scenario checks the same sequence.

## Changes attributable to this task

- `native/liteplayer-runtime/src/application_owner.rs`: product terminal/Play normalization; existing EOF and generation guards retained.
- `native/liteplayer-queue/src/reducer.rs`: same-occurrence history guard and two UX-Q01.2 regressions; pre-existing UX-Q02 edits retained.
- `native/liteplayer-queue/src/types.rs`: document existing product command meanings, no new enum or variant.
- `native/liteplayer-app/src/ui.rs`: transport callback and callback regression; pre-existing UX-Q02 UI edits retained.
- `native/liteplayer-app/README.md`: explicit Ended/Closed/terminal product semantics.
- `native/liteplayer-runtime/src/qualification/application_tests.rs`: eight new real PCM cases: ended-pause, ended-replay, ended-history, ended-add, ended-next, ended-play-now, terminal-pause, terminal-resume. Each inherits the independent PCM comparison, exact adoption sequence, exactly-once receipt/event checks and resource checks of the existing harness.
- `tests/qualification/run_headless_authority.py`: register these cases in the existing regression inventory.
- `tests/qualification/run_playback_lifecycle.py`: product scenarios built on the existing Product and isolated PipeWire helpers; no replacement test infrastructure.
- This audit/report.

`adapter.rs` and `main.rs` have no task-attributable edits: their diffs were compared byte-for-byte with the saved initial patch. No dependency, visual design, audio engine, gapless pipeline or second queue authority was introduced.

## Verification commands executed

```sh
SLINT_STYLE=fluent cargo test --manifest-path native/Cargo.toml -p liteplayer-queue -p liteplayer-app --features liteplayer-app/rcg07-tests -- --test-threads=1
cargo test --manifest-path native/Cargo.toml -p liteplayer-runtime --features diagnostics --lib --no-run --message-format=json
cargo test --manifest-path native/Cargo.toml -p liteplayer-core -p liteplayer-audio -p liteplayer-engine -p liteplayer-queue
SLINT_STYLE=fluent cargo build --manifest-path native/Cargo.toml -p liteplayer-app --features rcg07-tests
SLINT_STYLE=fluent cargo test --manifest-path native/Cargo.toml -p liteplayer-app --features rcg07-tests -- --test-threads=1
rustc --edition=2024 --test native/liteplayer-queue/src/lib.rs -o /tmp/liteplayer-uxq012-queue-before
/tmp/liteplayer-uxq012-queue-before ux_q01_2_replay --nocapture
rustc --edition=2024 --test native/liteplayer-queue/src/lib.rs -o /tmp/liteplayer-uxq012-queue-after
/tmp/liteplayer-uxq012-queue-after
python3 -m py_compile tests/qualification/run_playback_lifecycle.py
git diff --check
```

Real native runs were dispatched by inline Python using the existing `run_local_prepared.one_case(binary, case, "a-48000.m4a", "b-44100.m4a")`, with `TEST` and `validate_case` from `run_headless_authority` and every registered `CASES` entry, under the existing authorized evidence root. The current-source Rust test executable was taken from Cargo's compiler-artifact JSON, not a historical report binary. Non-ignored native runtime tests and the ignored `tests::finite_tests::native_finite_terminal_races` were executed in separate existing `isolated_pipewire.Server` contexts with `--test-threads=1`. Exact child commands, binary hashes and daemon identities are saved in each native case's `execution.json`.

Two product-runner errors were corrected during development: Stop legitimately clears native generation (`None`), and opening native generations must not be counted as confirmed musical activations before occurrence adoption. Neither was counted as a successful run. The first unauthorized native output-directory attempt was also not counted.

## Final verified results

**Status: PASS_UX_Q01_2**, within the local native PCM/X11 scenarios below. HEAD before and after: `f7485adf555afee10539ead88284c1425353504c`. No checkout/reset or commit was performed; pre-existing uncommitted work remains.

| Gate | Actual result | Evidence |
| --- | --- | --- |
| ApplicationOwner real native scenarios | **45/45 PASS**; independent FFmpeg PCM byte comparison in every case, exact activation/adoption sequence, one resolution per accepted command, restored descriptors/threads and joined workers | `reports/rust_core/rcg07-native-slint/raw-native/ux-q01-2/verified/results.json` and each case's PCM/events/resource files |
| Runtime unit regression | **71 PASS**, 24 explicitly ignored live tests; ignored tests are not counted as passes | `verified/runtime-unit.txt` |
| Existing real native finite terminal races | **1 PASS**, covering 8 pre/post-commit actions; native rejection contracts retained | `verified/native-terminal-races.txt` |
| Slint/app regression, including old UX-Q02 work | **22 PASS** | `checks/app-queue-final.txt` |
| Queue reducer regression | **22 PASS**, including both new lifecycle/history regressions | `checks/app-queue-final.txt` |
| Core/audio/engine/queue command before final history correction | **158 successful unit/integration/doc checks**, no failures; final queue correction then checked by all 22 queue tests and all 45 native scenarios | `checks/portable.txt` |
| Real Slint X11 product | **visible PASS / hidden PASS / released PASS** | `reports/rust_core/rcg07-native-slint/ux-q01-2-product-verified/result.json` and per-mode trace/execution files |
| Whitespace and Python syntax | `git diff --check` PASS; `python3 -m py_compile tests/qualification/run_playback_lifecycle.py` PASS | executed locally |

Final product command actually executed (exit 0):

```sh
python3 tests/qualification/run_playback_lifecycle.py --binary native/target/debug/liteplayer-app --label ux-q01-2-product-verified
```

Final native race command actually executed inside the isolated server:

```sh
<repo>/native/target/debug/deps/liteplayer_runtime-dda0c680792b58d7 tests::finite_tests::native_finite_terminal_races --exact --ignored --test-threads=1
```

The final product scenarios use controlled 2-second FLAC/MP3/AAC files and verify: Idle Add does not start audio; transport Play starts A; natural A → B → C; hide/release does not alter advancement; show restores C/Ended/progress/queue without replay; Ended Pause; transport replay C with A still selected; ordinary Pause/Resume; Ended Add A plus Play Next B/C yields B → C → A only after Play; Play Now preserves waiting B/C; manual Next at ≥1.7 s of a 2-second source does not double-advance on the replaced source's EOF; Add/Play Next/Play Now retain their meanings in Closed, Playing and Paused. Native `ended-history` separately verifies A → B → C → replay C → Previous B → Previous A with the PCM oracle.

Native executable SHA256: `764633e5eb623756587ce076804ebe51f024d33ed374bab53aab4f8e92f294e7`. Product executable SHA256: `759289788c19ff7135b1ceca83ec4a10e27e87221c42d2bafffe4c05f354b0cf`. Final source hashes and command/binary identities are in `raw-native/ux-q01-2/summary.json` and the per-run execution records.

## Limits and next stage

- Historical GUI **Playback error: NOT REPRODUCED**. The confirmed command rejections above were fixed, but they are not asserted to be that historical GUI failure. The healthy product scenarios require both native failure and application error to stay clear; existing missing-source and pause/resume failure scenarios also pass.
- Graphify dependency/impact results could not be obtained because this connection exposes no workspace. The source audit is explicit about that limit; no indexed graph claims are made.
- Actual tests used real Rust decoding and PipeWire output with the existing isolated null sink. Physical DAC/acoustic behavior and Wayland were not measured in this stage.
- Streaming premature EOF was not classified as normal local EOF and was not claimed fixed.
- The historical 49.48 MiB PSS / 62.41 MiB RSS p50 baseline is not remeasured or promoted to a current result. No optional Ponytail refactoring/simplification was introduced after the functional pass; there is no claimed code-size or performance win. The local review retained the existing ownership, cancellation, stale-event and terminal contracts.
- Next recommended stage: reproduce the original GUI failure and premature streaming termination with source identity, transport/decoder/device failure evidence; certify that distinct failure path without changing the local natural-EOF contract.
