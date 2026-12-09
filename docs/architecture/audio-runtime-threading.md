> **HISTORICAL ARCHITECTURE / NOT CURRENT AUTHORITY.** This phase snapshot describes its original scope. For production ownership, bridge, network and persistence contracts see [current.md](current.md).

# AE2.9–AE2.10: owner-thread execution

`liteplayer-runtime` is isolated orchestration, with no production Python import,
bridge, UI, playback position feed, Seek or network support.
The engine still depends only on core. Runtime depends on engine, core, FFmpeg,
audio and PipeWire; no dependency points back to runtime.

## Owners

One `liteplayer-control` thread constructs and exclusively mutates Player,
SessionController and PresentationClock. It constructs, operates and destroys one
PipeWireRuntime and its replaceable, exclusively borrowed PipeWireOutput.
The audited 1.6.9 stream flags omit RT_PROCESS: Rust process callbacks execute on
this owner loop. The SDK data-loop thread is distinct. No native owner moves
between Rust threads. One persistent `liteplayer-media` thread constructs, uses
and destroys InputContext, Packet, AudioDecoder, DecodedAudioFrame,
AudioConverter, PcmBlock and PcmProducer for one job at a time.

The ring is allocated/split on control. Its Send, non-Clone, !Sync producer is
moved once to media. Its consumer moves into the owner-thread output and is used
only in process(). PCM crosses only the existing SPSC. Channels carry no PCM,
packets or frames. Each session allocates a fresh 8192-frame stereo f32 ring.

## Event loop and backpressure

The native loop owner lease spans every output and all gaps between dispatches.
The 1.6.9 loop_queue_invoke implementation treats loop_thread==0 as an owner and
may flush work on a foreign caller. Enter/leave per dispatch is therefore unsafe
as an affinity argument even when empirical callback counters happen to match.
Runtime enters once after context/core construction, before Rust callbacks exist.
It leaves only after all outputs are gone and dispatch/output creation is retired.

Dispatch registers a temporary borrowed wake FD source (close=false), invokes the
already-entered native iterate(-1), and destroys that source before returning.
Native wait releases the mutex while retaining the owner thread identity. The C
wake callback does nothing; Rust drains hints/applies commands outside callbacks.
Native work and wake readiness share the standard bounded epoll iteration; control
handles at most 32 commands per turn. No pointer/owner moves to another Rust thread.
A diagnostic native foreign-thread check verifies owner rejection across dispatch
gaps and nested main-loop runs, without moving callback/PCM data.

After native dispatch returns, control unparks media outside process(). A full
producer parks without a timer. The std park permit preserves notification when
consumption/wake happens before park. A spurious wake is handled by rechecking
cancellation and attempting a bounded ring write. Stop, replacement and shutdown
also unpark immediately. Idle media blocks in recv; idle control blocks in poll.
There is no position ticker, periodic producer polling, callback channel send,
callback notification syscall or callback mutex. The comparison timed candidate
and its measurements are preserved in the evidence directory.

2048 produced frames prime output activation; shorter natural EOF can release
startup too. Ready means the worker constructed its native owners and the output
was constructed. Primed and Playing do not grant a presentation anchor. Silence
is not media or PresentationStarted. The output uses an explicit u64::MAX finite
execution budget until Stop/Shutdown. Producer sealing is reported independently;
this phase does not turn empty ring or EOF into product EndReached.

## Protocol and acceptance

The external sync_channel capacity is 32, the media job channel capacity is 1.
Each accepted command owns one capacity-one receipt slot. Caller-retained
completed receipts belong to the caller; runtime keeps no receipt/event history.
Source paths are bounded to 4096 OS bytes. QueueFull means not enqueued; no effect.
Stop has the same backpressure policy. A successful enqueue is distinct from the
receipt: the receipt is the single writer's logical application, not quiescence
or output start. Per-handle accepted commands retain channel order. Pending Opens
may be superseded before physical construction; only one pending specification
is retained. Generation and media epoch are never reused.

Shutdown has a coalesced sticky atomic plus wake, independent of channel capacity.
A queued Shutdown also exists. Terminal shutdown can reject queued receipts with
Closed (including receiver disconnection); it does not promise to execute every
queued command first. No unbounded urgent queue exists.

Each active job has fixed constructed/primed/done atomic slots and one terminal
result slot, carrying generation/media epoch. The terminal mutex is acquired only
after producer and native media RAII have dropped; Release done follows unlocking.
Control reads it only after Acquire done. No worker-to-control blocking send or
retry queue exists. Constructed/primed hints coalesce; their state cannot be lost
when the wake socket is full. Sources publish state before notifying; control
drains hints before consuming state. WouldBlock on notify means the peer is
already readable. An error after receiver destruction has no live recipient.

## Cancellation, replacement and shutdown

Control invalidates generation through SessionController, cancels its shared
existing token, and unparks media. Media checks cancellation around native calls
and before ring publication. An in-flight check/write race can finish only into
the old ring; the old output is closed on control, no new ring is reused, and no
worker publication can mutate Player. Native local calls remain cooperative and
cannot be forcibly preempted. Blocking local filesystem/native calls can delay
Stop, shutdown and Drop.

Output is an inner RAII scope. Its close/drop disconnects listeners/callbacks and
drops the consumer before control waits for media quiescence. A SessionResources
execution lease refuses quiescence until output is closed and media done is
published. New physical construction starts only after the old session scope
ends and quiesce_retired succeeds. Prospective resource-free logical openings
still remain behind that outer physical barrier.

