# LitePlayer native workspace

This Cargo workspace is the LitePlayer application. `liteplayer-app` is the
Rust/Slint program released as LitePlayer 0.6; the other crates provide its
library, queue, playback runtime, FFmpeg decoding and PipeWire output. See the
[main README](../README.md) for building and running it, and
[liteplayer-app/README.md](liteplayer-app/README.md) for the application.

## Audio Engine v2 development history

The sections below preserve the Audio Engine v2 phase records (AE2.1–AE2.12)
as they were written. Each describes that phase's scope at the time: statements
such as "not wired into production" or "remains unavailable" describe that phase,
not the current application.

AE2.1 adds backend-independent domain vocabulary and a synchronous, deterministic
`Player` lifecycle owner. The engine processes no media bytes or real audio. Tests supply
explicit backend facts; Open/Seek intent alone never means completion.

| Crate | Responsibility in this phase | Dependencies |
| --- | --- | --- |
| `liteplayer-core` | Strong IDs/positions, playback contracts and bounded canonical PCM | None |
| `liteplayer-engine` | Player, transitions, cancellation and generations | core only |
| `liteplayer-ffmpeg` | Local AAC decode + canonical PCM conversion | core + ffmpeg-sys-next 9.0.1, avformat/avcodec/swresample |
| `liteplayer-audio` | Safe bounded PCM ring and confirmed output frame clock | core + rtrb0.4.0 |
| `liteplayer-pipewire` | Isolated finite native PCM output; AE2.7A-R session lifetime certified (PASS-C) | core + audio + pipewire-sys0.10.1 + libspa-sys0.10.1 |
| `liteplayer-python` | Reserved thin adapter to engine; marker API only | None |

Internal edges are `engine → core`, `ffmpeg → core`, `audio → core` and
`pipewire → core + audio`. FFmpeg has its raw sys dependency; audio has the independent SPSC primitive rtrb. The engine re-exports the
contracts used by its public API so a future thin adapter can depend on engine
alone. Other edges are deferred until real implementations require them.

See [the ADR](../docs/architecture/audio-engine-v2.md) for the full transition
tables, actual and approved future graphs, ownership rules and certification gate.
The [AE2.1 validation report](../docs/architecture/ae2.1-validation.md) records the
final checks; AE2.0's historical report remains unchanged.

## API and semantics

`Player::apply(PlaybackCommand)` handles intent;
`Player::observe(BackendEvent)` handles observed facts. Both return
`Result<Transition, PlaybackError>`: a state snapshot and at most one outward
`PlaybackEvent`. There is no callback, event queue or event loop.

Open enters Opening with a fresh generation; OpenSucceeded enters Ready.
Seek enters Seeking with a request ID and only SeekSucceeded restores the prior
Ready/Playing/Paused state. Stop closes the source. EOF and failures retain the
logical source for inspection but require a new Open to restart. Shutdown cancels
playback immediately, then waits for ShutdownComplete before entering terminal
Shutdown. Stale generations and stale seek requests return typed errors without
mutation. Playing/Paused are logical control modes, not evidence of audible output.

## Build and validate

From the repository root, with stable Rust/Cargo supporting edition 2024 and
resolver 3 (edition/resolver feature floor: 1.85, not a certified MSRV):

```sh
cd native
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --all-features -- -D warnings
cargo test --workspace
cargo check --workspace --all-targets
cargo metadata --no-deps --format-version 1
```

The FFmpeg crate adds one direct raw dependency (29 locked third-party packages including build/platform transitives). AE2.5 adds one SPSC dependency, bringing the workspace total to 30. Engine tests cover complete command/fact
transition tables, rejection atomicity, generation replacement, cancellation,
seek request correlation and shutdown. Public command/fact handling does not panic
on invalid input and has no wall-clock dependency.

MSRV is not established. No `rust-toolchain.toml` or CI platform is introduced.
`Cargo.lock` is intended for version control for application reproducibility;
`native/target/` is ignored. Native source/build artifacts are excluded from the
existing explicit setuptools distributions. Python packaging does not build Rust.

## Unsafe and deferred work

