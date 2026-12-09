# Audio time model — AE2.7C

Status: accepted architecture and deterministic pure model. No runtime integration.
PipeWire1.6.9 AE2.7B remains STOP/F; AE2.7A-R long-lived session PASS-C remains.

## Decisions and ownership

Core owns backend-independent media primitives: signed SourceTimestamp/time base,
normalized MediaPosition, distinct MediaDuration/confidence and MediaTimelineEpoch.
Engine owns logical source identity, presentation policy and the pure injected-time
PresentationClock. Existing Player is not wired to it. Decoder reports timestamps;
converter changes sample format/rate and must preserve future source-span mapping.
PipeWire owns accepted-frame statistics, native state, finite terminal barriers
and diagnostics. It MUST NOT own track/source/presentation position.

Actual dependencies remain engine→core, audio→core, FFmpeg→core, PipeWire→core+audio.
No core/engine→PipeWire edge, no new dependency, native unsafe/thread/timer.

```mermaid
flowchart TD
    S[Source PTS + time base + playable origin] --> M[Media timeline / epoch]
    M -. future span and start commitment .-> P[Pure PresentationClock]
    T[Injected monotonic time] --> P
    P -. future adapters .-> U[UI / MPRIS / lyrics]
    B[PcmBlock] --> R[PCM ring]
    R --> W[PipeWire accepted frames]
    W --> D[Sealed + matched drained]
    D --> E[TerminalOutputCompletion]
    E -. future exact batch ledger match .-> O[AE2.6 OutputConsumptionModel]
    N[Native ticks / queued / delay / buffered] --> X[Diagnostics only]
```

## Separate domains and truth levels

1. Source timestamps: signed PTS with explicit rational seconds/tick; authoritative
   for timestamp metadata only after validation. Packet order/PTS and decoded
   frames are source facts, not current playback position.
2. Normalized media timeline: immutable zero per media epoch, relative to an
   established playable source origin. Source samples/rate define coordinates
   before resampling. MediaPosition is a coordinate, not a throughput counter.
3. Canonical PCM: output-rate frames, possibly changed count/delay by resampling;
   bytes/samples have no inherent track position. PcmBlock remains unchanged.
4. Output submission/completion: ring consumption, prepared fill, queue acceptance,
   certified consumed frames, terminal completion are distinct facts. Application
   output includes media and explicit LitePlayer silence.
5. Native graph/device timing: PipeWire graph ticks, latency and buffering are
   diagnostics. Backend-generated silence is outside the application ledger.
6. Presentation: logical software source/media coordinate chosen by the playback
   owner, anchored to source events and explicit scheduling commitments, with
   bounded interpolation. Not a physical DAC or microphone measurement.

## Representation and arithmetic

Existing MediaPosition now stores u128 integer nanoseconds. ZERO/from_millis/
as_millis preserve legacy numerical semantics across the full u64-ms domain;
as_millis floors only the view. Maximum is u64::MAX milliseconds plus999999ns;
constructors/addition return typed overflow beyond it. Private representation
changes (no stable FFI ABI exists), command/fact APIs stay source-compatible.
MediaDuration is separate; position+position is deliberately unsupported.

SourceTimeBase positive num/den is reduced; SourceTimestamp carries signed i64
PTS. normalize_against subtracts rational origins before rounding once down to
nanoseconds, including differing time bases, checked i128/u128 and cancellation.
Before-origin samples return BeforeOrigin, not unsigned wrap/clamp. Preserve raw
source rational metadata for sample-exact segmentation; nanosecond representation
does not promise that source timestamps or acoustics have nanosecond precision.
No authoritative floats, saturating overflow or incremental elapsed accumulation.

## Source origin and FFmpeg metadata policy

Media zero is the first playable presentation sample after verified preroll/
priming exclusion, per source epoch. Container/stream start_time is a candidate
mapping input with its documented time base; never assume zero or mix container
microseconds and stream ticks. Store raw origin as SourceTimestamp and normalize
decoded timestamp relative to it. Frame.time_base and current wrapper's validated
packet/stream fallback are source metadata; adapters are not implemented here.

Negative source PTS is valid. Samples before established playable origin are
preroll/trim candidates; crossing blocks need splitting, never blind clamping.
Changing established origin creates a media discontinuity/new epoch. If priming/
origin metadata is absent or unverified, origin/playable bounds remain unknown or
explicitly provisional; do not label the first decoded sample verified playable
zero. No clock start until the owner establishes the logical source coordinates.

Missing PTS remains unknown. Reconstruction is allowed only from a valid prior
anchor plus exact contiguous source samples at fixed validated rate in the same
epoch, after trimming policy is known and with no gap/seek/error/discontinuity.
Mark reconstruction Inferred, retain rational remainder/absolute sample index;
the first missing timestamp cannot manufacture an anchor. Returning real PTS must
be checked against the inferred span; mismatch freezes and requires re-anchor/
discontinuity handling. No previous+samples policy without these conditions.

