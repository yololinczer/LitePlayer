> **HISTORICAL ARCHITECTURE / NOT CURRENT AUTHORITY.** This phase snapshot describes its original scope. For production ownership, bridge, network and persistence contracts see [current.md](current.md).

# ADR: Audio Engine v2 — AE2.6 output consumption model and clock

Date: 2026-10-14. AE2.0 established the isolated foundation; AE2.1 introduced the
native engine owner and pure domain contracts. AE2.2 added an independent local container/packet wrapper. AE2.3 adds
AAC decoder/frame owners without connecting the engine. Historical AE2.0/AE2.1 validation is preserved; the
current boundaries are documented in `ffmpeg-wrapper.md`, `pcm-ring-buffer.md`, `audio-clock.md` and
`../../tests/artifacts/audio_engine_v2/ae2.6/report.md`.

## Problem and decision

The current opaque playback backend does not provide production-observable
audio-output liveness. Phase 15.0.9B did not establish safe automatic stall
detection from available VLC telemetry: input activity or media position is not
proof that the output device is producing audio.

Keep VLC/Qt as the production path. Build an independent Rust engine beside it,
with no Python/runtime connection. The eventual goal is ownership of transport,
decode lifecycle, bounded PCM, output clock and observable starvation/recovery:

```text
HTTP / Local → FFmpeg → Decode / Resample → PCM Buffer → Native Audio Output
                                                   ↘ Audio Clock
```

AE2.1 handles logical control/lifecycle only. It implements no actual open,
decoding, seek, playback, EOF detection, shutdown of hardware or media simulation.
Future backends supply observed facts. Playing/Paused currently mean accepted
logical control modes, not proof of audible output. Additional output-observable
states and parity certification belong to later media integration phases.

## Ownership and crate boundaries

```text
Python Product Layer
        │
 thin adapter (liteplayer-python)
        ↓
 Player / orchestration (liteplayer-engine)
        │
 ┌──────┼──────────────┐
 ↓      ↓              ↓
Transport FFmpeg      Audio Output
          ↓              ↑
        PCM Buffer ────────┘
             │
         Audio Clock
```

This conceptual data-flow diagram does not introduce transport/media layers in
AE2.1. Transport crate placement and real resource composition remain deferred.

`liteplayer-core` defines shared vocabulary, never orchestration or implementation
dependencies. `liteplayer-engine` owns Player, state transitions, lifecycle,
generations, cancellation and coordination. Player currently owns state, active
source/generation, identity high-water marks, pending seek and shutdown context;
future Transport, Decoder, PCM Buffer and Audio Output resources belong to this
owner. No global mutable singleton exists.

`liteplayer-python` remains a thin outer adapter to engine, with unchanged marker
API and no PyO3. It must not own the state machine or compose decoder/output
resources. Engine re-exports the public contracts used by its facade so an adapter
can name these types through engine without a direct core dependency.

Python owns UI, queue, provider integrations, resolver, library, playlists and
product policy. Rust owns bytes, packets, frames, PCM, clocks, device and low-level
recovery. Decoder knows no QWidget, MainWindow, playlists, recommendations,
MPRIS or provider logic. Audio output consumes PCM only: no provider IDs, URLs or
canonical tracks. Transport knows no speakers, sample rate, audio queue, QAudio
or PipeWire. The forbidden PCM path remains Rust → Python callback/queue → Qt.

## Actual dependency graph now

```text
liteplayer-engine → liteplayer-core
liteplayer-ffmpeg → liteplayer-core
liteplayer-ffmpeg → ffmpeg-sys-next 9.0.1 (avformat/avcodec/swresample only)
liteplayer-audio → liteplayer-core
liteplayer-audio → rtrb0.4.0 (safe chunk API)
liteplayer-python    (independent placeholder)
```