Core/engine/audio/Python and external tests forbid unsafe. FFmpeg denies unsafe by default and permits it only in private `ffi/*`, with unsafe-op and undocumented-block lints. Its safe modules forbid unsafe; no raw pointers are public. Owners are !Send/!Sync, non-Clone, and cleanup is RAII.

When this section was written (before AE2.7A), no production audio device/callback integration, HTTP
transport, networking, production workers or threads, Tokio, PyO3, Python extension,
real seek, VLC integration, backend selector or experimental UI setting existed yet;
later phases and the current application add them.

AE2.7A has an isolated native output component and dev-only ring-fed tone.
AE2.7A-R certifies one explicit `PipeWireRuntime`/context per native audio session
with replaceable, exclusively borrowed streams (PASS-C). Repeated contexts
retain memory in pure C too; repeated native-session recreation is not certified
bounded. The supported1200-output/1200-drain lifecycle plateaus and final drop
cleans owners, FD, threads and probe graph objects. This remains an isolated
backend without engine/Python integration or a continuous consumption clock.
See [the lifetime policy](../docs/architecture/pipewire-runtime-lifetime.md) and
`tests/artifacts/audio_engine_v2/ae2.7a-resource/report.md` at the repository root.
The AE2.7A report preserves the original STOP as historical evidence.

AE2.7B continuous consumption remains STOP. Owned native timing snapshots are
diagnostic only; graph ticks and queue/converter timing have no certified A/B
mapping into the application consumption ledger. OutputFrameClock is not
connected to PipeWire. See [the continuous-clock audit](../docs/architecture/pipewire-continuous-clock.md).

AE2.7C defines source/media/output/presentation truth separately. Core keeps the
existing MediaPosition API with precise integer nanosecond storage, signed source
timestamps and distinct duration/media-epoch primitives. Engine exports a pure
injected-time PresentationClock bounded by explicit playable-media grants; it is
not wired to Player, output or Python. No timers or native consumption mapping.
See [the time-model ADR](../docs/architecture/audio-time-model.md).

See [the FFmpeg boundary document](../docs/architecture/ffmpeg-wrapper.md) for the local-only safe API, ownership, compile/header-runtime policy and build prerequisites. Native builds additionally require system FFmpeg headers/pkg-config/linker files, C compiler and libclang for bindgen. Ordinary Python installation/launch requires none of these.

On this certification host, libclang already exists in the user-site libclang 18.1.1 distribution; the build uses command-scoped `LIBCLANG_PATH` and `BINDGEN_EXTRA_CLANG_ARGS` pointing to installed GCC system includes. See the report build_environment artifact for exact paths. No host-specific paths or package installers are added to Cargo configuration.

Fixture tests use stored synthetic bytes and linked libraries, without FFmpeg CLI or internet. The inspect example drains encoded packets only: `cargo run -p liteplayer-ffmpeg --example inspect -- /path/to/local.m4a`.

## Local AAC decoding (AE2.3)

AudioDecoder::from_stream copies AAC stream parameters into an independent context. send_packet returns Accepted/NeedDrain; receive_frame returns FrameReady/NeedInput/Eof. After demux EOF explicitly flush and drain decoder to EOF. Packet may clear/drop after accepted send; DecodedAudioFrame owns reference-counted buffers independently of decoder/input. Public access is metadata only, not sample slices. Decoder/frame are !Send/!Sync and native decoder threading is disabled. AE2.3 did not add conversion/output; AE2.4 below adds isolated canonical PCM conversion.

`cargo run -p liteplayer-ffmpeg --example decode-inspect -- /path/to/local.m4a` is a dev-only diagnostic. It is not Python runtime/packaging. See AE2.3 report and ffmpeg-wrapper.md for observed AAC priming/padding, filtering, flush, lifetime, stress and unsafe inventory.

## Canonical PCM conversion (AE2.4)

PcmFormat/PcmChannelLayout/PcmBlock live in core, without FFmpeg types. PcmBlock owns initialized f32 interleaved memory, fixed capacity <=32768 frames (256 KiB stereo); default4096 frames (32 KiB). Samples are L0 R0 L1 R1…; length=frames×channels. Rate is explicit and nonzero, not fixed48k. PCM is Send+Sync, non-Clone, and outlives all native resources.