AAC priming/padding stays unresolved as runtime mapping: AE2.3 decodes source
samples, AE2.4 does not trim. Decoded count alone is not playable media length.
Skip/trim metadata and playable endpoint must be incorporated in a future adapter;
no AAC trimming or FFmpeg timestamp integration is introduced in this phase.

MediaDuration is a quantity; DurationKnowledge is Unknown/Estimated/Exact.
Container duration is not automatically Exact. Estimates never cap authoritative
presentation or trigger EOF. Exact bounds validated by the source mapping can cap
queries; an anchor or grant beyond Exact returns an error instead of hiding bugs.

## Presentation start, advance, freeze and re-anchor

PresentationClock complements PlaybackState, not a second playback controller.
Modes: Unanchored/Frozen/Advancing/Ended. Inputs are serialized committed facts,
MediaTimelineEpoch, source MediaPosition and injected MonotonicTime. It has no
decoder/output callbacks, native structs, clock reads or timers.

SourceOpened/OriginEstablished/ActualSeekCommitted anchors a frozen position;
opening and button Play do not advance it. Future exact start event is
PresentationStarted(epoch, source_position, monotonic_commit, media_horizon):
the engine has established source coordinates, selected a contiguous playable
media span for presentation, verified output readiness/activation and committed
the logical presentation start. First accepted MEDIA is a necessary readiness
fact under that policy, not by itself acoustic-start/consumption proof. A process
callback/first silence buffer/decoder PTS alone cannot emit this event.

At rate1 the pure clock uses anchor_position+(now-anchor_time), bounded by the
explicit eligible media horizon. Horizon is not all decoded media, advertised
duration, queue depth or accepted silence; future scheduling adapter must supply
the contiguous source span selected for presentation. Bounds prevent indefinite
advance during missing media. A span extension before expiration preserves the
original anchor; once expired the clock freezes and rejects extension until a
fresh start grant. Thus delayed feeding cannot cause wall-time catch-up across
starvation, even if the UI did not query at the horizon. Reaching a horizon or
duration does NOT generate TrackEnded.

Pause/starvation/seeking/failure/suspend revoke the grant and freeze at the
current bounded logical position. Resume uses the same media position/epoch with
a fresh monotonic anchor and newly eligible media. Forward verified corrections
may re-anchor within the same epoch and freeze until a new grant; backward
correction/hard discontinuity/new source/actual seek require a fresh media epoch.
Queries and committed events are serialized in nondecreasing monotonic order;
older timestamps/epochs are rejected atomically. Future async adapters must also
check PlaybackGeneration/SeekRequestId and anchor-operation correlation before
committing an event, including equal-timestamp duplicate events. Those adapters
are not implemented; pure inputs assert the owner's commitment, not raw callbacks.

MonotonicTime is injected duration since one chosen process clock origin. No
Instant::now/SystemTime/DateTime appears in the model or correctness tests.
Future Linux adapter may derive it using Instant::checked_duration_since(one
stable origin); Rust1.99 uses CLOCK_MONOTONIC on Unix but suspend behavior is
not a cross-platform API guarantee. Suspend/wake revokes grants until readiness
and a fresh logical anchor, no offline elapsed catch-up. Backward clock input is
an error, not saturation; a hard clock-domain replacement needs explicit new
owner/discontinuity handling rather than mixing origins. Variable playback speed
is deferred; future rational rate must re-anchor at the rate-change event.

## Why user-visible track position does not depend on continuous PipeWire device-consumption evidence

UI/MPRIS/lyrics need a logical source coordinate with source, pause, seek and
transition semantics. The engine's explicit presentation scheduling commitment
defines that software timeline; monotonic interpolation advances it between
source/state anchors while the finite media permission is valid. PipeWire device
timing neither defines media zero nor reconstructs priming, seek or resampling.
Decode/accepted/native counters cannot replace source-span metadata or state.

## Why this is not lying to the user

Position is explicitly software presentation, anchored/interpolated, not measured
speaker time or proof that a person heard samples. Interpolation is conditional,
bounded, pause/seek-aware and revocable; it never calls confirm_consumed. We do
not claim sample-perfect audible start or a quantitative physical drift guarantee.
Future drift corrections require verified source/presentation milestones, state
changes and documented source spans; diagnostics may flag suspicion but never
authoritatively snap position. Horizon bounds guarantee logical media limits,
not a measured acoustic latency bound. Actual runtime synchronization is deferred.

## Future PCM metadata strategy — deferred

Do not alter PcmBlock or the certified SPSC ring. Proposed TimedPcmEnvelope owns
PcmBlock plus bounded MediaSpanMapping segments: media epoch, source timestamp/
origin, playable source sample start/count/rate, source media start/end, output
frame offset/count, resampler-delay/boundary mapping quality and media-vs-silence
kind. Only future converter/presentation adapter produces this mapping.

Source44100→output48000 is a rational rate transform, not equal sample counts.
Converter buffering/flush/priming means individual block endpoints cannot be
derived by naive proportional output counts. Preserve cumulative source anchors,
fractional remainder and resampler state; a PCM block can cross source/track
boundaries and must carry bounded segments rather than a single fake timestamp.
LitePlayer underrun silence has no advancing source span; backend silence has
no envelope/submission. Gapless may keep one native stream through many media
epochs; metadata remains distinct from PCM bytes. No envelope implementation.