Five libraries, three internal edges, two direct third-party crates (raw binding + SPSC primitive), zero cycles.
The lockfile resolves 30 third-party packages including transitive/build/platform
dependencies. The wrapper uses installed dynamic avformat/avcodec/avutil/swresample;
libavcodec supplies packet lifecycle, codec names, version diagnostics and AAC
decoding in the isolated wrapper. There is still no engine → ffmpeg edge.
No fake ffmpeg/audio/python dependency edges are added for graph preparation.

## Approved future dependency graph

```text
                    liteplayer-core
                    ↑           ↑
                    │           │
          liteplayer-ffmpeg  liteplayer-audio
                    ↑           ↑
                     \         /
                      \       /
                   liteplayer-engine
                         ↑
                         │
                  liteplayer-python
```

Arrows mean “depends on”; engine also depends directly on core. Approved edges:
python → engine; engine → core/ffmpeg/audio; ffmpeg/audio → core. Core never imports
engine, backends, Python, Qt or a network implementation. Backend → engine/python,
engine → python, and ffmpeg ↔ audio dependencies are not approved. Real edges
are added only when a later implementation requires them.

## Architecture invariants

1. Rust owns playback hot path.
2. **PCM MUST NOT cross the Python boundary during normal playback.**
3. Unsafe is forbidden by default and allowed only inside explicitly designated,
   private, separately reviewed native FFI/platform boundary modules.
4. Decoder never knows UI/provider logic.
5. Audio output never knows network/provider logic.
6. Every audio/media buffer has explicit bounded capacity. No unbounded hot-path
   Vec, channel or queue is allowed.
7. VLC remains production default until explicit v2 parity certification.
8. State derives from observable facts, not timeout-only guesses where stronger
   observations exist.
9. Cancellation and generation ownership are explicit.
10. No native backend becomes default through implicit fallback.

## Unsafe and diagnostic policy (revised in AE2.1)

Core, engine, audio, Python and external tests enforce `#![forbid(unsafe_code)]`.
FFmpeg enforces `deny(unsafe_code)`, relaxing it only for private `ffi/*`; all
safe FFmpeg modules retain forbid. It also denies unsafe operations in unsafe
functions and Clippy undocumented unsafe blocks. Each unsafe site explains its
non-null/ownership/lifetime/aliasing invariant. The broader future policy is:

- `liteplayer-ffmpeg`: private FFmpeg C FFI boundary in AE2.2.
- `liteplayer-audio`: future private platform/native audio FFI boundary, only if required.

Any further relaxation requires separate review of the designated module.
Core, engine and Python remain safe. Safe ownership abstractions surround
small unsafe modules, which document pointer lifetimes, cleanup, cancellation,
thread/callback constraints and safety invariants. `AVFormatContext*`,
`AVCodecContext*`, `AVPacket*`, `AVFrame*`, `SWRContext*` and platform handles never
escape into core, engine or Python; FFmpeg pointers do not enter audio either.

Internal errors are typed Rust errors; the future adapter emits sanitized external
errors. Current BackendFailure is a closed category (Unavailable, Unsupported,
OperationFailed), with no free-form native buffer, URL or credential payload.
Diagnostics must not log signed URLs, cookies, Authorization headers or tokens.
AE2.2 native errors preserve numeric code, operation and av_strerror description;
paths/metadata never enter error Display/Debug. No logging/tracing stack is added.

AE2.2 owners are non-Clone, !Send and !Sync; no unsafe Send/Sync implementation
exists. InputContext owns one input context; Packet owns one reference-counted
packet and may outlive the input. Stream metadata is copied into owned Rust
structures; packets expose metadata only. Input options admit only file protocol
and cap stream count at 256. The API accepts regular local Paths, including exact
non-UTF8 Unix bytes. Header/runtime versions must match before opening/allocating
owners. No raw binding type or native pointer is public. See `ffmpeg-wrapper.md`
for ownership diagrams, binding/build policy and limitations.

## AE2.1 command, fact and notification contracts

- PlaybackCommand = requested external intent.
- BackendEvent = observed internal/backend completion or fact.
- PlaybackEvent = outward lifecycle notification.