AudioConverter preserves Mono/Stereo layout; other layouts are typed unsupported. Its rate envelope is8–192kHz; only48→48 and44.1→48 are certified here. Native SwrContext is uniquely RAII-owned, !Send/!Sync; no engine/output integration exists. Modern AVChannelLayout owners uninit on every exit. A fixed input format cannot silently reinitialize. Output size uses swr_get_out_samples (includes native delay) in per-channel frames, then checked frame×channel×f32-byte bounds. Output storage is already initialized; no Vec::set_len/MaybeUninit trick.

After decoder EOF, flush converter with null input until zero output/Drained; repeated flush is stable and new frames are rejected. No AAC priming/padding trim is performed. Conversion adds no volume/EQ/clamping or timing. AE2.4 did not include a ring; AE2.5 below adds it in the independent audio crate. libswresample defaults are used without quality tuning.

Dev-only diagnostic: cargo run -p liteplayer-ffmpeg --example pcm-inspect -- /path/to/local.m4a 48000. It reports counts/rates/flush/finite/peak diagnostics, never dumps whole PCM. Native sources/fixtures/tools remain excluded from Python distributions. See tests/artifacts/audio_engine_v2/ae2.4/report.md.

## Bounded PCM SPSC ring (AE2.5)

PcmRingBuffer lives in audio and imports only core PCM contracts plus audited rtrb=0.4.0 (no FFmpeg). Constructor fixes format and arbitrary caller capacity1…1048576frames, bounded to8MiB stereo payload. One primitive slot is one mono f32 or stereo [f32;2] frame. split consumes the unsplit owner into non-Clone Send/!Sync producer/consumer.

write_block_from(block,start_frame) reports requested/written/remaining/next_frame and Complete/Partial/Full. Full never overwrites or silently drops data; caller retains remainder and retries at the explicit offset. read_into copies only whole available frames and leaves the suffix unchanged. fill_or_silence zeroes missing frames and returns requested/media/silent accounting; consumer-local underrun counters saturate, raw diagnostic reads do not increment them. Empty ring is not media EOF; dequeued frames are not played.

Initialized safe chunk operations publish/consume whole frames, including wrap. No allocation, logging, sleeping, syscall or blocking lock in steady-state ring methods. Queue/free counts are snapshots, not synchronization promises. No concurrent clear/reset API exists; future seek may replace an old ring under engine generation ownership.

Capacity is immutable;48000stereo frames=96000samples=384000payload bytes, without hardcoding product latency. Queue/capacity duration=frames/rate, never playback position. rtrb handles shared allocation lifetime safely after either endpoint drops. Audio source remains forbid(unsafe_code); dependency unsafe is audited separately. Tests include all small wrap capacities, partial/oversized transfers, zero-fill/accounting, ten-million-frame concurrent transfer, allocation/resource checks.

Dev-only ring-inspect reports transfer throughput/accounting and opens no device. See docs/architecture/pcm-ring-buffer.md and tests/artifacts/audio_engine_v2/ae2.5/. AE2.5 included no clock; AE2.6 below adds isolated confirmed-consumption accounting. No engine/audio or Python integration, volume/EQ, gapless or networking.

## Output consumption accounting (AE2.6)

OutputConsumptionModel and OutputFrameClock live in audio/output_model.rs and clock.rs. Model format is immutable. OutputSubmission represents a backend-accepted media prefix then silence suffix, including a partial accepted prefix of OutputFill. record_submission never advances the clock; only a NEW explicit FIFO confirm_consumed delta can advance it. Ring dequeue, requests, acceptance, decoder progress and wall time are not consumption. Silence advances output clock, not media_frames_consumed. OutputFrameClock is not MediaPosition.

