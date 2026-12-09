# AE2.8 — playback session lifetime and cooperative cancellation

Status: implementation and native certification are isolated from Python playback.
AE2.8 specifies lifecycle and cooperative cancellation semantics.
AE2.9 chooses actual execution/thread ownership. No worker pool, async runtime,
channel architecture or native song playback is introduced here.

## Ownership and existing contracts

```mermaid
flowchart TD
    E[Future serialized engine owner] --> P[Player: logical state / checked PlaybackGeneration]
    E --> L[SessionController: current slot / retired resource barrier]
    L --> S[PlaybackSession: generation / source / fresh media epoch / token]
    L --> C[Pure PresentationClock: injected time / bounded media grant]
    S --> R[Unique SessionResources bundle]
    R --> I[Local InputContext / Packet / AudioDecoder / owned frame]
    R --> V[AudioConverter / owned PcmBlock]
    R --> Q[Fresh PCM producer / consumer]
    R --> O[Per-session output / NativeOutputEpoch / sealed batch identity]
    E --> RT[Long-lived PipeWireRuntime]
    O -.exclusive lifetime loan.-> RT
```

The generic bundle has one narrow `SessionResources::quiesce` contract, not a
backend framework. The engine still imports core only. Native owners are independently
certified in test adapters: FFmpeg plus engine/audio in a standalone evidence harness,
and actual PipeWire callbacks/close in private test instrumentation. No engine to
FFmpeg/PipeWire production edge, Python bridge or automatic runtime setup exists.

Inspected: Player apply/observe/failure/seek/shutdown; core generation/event IDs;
InputContext local whitelist and finite read; Packet reuse; decoder send/receive/null
flush and independent copied codec parameters; owned frame; independent SwrContext;
immutable-capacity non-Clone SPSC endpoints; PipeWireRuntime exclusive output loan;
Owner construction guards, callback context, hooks, leases, close/Drop, epoch allocation;
AE2.7C PresentationClock and source/media/native epoch distinction.

`Player` is authoritative and its body remains unchanged. Its direct `observe`
continues returning stale-generation errors. The SessionController envelope drops
stale facts before calling Player, so those errors never become product failures.
`SessionPhase` describes resource ownership, not PlaybackState. Constructing can
coexist with logical Opening; Failed/Closed/ShuttingDown can coexist with a retired
Cancelling bundle. Natural Ended retains logical source/generation in Player but has
no current publication owner; its resource bundle is retired until actual teardown.
Quiescent is assigned only after successful resource cleanup, immediately before
removing the retired slot. No observable fake quiescence while native work remains.

## Identities and ordering

PlaybackGeneration changes on each accepted Open, including reopening the same
SourceId; Stop and Shutdown remove Player's current generation. FatalFailure removes
the current publishing session while retaining Player's Failed logical source for
inspection. Natural Ended likewise has no publishing session. Generation increment
and MediaTimelineEpoch increment are checked before mutation; exhaustion cannot cancel
the old session or wrap. Fresh source Open gets a fresh media epoch even if never Ready.
Output recreation alone need not change the source media epoch; its implementation
is deferred. Nonzero native epoch is bound once by the real output creation fact.
Terminal completion matches generation + native epoch + sealed batch identity.
Wrong/stale native errors, media epochs, terminal batches and seek completions cannot
alter the new session. Source PTS and native clocks are not introduced as authorities.

Ordering is deterministic serialized command/fact order. Stop/Open/Shutdown first:
late End/failure is ignored. Valid terminal first: one Ended; a later explicit Stop
still produces its existing Stopped transition, or a new Open its own Opening. These
are distinct user transitions, not duplicate delivery of one terminal event. Duplicate
Ended/Failed/Stopped/ShutdownComplete facts cannot reapply a completed transition.
ShutdownComplete is not exposed through the generation fact gateway; only the final
shutdown method emits it, after retired cleanup and successful runtime-close action.

## Cancellation primitive and checkpoints

