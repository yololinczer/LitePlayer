> **HISTORICAL ARCHITECTURE / NOT CURRENT AUTHORITY.** This phase snapshot describes its original scope. For production ownership, bridge, network and persistence contracts see [current.md](current.md).

# AE2.6: output consumption model and frame clock

AudioClock truth source: **confirmed output consumption**. NOT ring reads,
backend submissions, decoder frames, wall clock or VLC-style position telemetry.
The implementation opens no device and changes no engine/Player state.

## Accounting and API

OutputConsumptionModel owns immutable PcmFormat, a fixed metadata FIFO and an
OutputFrameClock. Lifetime counters are u64 frames, independent of channels.
OutputSubmission::new validates media+silence with checked addition. Its private
fields represent exactly [media prefix][silence suffix]. from_fill is for full
backend acceptance; from_accepted_fill validates public OutputFill composition
and keeps only the actually accepted prefix. Preparing output is not acceptance.
The future adapter retains any unaccepted prepared PCM itself.

record_submission records accepted output without advancing the clock. Zero
submission is a no-op even when full. Nonzero full returns PendingLedgerFull
before mutation. The future single-owner adapter must check ledger headroom and
counter headroom before accepting more output; model errors never silently drop
accepted media or erase older records.

confirm_consumed(N) is a **trust boundary**: N must be a NEW FIFO consumption
delta established by a certified backend. It is not a repeated cumulative count,
callback request or acceptance event. The model cannot authenticate external
facts. Over-consumption returns ConsumptionExceedsSubmitted; zero is a no-op.
Partial confirmation consumes media then silence, including across several FIFO
records. Immutable preflight computes the full delta and checked lifetime counts
before an infallible commit. Every error preserves ledger/cursors/counters/clock.
Authoritative accounting never silently wraps or saturates.

```text
consumed = media_consumed + silent_consumed
submitted = consumed + outstanding
sum(ledger remaining) = outstanding

submitted 1000
      ├── confirmed 600
      │       ├── media 500
      │       └── silence 100
      └── outstanding 400
```

ConsumptionDelta reports output/media/silent frames for one confirmation.
OutputClockSnapshot is owned, Copy and O(1), contains format, counters, pending
count, fixed capacity and a read-only clock value. A snapshot describes one
observed model state. It does not synchronize future backend operations.
There is no duplicate underrun-event counter; AE2.5 consumer still owns demand
underrun counters. Submitted silence and consumed silence are separate in time.

## Fixed memory and ownership

Ledger is a private Box<[PendingRecord]> constructed via checked allocation.
Each record stores two u64 remaining counts, 16bytes on this host. Zeroed empty
slots plus head/count determine membership; tail=(head+count)%capacity. Drained
records become zero before reuse. Capacity1…4096 records bounds storage to64KiB;
representative256 records=4096bytes, one construction allocation measured on
x86_64. No PCM payload is held and storage never grows. No coalescing is needed.

The synchronous model has one mutable owner; methods require &mut self. It is
automatically Send+Sync using safe fields. Sync permits shared immutable access,
not concurrent mutation. No mutex, channel runtime, production thread or timer.
record_submission is O(1); confirmation performs at most two bounded FIFO
traversals; snapshot is O(1). Steady-state methods do not allocate, free,
reallocate, format/log, sleep, perform I/O or consult wall clocks. Construction
and destruction remain outside a future real-time callback. Separate validation
allocator instrumentation lives outside the workspace; audio forbids unsafe.

## Output duration and media separation

OutputFrameClock counts confirmed output frames, including silence. Its only
advance path is the model's successful confirmation. confirmed_output_duration
uses integer seconds plus u128 remainder×1e9/rate, rounded down to nanoseconds.
48000@48000=1s;24000@48000=500ms;44100@44100=1s. No float arithmetic, Instant,
SystemTime, elapsed progress or position() API exists in production clock code.

OutputFrameClock ≠ MediaPosition. Even media_frames_consumed is a composition
counter, not an authoritative source timeline. Seek, resampling, AAC priming/
padding, gapless and generation mapping remain separate future work. There is
no arbitrary reset, seek/generation record or timeout-based stall detector.
Future reconfiguration first quiesces old output, drops its model and constructs
a fresh output epoch under separately certified lifecycle ownership.

## Test-only backend and native obligation

```text
PcmBlock → PcmProducer → bounded ring → fill_or_silence
                                      ↓
                               OutputSubmission
                                      ↓
                             FakeOutput accepts
                                      ↓
                                  [DELAY]
                                      ↓
                               ConsumptionFact
                                      ↓
                           OutputConsumptionModel
                                      ↓
                              OutputFrameClock
```

FakeAudioOutput lives only in tests/support. Virtual delays are repeated reads,
not sleeps. Exact scenario: M300/S180 submitted480 leaves clock0; confirm120
gives M120/S0; confirm230 gives cumulative M300/S50/output350; confirm130 gives
M300/S180/output480/outstanding0. Media-only/silence-only, partial acceptance,
one-frame and cross-record confirmations are certified independently.

Audio callback requested frames does not automatically mean those frames have
already been consumed/heard. Accepted by backend queue != confirmed consumed.
Confirmed device consumption != acoustically heard: software cannot establish
the state of muted hardware or disconnected amplification beyond observability.
The contract is output/device consumption, never a claim that a human heard PCM.

AE2.6 proves accounting semantics only. AE2.7 must certify what a real backend
reports as consumed, derive NEW deltas and coordinate callback/queue/device
epochs before invoking confirm_consumed. This phase supplies no certified native
consumption source, physical device, engine/audio or engine/FFmpeg integration,
network, Python/native bridge, final MediaPosition or gapless playback. Stop after
AE2.6; AE2.7 is not executed. Evidence: tests/artifacts/audio_engine_v2/ae2.6/.