`Player::apply(command)` and `Player::observe(fact)` synchronously return
`Result<Transition, PlaybackError>`. A Transition holds the new logical state and
at most one optional event; no event queue, callback or loop exists. No wall clock,
Instant, SystemTime, sleep, timer, thread or runtime participates. Errors leave
all Player fields unchanged and carry no outward event. Public handling does not
panic for invalid input; InternalInvariant is a defensive typed error.

Open contains only `SourceId(u64)`, an opaque logical handle with no provider or
URL semantics. `MediaPosition` is a strong nonnegative millisecond media-timeline
value, not a wall-clock timestamp. Open and Seek produce intent notifications,
then wait for separate backend completion. SeekSucceeded reports the backend's
observed position, which may differ from the requested position.

Outward instance events always carry PlaybackGeneration. ShutdownStarted and
ShutdownComplete carry Option<PlaybackGeneration>: None is valid when no playback
instance is active. Backend ShutdownComplete is Player-wide and needs no playback
generation; shutdown is irreversible, so it cannot complete a later reopened Player.

## Generation and cancellation ownership

Generation identities are scoped to one Player, whose backends must route facts
to that owner; they are not global process-wide identities.
Each accepted Open starts a new nonzero PlaybackGeneration, even for the same
SourceId. Replacement is permitted from every non-shutdown state and atomically
invalidates the old generation and pending seek. Pause, Resume and Seek do not
increment it. Stop and Shutdown clear the active generation/source/pending seek;
identity high-water marks are retained, so a later Open never reuses an identity.
Ended/Failed retain the source and generation for inspection but are terminal for
that logical playback; another Open is required to run again.

Every instance backend fact is checked against the active generation before
state mutation or outward notification. Mismatch, including no active generation,
returns StaleGeneration. Stale facts never become Playing, Ended or Failed events.

A monotonic nonzero SeekRequestId additionally correlates seek facts inside one
generation. Only one seek is pending; a second Seek while Seeking is rejected.
A duplicate/old request returns StaleSeek and cannot complete/fail another seek.
No seek-generation or timeline epoch is introduced. Future backend integration
must define stronger correlation for same-generation media observations if needed;
AE2.1 only accepts EndReached as a current backend fact while Playing.

Counters use checked_next; exhaustion returns a typed error without mutation.
No wrapping/recycling/rollover policy is invented, because identity reuse would
invalidate stale-fact protection.

## State diagram

```text
Closed ── Open ──→ Opening ── OpenSucceeded ──→ Ready ── Play ──→ Playing
                     │                                           │
                OpenFailed                           Pause ←─────┤
                     ↓                               ↓           │
                   Failed                           Paused ─Resume┘
                                                               │
                               Ready / Playing / Paused ─Seek──┤
                                                               ↓
                                                            Seeking
                                             SeekSucceeded → previous mode
                                             SeekFailed    → Failed

Playing ── EndReached ──→ Ended
Opening / Ready / Playing / Paused / Seeking ── BackendError ──→ Failed
Any non-shutdown state ── Open ──→ Opening (fresh generation)
Any loaded state ── Stop ──→ Closed; Stop in Closed is a no-op
Any non-shutdown state ── Shutdown ──→ ShuttingDown ── ShutdownComplete ──→ Shutdown
```

## Full command transition table

`N` = NoSource; `I` = InvalidCommand; `X` = Shutdown error; `=` = no-op with no event.
Successful non-no-op transitions produce one notification. Seek saves the prior
Ready/Playing/Paused mode. Open always creates a fresh generation. These rows
cover every state and every command.

The table assumes available identifiers. An otherwise valid Open/Seek returns
GenerationExhausted/SeekRequestExhausted at checked counter exhaustion, without
any mutation or notification; identity reuse is never allowed.