Token representation is `Arc<AtomicU8>`: 0 active, four typed nonzero reasons Stop,
ReplacedByOpen, Shutdown, FatalFailure. Strong compare_exchange first reason wins;
repeated requests cannot overwrite it or wrap. Token is Send + Sync + Clone by Rust's
automatic traits. One allocation on creation; cloning, checking and cancellation
allocate nothing. Acquire/AcqRel provides visibility, not a transaction around a native
call or media publication. Native owners retain their existing !Send/!Sync confinement;
no unsafe impl or worker architecture is added. Token sharing is certified with one
short joined test worker; native work remains on its owner thread.

Accepted owner commands invalidate the old publishing slot and revoke presentation
before any further source/producer action is permitted. Resource construction runs
only through the barrier-gated factory. Partial acquisitions remain local RAII owners
until success. A factory cancelled during a native operation discards its result; a
successful cancelled resource result is quiesced rather than installed, and cleanup
failure retains the barrier. An error after token cancellation is never OpenFailed.
A direct worker token request makes all publication gates ineligible immediately;
the serialized command owner still supplies the logical Stop/Open/Shutdown transition.
A token check alone does not define a concurrent publish/cancel protocol: AE2.9 must
serialize final publication and intent processing, or certify its ordering explicitly.

| Layer | Mandatory cooperative checkpoints / action |
|---|---|
| Source | before local open/read, after return before metadata/error publication |
| Decoder | before/after send; before receive and before frame publication |
| Converter | before convert and before PCM publication; check before natural flush |
| Producer | before each bounded write and between partial/full retries; cancel exits without waiting for slots |
| Output | owner stops submissions, exits current native operation then closes/disconnects/drops output; no callback token locks/allocations |

Cancellation cannot preempt a blocking native call and gives no wall-clock Stop bound.
An already-entered operation may finish, but its returned result is discarded when
cancelled. FFmpeg supports regular local files only; no network interrupt callback,
network cancellation or stalled I/O certificate exists. Future asynchronous publication
needs its own serialized final gate; this phase does not claim atomic check-plus-submit
across arbitrary threads. Test timeouts detect hangs, never define semantic completion.

## Replacement, Stop, failure and shutdown

Open B immediately creates logical Opening B and cancels A with ReplacedByOpen. A's
resources move into the retired slot. B has a fresh token and epoch, but its factory
cannot execute until `quiesce_retired` succeeds. Replacing a prospective Opening B
with C before A finishes cleanup discards B's resource-free token and preserves A's
barrier. There is at most one resource-bearing session. Only cleanup may access A.
Late cleanup is an internal owner action, never a BackendEvent and never a reactivation.

Stop cancels, clears current publishing generation and presentation anchor, then the
existing Player becomes Closed and emits one Stopped when applicable. Repeated Stop
has no event; it never double-drops. Failure emits one existing Failed and cancels
production with FatalFailure; subsequent failures are stale. Cleanup failure is a
separate SessionError::Quiescence, never a replacement product error. Retain resources
and deny the factory/final shutdown until cleanup succeeds; never pretend safety.
Shutdown is terminal: invalidate/cancel current, ShuttingDown, quiesce retired resources,
close final runtime, then ShutdownComplete. Repeated Shutdown produces no duplicate
public transition. Resource destruction itself never emits events.

## Teardown order and actual native lifetimes

1. Invalidate old publication owner/generation and request typed cancellation.
2. Clear presentation and pending terminal identity; no old eligible grant survives.
3. Stop source, decoder, converter and producer work at the next cooperative checkpoint;
   discard results returned after cancellation, including residual media.
4. Stop owner loop/native operation, with no outstanding dequeued buffer lease.
5. Close output: valid=false; disconnect stream; remove stream hook; destroy stream;
   destroy action/timer sources; remove output's core hook. Current implementation
   delivers callbacks on the same owner loop and has no RT_PROCESS concurrent callback.
6. Drop the output: boxed callback/context and its consumer are dropped only after
   native stream/hooks/sources cannot invoke it. `close()` alone keeps the callback
   box until Drop, so release the whole output loan before creating its replacement.
7. Drop producer/ring and any unpublished PcmBlock. Each new source receives a fresh
   ring allocation. Never clear/reset a ring concurrently or share old endpoints.