The single mutable owner keeps a fixed Box-backed metadata FIFO, capacity1…4096 records. A record stores two u64 remaining counts (16bytes);256records request4096bytes, one construction allocation on this host. No growing buffer, PCM copies, synchronization runtime or new dependency. Full/over-consumption/checked overflow fail before mutation. Zero submission/confirmation are deterministic no-ops. Partial confirmations consume media then silence across FIFO records; snapshot is Copy/owned/O(1), not synchronization. Duration uses integer frames/rate rounded down to nanoseconds. Safe automatic Send+Sync permits transfer/shared immutable inspection, not concurrent mutation.

confirm_consumed is a trust boundary. AE2.7 must certify native event/counter semantics, derive NEW deltas and coordinate output lifecycle. Callback request != consumed; queue accepted != consumed; even device consumption != proof of physical hearing. No native output source, device, engine integration, seek/reset/epoch ownership, media-position mapping or timeout stall detector is implemented. See docs/architecture/audio-clock.md and tests/artifacts/audio_engine_v2/ae2.6/report.md.

## Session lifetime and cancellation (AE2.8)

SessionController wraps the unchanged Player with a backend-neutral current session,
retired resource barrier and pure presentation cancellation contract. A std-only
Arc<AtomicU8> token records the first Stop/ReplacedByOpen/Shutdown/FatalFailure reason.
New Open invalidates old facts immediately; its resource factory waits for old output
quiescence. Cancel discards residual media and closes output without drain.
Natural EOF and identified terminal batches remain separate. Engine still imports core
only. Native lifetime probes are dev/test adapters, with one long-lived PipeWireRuntime
and fresh rings, not an FFmpeg-to-PipeWire pipeline or production command channel.
See [session lifetime ADR](../docs/architecture/audio-session-lifecycle.md) and
[AE2.8 evidence](../tests/artifacts/audio_engine_v2/ae2.8/report.md).

## Terminal commitment boundary (AE2.10-R2)

An asynchronous `start_batch` is owner-managed: `TerminalState::Ready` is only
a finite-budget fact. The control owner pumps bounded commands and converges
Pause/Resume before calling `commit_terminal`. Successful identified
`flush(true)` is the linearization point; `await_terminal` records that success
with the existing generation, native output epoch and checked batch identity
before another command or native dispatch. EOF, producer sealing and an empty
ring do not commit completion. The blocking diagnostic `run_batch` retains its
single-owner finite runner; it has no asynchronous command ingress.

Pre-commit Pause defers flush and preserves the same tail/session/output.
Post-commit Pause returns `TerminalCompletionCommitted` before gate, native or
presentation mutation. Resume cannot resurrect committed completion. Stop,
replacement, Shutdown and fatal failure still cancel and cross the resource
quiescence barrier without waiting for drained. Matched terminal publication
validates generation+epoch+batch; duplicate/stale facts cannot publish Ended.

The threaded local runtime still uses an execution budget and does not implement
product natural EOF/Ended or deliver presentation position. R2's finite harness
uses the real control methods, media worker and PipeWire with explicit fixture
budgets and phase-local terminal publication. It is not product playback
certification. See [R2 contract](../tests/artifacts/audio_engine_v2/ae2.10-r2/terminal-commitment-contract.md).


## End-to-end finite local playback (AE2.12)

`PlaybackRuntime` owns one control thread, one persistent media worker and one
`PipeWireRuntime`/context. `RuntimeCommand::Open(SourceSpec::Local(path))` opens a
regular local AAC source and automatically starts after 2048 canonical frames;
a shorter finite tail is sufficient. `Pause`, `Resume`, `Stop`, `Shutdown` and
`Snapshot` use the same bounded command ingress. Missing/non-regular/unreadable
paths are rejected before enqueue; metadata/decoder failures are resolved on the
media worker. Ordinary playback does not require certified Seek mapping.
`SeekableLocal { path, mapping }` retains AE2.11's explicit caller certification.

Natural completion drains the decoder, crops AAC final packet duration in the
source sample grid, drains the converter and publishes a fixed producer seal.
Only then does the output owner receive `seal_media(total_media_frames)`. Its
remaining finite budget counts accepted media separately from silence. The owner
pumps commands before committing the identified terminal flush. Matched native
drain, closed output and worker quiescence precede the one `Ended` publication.
An empty live ring is starvation, never EOF. `Ended` retains logical source,
generation, media epoch, endpoint and terminal identity; a new Open is required
for replay. Stop closes without publishing Ended.