| State | Open | Play | Pause | Resume | Seek | Stop | Shutdown |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Closed | Opening | N | N | N | N | = Closed | ShuttingDown |
| Opening | Opening | I | I | I | I | Closed | ShuttingDown |
| Ready | Opening | Playing | I | I | Seeking | Closed | ShuttingDown |
| Playing | Opening | I | Paused | I | Seeking | Closed | ShuttingDown |
| Paused | Opening | I | I | Playing | Seeking | Closed | ShuttingDown |
| Seeking | Opening | I | I | I | I | Closed | ShuttingDown |
| Ended | Opening | I | I | I | I | Closed | ShuttingDown |
| Failed | Opening | I | I | I | I | Closed | ShuttingDown |
| ShuttingDown | X | X | X | X | X | X | = ShuttingDown |
| Shutdown | X | X | X | X | X | X | = Shutdown |

## Full backend transition table

Generation validation comes first: every mismatched instance fact returns
StaleGeneration regardless of this table. `G` below means there is no active
generation; `I` = InvalidBackendEvent; `Q` = StaleSeek. Seek facts require the
matching pending request and restore its saved mode. ShutdownComplete is global.

| State | OpenSucceeded | OpenFailed | SeekSucceeded | SeekFailed | EndReached | BackendError | ShutdownComplete |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Closed | G | G | G | G | G | G | I |
| Opening | Ready | Failed | Q | Q | I | Failed | I |
| Ready | I | I | Q | Q | I | Failed | I |
| Playing | I | I | Q | Q | Ended | Failed | I |
| Paused | I | I | Q | Q | I | Failed | I |
| Seeking | I | I | saved mode | Failed | I | Failed | I |
| Ended | I | I | Q | Q | I | I | I |
| Failed | I | I | Q | Q | I | I | I |
| ShuttingDown | G | G | G | G | G | G | Shutdown |
| Shutdown | G | G | G | G | G | G | I |

## Idempotency, stop, EOF, failure and shutdown

Stop in Closed and repeated Shutdown in ShuttingDown/Shutdown are the only no-ops.
Other duplicate transport commands return typed errors. Open is never idempotent.
Stop closes the logical source rather than leaving Ready; a Stopped notification
carries the cancelled generation. No real resource close is performed yet.

EndReached is accepted only while Playing and enters Ended; logical source and
generation remain inspectable. Play after EOF does not silently seek/restart.
OpenFailed, SeekFailed and BackendError enter Failed; pending seek is cancelled.
Failed is terminal for that instance but a new Open replaces it. Seek failure is
not guessed to be recoverable without stronger backend evidence.

Shutdown immediately cancels logical playback and enters ShuttingDown, rejects
all playback commands, then accepts only the teardown completion needed to enter
Shutdown. Repeated Shutdown remains harmless; it is not a playback command.

## Real-time and future implementation policy

Async/network runtime and real-time output are separate concerns; no thread model
or “everything on Tokio” decision is made. Output callbacks never perform network,
resolver, Python/Qt calls, database access, blocking logging/mutex waits or
allocation-heavy work. Intended hot path: bounded PCM read/copy, clock update
from separately certified consumption evidence, return. Heavy synchronous logging
is forbidden. Production metrics integration for transport, decode, PCM, output
clock, underruns and recovery remains deferred; isolated accounting and validation
diagnostics exist in the native crates.
Buffering, Draining, Starved and Recovering wait for real observable signals.

## Distribution, validation and phase boundaries

Shared package metadata uses edition 2024 and resolver 3. AE2.2 adds only the raw
sys dependency in the isolated FFmpeg crate. AE2.4 adds isolated canonical PCM
conversion. No audio device, PyO3, extension,
HTTP transport, workers, runtime, Qt binding, VLC wiring, backend selector or UI
setting is added.
Python build/install/launch never calls Cargo; Rust is not loaded by Python.

Cargo.lock is intended for application version control, native/target is ignored,
and explicit setuptools distributions exclude native sources/build output.
There is no CI platform or toolchain pin. MSRV remains not established.