8. Drop converter, owned frame, decoder, reusable packet, input. Current decoder copies
   codec parameters and is independent of input; converter and owned frame have their
   own native ownership. This explicit order remains conservative and unambiguous.
9. Mark retired session Quiescent and drop its bundle; replacement factory may proceed.
10. Only on final native/engine shutdown: core disconnect, context destroy, main loop
    destroy, balanced pw_deinit. Normal Stop/Open/EOF never recreate the runtime.

FF-only adapter has no output callback, so its consumer can be dropped directly at
step7. PipeWire close is idempotent; its existing Drop calls close. Bundle Drop provides
non-panicking RAII fallback without events; all adapter destructors obey this requirement.
The trait is an implementor contract, not a claim that Rust can enforce arbitrary
third-party destructor behavior. Native quiescence is independently measured using
existing owner counters and bit-level audits. No callback may retain a pointer to a
freed context. Already queued device media may physically produce a tiny tail:
certification is stream disconnection/no surviving app submissions or callback ownership,
not instantaneous DAC silence or acoustic measurement.

## Natural EOF versus cancellation

| Natural completion | Cancellation |
|---|---|
| demux EOF, decoder null flush, decoder drained | no EOF fiction, no decoder flush |
| converter flush, residual media retained | residual media discarded, no converter flush |
| producer sealed, native terminal batch identified | producer revoked; old ring discarded |
| matched finite output drain if required for this batch | disconnect/drop without waiting for drained |
| explicit logical endpoint produces Ended | Stop/Open/Shutdown/Failed follows its own Player transition |
| optional owner cleanup after Ended | immediate retired cleanup barrier |

If Stop interrupts an already-started natural terminal wait, discard its identity,
disconnect and do not wait for drained. An earlier natural `pw_stream_flush(true)` may
have occurred before Stop; cancellation itself never calls it. A stale drained cannot
complete a replacement generation, even if its batch number coincides.
`drain required on cancel: NO`. Empty ring is neither EOF nor completion.

## Presentation policy

Engine policy on Stop/source replacement/Shutdown/failure is clear/unanchor, keeping
last retired epoch so old anchors cannot be restored. No UI display-position policy
is invented. New Open reserves a fresh source media epoch; old anchors and grants
cannot migrate. SessionController owns a pure injected-time PresentationClock test
composition; production Player and the Python/native runtime do not feed it. Native
callback demand, queue acceptance, terminal delta and AE2.7B diagnostic timing never
advance it. No continuous PipeWire consumption clock is connected.

## MUST NOT rules

| Prohibited | Enforcement |
|---|---|
| cancel flushes media to completion | checkpoints discard + RAII teardown, separate natural path |
| Stop requires drained | disconnect/close path and live pending-wait cases |
| old generation publishes after invalidation | current+token gate before Player/media/presentation/native facts |
| old ring reused by new session | unique immutable-capacity endpoints; fresh generation patterns |
| Drop emits playback events | resource-only destructors, no event sink |
| cleanup completion reactivates stale generation | separate retired slot, no cleanup BackendEvent |
| replacement overlaps outputs | factory barrier plus exclusive runtime output loan |
| cleanup failure falsely reports quiescence | keep retired resources and return internal cleanup error |

## Evidence and limits

See tests/artifacts/audio_engine_v2/ae2.8 for reproducible locked/offline Cargo gates,
100k+ model operations, deterministic race/stale matrices, acquisition fault injection,
real partial FFmpeg cancellation/conversion and actual native PipeWire replacement.
The PipeWire test-only owner-yield checkpoints occur after queue acceptance, before
natural flush, and after successful natural flush while drained is pending. They quit
the existing owner main loop and gate test callbacks until explicit existing close/drop.
The batch runner's expected missing drain result is a harness return, not a product
failure. Production run_batch remains blocking/finite; no production live command
channel is implied. These hooks add no unsafe, lock, allocator or production token polling.

No final threading architecture. No real FFmpeg → PipeWire song playback.
No continuous PipeWire consumption clock. No runtime PresentationClock integration.
No pause/resume implementation. No seek implementation. No network cancellation.
No Python/native bridge. No gapless implementation. Next phase, only after COMPLETE:
AE2.9 — Threading & Execution Architecture; not executed here.