Snapshots expose a logical `PresentationPosition`. Its normalized origin comes
from the first actual playable sample (the original signed PTS is retained in
finite accounting); certified Seek uses its actual landing. Accepted contiguous
current-epoch media grants a bounded horizon. Monotonic interpolation freezes on
Pause and horizon exhaustion. New media grants resume without starvation
catch-up. Silence contributes no horizon. Accepted media is not physically
consumed audio: graph ticks, latency and process counts are not position authority.
Missing/unverifiable timestamp grids keep position unavailable rather than
inventing source coordinates or granting arbitrary Seek support.

The current local output format is 48 kHz stereo interleaved f32. AAC-LC 48 kHz,
44.1→48 kHz, short finite sources and MP4 audio stream selection have explicit
runtime certification gates. FLAC/WAV/MP3 decoding, a production Python/native
bridge, HTTP, gapless playback, hardware consumption clocks and physical DAC
position remain outside this phase. The historical continuous-clock STOP stands.

The callback bodies remain unchanged from AE2.11. New EOF facts, sealing,
completion arbitration and presentation grants run outside callbacks. No new
production threads, dependencies, unsafe blocks or host configuration are needed.

See [the AE2.12 report](../tests/artifacts/audio_engine_v2/ae2.12/report.md) and
[validation evidence](../tests/artifacts/audio_engine_v2/ae2.12/validation.json).
Explicit diagnostic examples are `ae212_local` (requires `diagnostics`) and
`ae212_reference` (constant-space same-build sequential PCM reference). Test media,
these examples and all native sources remain excluded from Python distributions.

## AE2.13 production Python bridge

`liteplayer-python` now produces `liteplayer_native` through PyO3 0.27.2.
Python owns a unique join owner and submits bounded runtime commands through
caller-owned, nonblocking receipts. No PCM, native pointers or Python callbacks
cross this boundary. The application explicitly joins during cleanup/aboutToQuit;
construction and shutdown release the GIL. Source probing/Open run in a bounded
Qt job; the existing AudioEngine remains the MainWindow transport boundary.

AE2.14-R5 certified volume/mute, bounded preroll/canonical crop, per-source
Seek and the single process host. Entire 44.1 sources 22..30 samples are playable
but non-seekable;31+ can Seek under verified timeline evidence. Unproven
mapping never grants Seek authority. The 480-frame gain ramp and callback are
unchanged by migration.

AE2.15 adds Automatic/Legacy/Native-local policy at the Python boundary. A
read-only `inspect_local` function opens existing FFmpeg metadata/decoder owners
on the bounded Qt preparation worker, releases them before return, and creates
no PipeWire host. It uses selected-stream playable duration, not Mutagen's
priming-inclusive duration. Its result grants no Seek authority. Header/runtime
compatibility is checked passively. No new unsafe or playback pipeline changes.

Closed command state alone is not a backend handoff barrier. Python waits for
Closed plus no native output epoch, inactive output and worker_done before
starting Legacy. Fatal receipt failures join/retire the existing host on the
same bounded Qt pool; a new host is never constructed. A normal preference
change merely stops the session and keeps the host dormant.

### AE2.14-R4 process host lifetime

The production PyO3 entry permits one native host construction attempt per
process. The live host is reused for tracks and native/legacy routing. Final
explicit shutdown is joined and irreversible: `NativeRuntimeAlreadyActive`
rejects a concurrent owner; `NativeRuntimeRestartUnsupported` rejects a later
constructor, including after failed construction. Session Stop/Open remain
reusable and do not release the host reservation. Import remains passive.

This contains an attributed third-party lifecycle limitation, not a PipeWire
leak fix: on this Fedora PipeWire 1.6.9/libdbus1.16.2 configuration, module-rt
loads libdbus global locks/message caches that are abandoned when the final
module reference unloads libdbus. Diagnostic-only dbus_shutdown frees them, but
the product must not invoke process-global D-Bus cleanup on behalf of Qt/other
users. See the current section in pipewire-runtime-lifetime.md and R4 evidence.