AE2.1 certification requires exhaustive transition/error/cancellation/stale-fact
and shutdown tests, all Cargo checks, targeted Python regressions, one final full
pytest, historical Qt lifetime, compileall and packaging/install smoke. Successful
control-model tests do not imply media/output parity or production certification.

| Phase | Scope |
| --- | --- |
| AE2.0 | Isolated foundation — completed |
| AE2.1 | Native engine + core contracts/state — completed |
| AE2.2 | FFmpeg safe wrapper — completed |
| AE2.3 | Local AAC decode — completed |
| AE2.4 | Canonical PCM normalization — completed |
| AE2.5 | Bounded PCM SPSC ring — completed |
| AE2.6 | Output consumption model and frame clock — current isolated phase |
| AE2.7 | First real audio output — deferred |

Stop after AE2.6. Do not start AE2.7 real output/native consumption certification or connect the engine to media/audio.

## AE2.3 decoder/frame boundary

AudioDecoder owns one AVCodecContext, created from an AAC stream by lookup → allocation → parameters-to-context → open. The API copies extradata/channel-layout parameters; no AVStream/AVCodecParameters pointer is stored after construction. A private Rc origin tag identifies input/stream packets without retaining the input context. Packet remains an independent owner; an accepted send references/copies its data in FFmpeg, permitting immediate clear/drop. NeedDrain means input was not accepted and must be retried after receive.

DecodedAudioFrame owns one reference-counted AVFrame and can outlive decoder/input. Receive validates sample rate/count/layout, native data pointers, buffer references and byte bounds without producing sample slices. Native planar formats remain planar; DecodedAudioFrame is not LitePlayer canonical PCM.

```text
InputContext → encoded Packet → AudioDecoder (AVCodecContext)
                                      │ receive
                                      ▼
                              DecodedAudioFrame (AVFrame)
```

