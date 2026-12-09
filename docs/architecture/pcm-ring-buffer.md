# AE2.5: bounded safe PCM SPSC buffer

Ring contract:

- bounded
- SPSC: exactly one producer and one consumer
- fixed PcmFormat from backend-neutral core
- capacity measured in frames
- no automatic overwrite or silent drop
- partial writes with explicit continuation offset
- partial reads
- no allocation in steady-state
- non-blocking
- empty != EOF
- dequeue != playback

## Ownership and API

PcmRingBuffer::new(format,capacity_frames) validates sample/byte arithmetic and capacity1…1048576frames (8MiB maximum stereo payload). Capacity is caller policy, not a fixed playback latency. split consumes the owner into PcmProducer/PcmConsumer; neither is Clone or Sync, both are Send. All mutation needs exclusive access. The selected rtrb=0.4.0 primitive safely shares the fixed allocation until both endpoints drop. Producer/consumer drop order is certified; abandonment is not exported as media EOF.

write_block_from(&PcmBlock,start_frame) reports requested_frames/written_frames/remaining_frames/next_frame and Complete/Partial/Full. Wrong rate/layout or invalid offset rejects before queue mutation. Caller retains unwritten data and resumes at next_frame; no implicit block restart. A block may exceed ring capacity (4096block→1024ring is tested).

read_into(&mut[f32]) requires frame alignment, returns available media frames and leaves unread output suffix unchanged. fill_or_silence fills that suffix with exactly0.0 and reports requested=media+silence. Only this output-demand path records underrun events/frames. Counters are consumer-local and saturating; empty raw diagnostic reads do not count as underruns. Misaligned output rejects before read/output/counter mutation.

## Whole-frame storage and publication

The dependency item is f32 for mono and [f32;2] for stereo. Capacity/slot count and cursor advancement are frames directly. Safe initialized write chunks expose up to two physical spans; copy completes before commit_all release publication. Read chunks acquire published frames and release space only after copying. A stereo channel cannot appear without its pair, including wrap. Our code uses safe as_chunks/as_chunks_mut views; no raw pointers, casts or unsafe code.

Payload bytes=capacity_frames×channels×sizeof(f32), checked. Representative48000stereo frames=96000samples=384000bytes (375KiB). Measured constructor requests two allocations:384000payload+384metadata bytes on this x86_64 host; handle objects are separate stack values. Fixed allocation never grows. Chunk duration=frames/sample_rate, not playback position. queued/free values are momentary snapshots, not synchronization promises; actual operation results are authoritative.

## Real-time scope

The selected primitive's safe chunk paths perform bounded copies/default initialization plus cursor acquire/release atomics. f32/[f32;2] defaults/destruction allocate nothing or invoke callbacks. No mutex, condvar, syscall, logging, disk, network, sleep or yield loop in our write/read/fill methods. Construction/destruction are outside future callback hot paths. Separate standalone allocator instrumentation verifies zero allocation/reallocation/deallocation during200000mono/stereo steady-state cycles; its allocator adapter is validation-only, outside the workspace/audio crate.

All our audio source stays forbid(unsafe_code), including tests/tools. Dependency unsafe encapsulates fixed raw storage, initialization/chunk slices, SPSC synchronization and shared lifetime; source/license/maintenance comparison is in dependency_audit.md. No asynchronous derivative/framework is enabled.

## Lifecycle and future callback

No concurrent clear/reset API. Future seek may invalidate engine generation, drop old ring and construct a fresh ring under coordinated ownership; this policy is not implemented now. Empty ring is not media EOF. Frames removed from ring are not considered played because they may remain in future OS/device buffers.

```text
AudioConverter (future composition, no audio→FFmpeg edge)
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

Intended future callback: fill_or_silence(output) → update separately certified AudioClock/output-consumption model → return. AE2.5 did not implement the clock/device callback. AE2.6 now adds the isolated accounting model below; the device callback remains deferred.

No FFmpeg dependency in audio crate. No audio device. AE2.5 had no AudioClock; AE2.6 adds an output frame clock, not playback position. No volume. No EQ. No gapless trim. No network. No engine integration. No Python integration. AE2.5 ring code remains unchanged. Current scope stops after AE2.6; AE2.7 is not executed.

## AE2.6 accounting composition

Only after a backend accepts a prepared output prefix, construct OutputSubmission::from_accepted_fill(fill,accepted_frames) and record it. The model consumes no PCM: it tracks bounded metadata. Dequeue and acceptance leave OutputFrameClock unchanged. Only explicit NEW confirmed-consumption deltas advance it; they include consumed silence. The callback request itself is not a consumption fact. Test-only FakeAudioOutput certifies delays/partial confirmations/order; no native callback is wired. AE2.7 must establish the native signal semantics and ensure ledger headroom before acceptance. Unaccepted prepared PCM belongs to the future adapter, not the metadata model. See audio-clock.md.