The required future mapping contract is explicit: at fixed source rate Fs and
output rate Fo, a segment records source anchor timestamp/origin/index, absolute
output origin k0 and exact rational source phase q0 at k0. Its source coordinate
at output index k is q(k)=q0+(k-k0)*Fs/Fo; media time comes from the source anchor
plus that rational source-sample offset divided by Fs. q0 MUST be established by
the converter/trim alignment contract, never inferred from a block's length.
Keep rational remainder/absolute indices across blocks, not rounded per-block
durations. If ratio/alignment changes, start a new mapping segment; discontinuous
source coordinates additionally create a fresh media epoch.

Resampler lookahead/history/group delay describe when output is produced, not
automatically a media origin shift. A future adapter must distinguish its declared
output-grid alignment from queued/held conversion data and playable source bounds.
Flush/padding may emit frames outside the playable source interval: preserve the
output range for submission/completion while bounding its media eligibility at
the verified playable endpoint, or mark it NonAdvancing/Unknown. Do not count such
frames as extra track duration. A missing q0/origin/trim/ratio mapping remains
Unknown and cannot grant authoritative media advancement. This is an acceptance
contract for a future converter envelope, not a claim that AE2.4 already provides
that mapping or that a fixed proportional map handles arbitrary resampler changes.

## OutputFrameClock / AE2.6 — KEEP

AE2.6 records accepted output submissions and consumes only new proven FIFO
deltas; output media/silence bookkeeping remains independent of source position.
Its role for PipeWire is BOTH: optional terminal-only batch bookkeeping when
the exact ledger matches a certified sealed batch, and future continuous backend
capability. Continuous PipeWire input is DISCONNECTED / UNSUPPORTED BY CURRENT
CERTIFICATE. No confirmation or adapter is added here.

Matched drained remains TerminalOutputCompletion, not a routine UI progress
event. A future terminal bridge may confirm only the outstanding prefix whose
native epoch/batch/format/accepted watermark and ledger submissions are exactly
matched; use new checked delta, reject stale/duplicate/mismatched/dropped data.
Matching terminal completion may close remaining ledger frames, including
submitted LitePlayer silence, but cannot reconstruct earlier continuous values
or infer a source position without valid media mapping. Do not confirm the whole
global ledger on an unrelated drain. Existing AE2.6 semantics are not changed.

## EOF, TrackEnded and gapless

Demux EOF, decoder flushed EOF, converter flushed, producer sealed, ring empty,
all playable PCM submitted/accepted, terminal output completed and logical
TrackEnded are distinct. Empty ring alone is starvation, not EOF. Isolated finite
policy requires source exhaustion+flush+all playable spans accounted+valid terminal
completion+mapped source endpoint before committing logical end. EndReached in
existing Player must receive the aggregate fact, never raw demux EOF.

LogicalMediaEnded(epoch, actual_endpoint) is separate from OutputDrained(native
epoch,batch). Future gapless continuous-session policy uses explicit ordered
presentation span-boundary commitment for logical track transition, with its
software truth level, without requiring output drain between tracks. It does
not claim hardware completion. A remains current while B is only predecoded;
at logical boundary end A and activate B with a new media epoch/source coordinate,
keeping native output epoch if the stream continues. Current gapless output
boundary implementation/evidence is not certified; no mandatory drain per track
is embedded into types or Player. No crossfade/mixing/gapless implementation.

## Existing PlaybackState → future presentation behavior

| Player state | Presentation policy |
| --- | --- |
| Closed/Shutdown | Unanchored; invalidate active source anchor |
| Opening | Unknown; restore/seek target remains preview until source anchor |
| Ready | Established source coordinate, Frozen |
| Playing | Advance only with explicit unexpired media grant; otherwise Frozen |
| Paused | Frozen, same media epoch |
| Seeking | Frozen, old async/buffers quarantined; requested target is preview |
| Ended | Frozen at committed actual logical endpoint |
| Failed/ShuttingDown | Revoke grant, frozen last trusted position until clear |

No change to existing PlaybackState/Player state transitions or runtime behavior.
Future UI progress/MPRIS elapsed/lyrics matching all consume PresentationPosition
from the engine, converted to display units only at adapters. Slider preview is
separate intent. Statistics may use logical presentation intervals with their
truth level, not button timestamps as heard/listened proof. Existing Python/UI/
MPRIS/stats implementation is unchanged in this phase.

Primary reference contracts: [FFmpeg frame timestamps](https://ffmpeg.org/doxygen/8.0/structAVFrame.html),
[stream timestamps/duration](https://ffmpeg.org/doxygen/8.0/structAVStream.html),
[Rust monotonic time](https://doc.rust-lang.org/std/time/struct.Instant.html).
Installed current wrapper metadata and previous AE2.3/4 limitations take precedence
over assuming a newer decode/trim pipeline. PipeWire1.6.9 research is not repeated.