Shutdown order: apply invalidation/cancel -> close/drop output -> media RAII ends
and done -> retire lease -> retire native dispatch/release loop lock -> close job sender/terminate -> media exit and join ->
close native runtime on control -> ShutdownComplete -> control exits -> outer
PlaybackRuntime joins control. No join holds the terminal mutex or a callback
borrow. Drop follows cancellation/join fallback, can block for local I/O, never
silently detaches, and ignores join errors rather than panicking.

Media job panic is caught outside FFI, after native/producer RAII unwinds. A typed
MediaPanic occupies the terminal slot and the worker exits. Unexpected exit before
terminal publication also wakes control. After output closure, control retires native dispatch/releases the loop lock,
joins the exited worker and only then certifies quiescence; it never waits forever for an
unpublishable done slot. Control panic unwinds output first, then native runtime releases its loop lock
and destroys its context before the control guard cancels/joins the independent
media worker. Media owns no PipeWire data and its ring remains owned until producer
Drop. This declaration order prevents any join while holding the loop lock. The
outer catch exposes ControlPanic
and closes ingress. Recovery within that runtime is not attempted. The first
runtime failure is retained. No panic is allowed to unwind through a C callback.

## Isolation and diagnostics

Default code has no new third-party dependency and no unsafe in runtime/engine/
core/audio. Native owners keep their !Send/!Sync markers and output lifetime loan.
Optional diagnostics add fixed counters and callback sample audits in the private
PipeWire FFI, plus caller-side CPU/allocator measurements and a core roundtrip.
They neither drive PresentationClock nor certify continuous consumption.
The core roundtrip settles deferred destruction for measurement, not playback.
No system package, scheduler, PipeWire or production Python configuration changes.

## Pending native invocation progress

Keeping the outer loop entered suppresses the normal outermost leave's queued
invocation processing after a blocking batch. The owner explicitly progresses
that queue with a synchronous owner-thread native no-op invoke after run and
output close. This preserves cleanup progress without a thread==0 callback gap.
It is not pw_stream_flush, decoder/converter flush, PCM consumption or drain.
The first owner-lease legacy cancellation run failed the historical 32 KiB
resident warm-band check (112 KiB); retained as failed evidence. Restoring queued
native-call progress passed the same unchanged gate. No threshold was widened.
The exact individual allocation behind the physical step is not attributed.


## Non-destructive pause (AE2.10)

The bounded 32-slot ingress also carries Pause and Resume. Their receipts mean
intent accepted; physical completion is explicit in Snapshot.execution. Player
stays Playing while Pausing and Paused while Resuming, so transitional state is
visible. Completed Paused requires native inactivity and the worker checkpoint
(or done for a naturally finished producer). Completed Running requires output
activation after 2048 queued frames, or a known finite EOF tail. Commands during
Opening/Ready are rejected; the first output transition cannot race an accepted
startup Pause because that contract does not accept one. Repeated intents are
idempotent, latest opposite intent wins, and cancellation dominates all revisions.
No output restart, source reopen, seek, PCM clear, decoder flush or drain occurs.

Each job has one RunGate: AtomicU64 revision/desired-pause word and AtomicU64 ack.
Control alone changes intent, publishes Release then unparks; worker checks token
first, Acquire reads desired state, publishes exact pause revision after all
initiated work returns, notifies control once, then parks. Every wake rechecks
state. Old acknowledgements cannot satisfy a new pause. An unpark permit covers
Resume-before-park and consume-before-park. Control never waits synchronously for
ack; it dispatches native work/commands until convergence. Need-prime is one fixed
atomic request: a producer crossing 2048 notifies, avoiding periodic re-prime polls.

Checkpoint policy retains bounded in-flight work on the media stack: one packet,
one decoded frame, one canonical 4096-frame block (1024 synthetic), partial ring
write offset, decoder and converter native state. No pause discards decoded media.
Checkpoints surround each native read/send/receive/convert/flush. Native calls
already entered are cooperative, with no latency promise. Only natural EOF uses
existing decoder/converter flush; Pause and cancellation do not initiate it.
Cancellation unparks and exits even if gate remains Paused, then ordinary AE2.8
RAII/quiescence/barrier and AE2.9 joins apply unchanged.

Native pause calls set_active(false) on the existing stream and sets the backend
phase Paused. The pre-existing process phase guard refuses further dequeue/fill/
acceptance even if a native process notification was already queued; no pause
flag/mutex/channel is added to process. Native state/error events remain serviced.
Already-entered callbacks finish on the same owner before a command can apply.
This certifies software publication, not the last already buffered DAC sample.

PipeWire1.6.9 set_active runs do_stop_drain, clearing draining/drained. Draining
outputs therefore reject pause before calling native code. The live edge test
halts just after real flush(true) and proves rejection without mutation. Safe
suspension/reactivation of an outstanding terminal drain is NOT certified. Runtime
still uses its prior execution budget and does not infer product Ended from EOF.

SessionController applies Pause transactionally with freeze of any anchored pure
PresentationClock. Resume does not invent an eligible horizon: an explicit media
eligibility authority must start the frozen coordinate with a fresh monotonic
anchor and a preserved bounded horizon. Isolated runtime still has no verified
source coordinate/horizon, so its position remains None. Telemetry/accepted frames
never call confirm_consumed, anchor or horizon extension. No position timer exists.

Blocking graph adds worker->park and a non-blocking control read of ack. There is
no control->ack blocking edge and no worker->control blocking send. The native
owner lease, explicit invocation progress and prepare_shutdown-before-join rules
remain mandatory. Native pause/resume errors fail/cancel/close the same session,
with no hidden retry/reopen or successful completed Pause on failure.