AcceptingPackets → accepted null flush → Flushing → receive EOF → Drained.
Normal send after accepted flush is rejected. Repeated flush/EOF are deterministic; send EAGAIN means NeedDrain, receive EAGAIN means NeedInput. Demux EOF never substitutes for decoder EOF. Exact header/runtime checks remain in all public constructors. Decoder thread_count=1/thread_type=0; all four native resource owners are !Send/!Sync, with no unsafe trait implementation. All new unsafe remains private ffi/*; decoder.rs/frame.rs forbid it. Full lifecycle/fixtures/stress and production isolation evidence is recorded in tests/artifacts/audio_engine_v2/ae2.3/.

## AE2.4 backend-neutral PCM contract

PcmBlock:

- owned Rust memory
- f32
- interleaved
- explicit sample rate
- explicit channel layout
- frames are per-channel time units
- total samples = frames × channels
- no FFmpeg lifetime dependency

PCM types live in liteplayer-core. PcmFormat uses NonZeroU32 rate and PcmChannelLayout::Mono/Stereo; no backend enum/error/pointer is imported into core. PcmBlock has fixed initialized Box<[f32]> capacity with MAX_PCM_BLOCK_FRAMES32768 (256 KiB stereo), default4096 (32 KiB); checked sizing and length updates preserve the invariant. It is Send+Sync, non-Clone; no unsafe trait implementation. Chunk duration is frames/rate, not a media PTS or clock.

```text
AVPacket → AudioDecoder → DecodedAudioFrame (FFmpeg-native FLTP)
                               ↓
                  AudioConverter / libswresample
                               ↓
                  PcmBlock (Rust-owned F32 interleaved)
```

Converter is synchronous and !Send/!Sync. Input rate/format/layout is fixed; changes return InputFormatChanged, never silent reinit. Mono/Stereo are preserved without remix; other layouts/unknown sample formats are typed unsupported at construction. Converter rate envelope8–192kHz bounds native ratios; certification covers48→48 and44.1→48. No new third-party crate, only swresample feature and ffmpeg→core edge. No engine→ffmpeg edge.

Capacity is swr_get_out_samples(input_frames), the documented next-call upper bound including rate conversion and delay. Units are frames/samples per channel; total Rust samples=capacity×channels and bytes=samples×4, checked and bounded before writing. It does not infer output length from PTS or allocate a new block per frame.

AcceptingFrames → first actual null-input flush → Flushing → zero output → Drained. Demux EOF → decoder null flush → all remaining frames converted → decoder EOF → converter null-input flush until Drained. Normal input is rejected after flush starts; repeat flush is stable. No priming/padding trim is performed.

AE2.4 included no playback queue or ring buffer; AE2.5 below adds isolated buffering. No timing. No volume. No EQ. No gapless trim. No audio output. No network. No Python/native bridge. See the AE2.4 evidence report for interleave/ratio/flush/lifetime/stress/packaging checks.

## AE2.5 PCM buffering boundary

Audio imports backend-neutral PcmFormat/PcmBlock from core and an exactly pinned audited realtime SPSC primitive, rtrb0.4.0, with no FFmpeg/async/output dependency. Producer and consumer are unique non-Clone Send/!Sync handles over a fixed shared allocation. Mono slot=f32, stereo slot=[f32;2]; every publication/consumption advances whole frames by type. No ring thread is created by production code.

```text
AudioConverter (separate crate, future composition only)
        │ PcmBlock
        ▼
   PcmProducer
        │
  bounded PCM ring
        │
   PcmConsumer
        │
 future AudioOutput
```

Fixed format/capacity; no conversion, overwrite, silent drop, allocation in steady-state or concurrent reset. Partial writes report explicit continuation offset; raw reads return available frames, output-demand fill zeroes shortages with consumer-local saturating accounting. Queue snapshots are observations; transfer results determine actual media movement. Empty ring != EOF; dequeue != playback.

Future callback intent: consumer.fill_or_silence(output) → update AudioClock from separately certified consumption evidence → return. AE2.5 implemented buffering/fill only; AE2.6 below adds isolated accounting and its output frame clock. No audio callback/device is implemented. Full ring contract, primitive review and evidence:pcm-ring-buffer.md and AE2.5 report.

## AE2.6 confirmed output-consumption truth

OutputConsumptionModel owns an immutable output format, fixed single-owner metadata FIFO and OutputFrameClock. All lifetime frame counts are u64 with checked arithmetic; failures preserve all records/cursors/counters. A submission is accepted media prefix + silence suffix; confirmations can partially consume one record or cross several records FIFO. Zero operations are no-ops. Snapshot is owned/Copy and observes one state, not a synchronization primitive. No new dependencies or changes to the certified PCM ring.

AudioClock truth source: confirmed output consumption. NOT ring reads, backend submissions, decoder frames, wall clock or VLC-style position telemetry.

Audio callback requested frames does not automatically mean those frames have already been consumed/heard. Accepted by backend queue != confirmed consumed. confirm_consumed(N) is a trust boundary: N is a NEW FIFO delta, not a replayed/cumulative report. AE2.7 must separately certify what native event/counter means consumed before using it. Its adapter must ensure ledger headroom before acceptance, retain any unaccepted prepared suffix, derive valid deltas and quiesce old output before replacement. Confirmed software/device consumption does not prove human hearing (muting, disconnected amplification, hardware beyond software observability).

```text
PcmRing → fill_or_silence → OutputSubmission → FakeOutput accepts
                                                ↓
                                             [DELAY]
                                                ↓
ConsumptionFact → OutputConsumptionModel → OutputFrameClock

submitted1000 = confirmed600 + outstanding400
confirmed600 = media500 + silence100

OutputFrameClock ≠ MediaPosition
```

FakeOutput is test-only. OutputFrameClock counts confirmed output frames including silence. MediaPosition additionally needs source timeline, seek, resampling, priming/padding, gapless and generation mapping. None is inferred here. Integer output duration is frames/output rate, rounded down to nanoseconds. No stall timeout, arbitrary clock reset, Player state changes, device, engine integration, native consumption source or AE2.7 implementation. See audio-clock.md and AE2.6 evidence.
