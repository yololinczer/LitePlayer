# PipeWire continuous consumption gate — AE2.7B

Status: STOP — NATIVE PENDING-FRAME SEMANTICS NOT STRONG ENOUGH.
Scope: installed PipeWire1.6.9, F32 interleaved stereo48k, native session policy
from pipewire-runtime-lifetime.md. One runtime/context/core, exclusive outputs;
repeated context-recreation retention remains an explicit limitation.

No A/B continuous evidence is certified. NativeTimingSnapshot and its observation
guard are diagnostic owned values, not NativeConsumptionEvidence. No value from
them may advance OutputConsumptionModel::confirm_consumed or OutputFrameClock.
The application ledger/clock semantics and all129existing regressions remain.

ticks identifies graph progress, including backend silence/accepted0. queued
uses our frame-sized buffers but its frontier advances on graph/converter
handoff, before completion. buffered is captured converter/resampler state,
including rounded delay; it is not a complete atomic pending application ledger.
delay includes graph/device/filter/user latency averages/offsets, can be negative,
and excludes queued buffers. Identical48k rates do not merge origins or meaning.

Three independent processes reproduce accepted-queued-buffered78336→57344 after
reactivation. Source Start uses incount baseline whereas regular output process
uses outcount. Clamp/monotonic max/wall extrapolation cannot certify this frontier.
Returned buffer credits attest to input-memory reuse; full converter output
retirement/resampler/discard/epoch semantics remain unproved for that candidate.
Any narrower release-boundary contract is separate work, not silently adopted.

21matched finite drains reconcile their exact sealed accepted anchors. This
does not validate preceding continuous proposals or authorize hidden terminal
correction. Clock stays NOT CONNECTED; MediaPosition NOT IMPLEMENTED.

Safe diagnostic arithmetic uses checked u128/i128 rational conversions, preserves
signed delay and rejects zero rates/overflow. Guard rejects stale output epochs,
backward ticks/report-time/acceptance, rate changes and non-streaming state;
external invalidation hook provided, not automatic recovery/route orchestration.
Native public telemetry lacks sufficient tags to certify every hidden reset/XRUN.

No callback changes beyond external diagnostics; no native timing polling inside
process. Actual Rust callback allocations0, PASS-C lifetime/resource regression
preserved. Python/VLC/Qt/engine/FFmpeg/core/audio untouched, no new dependencies.
Raw results and full report: tests/artifacts/audio_engine_v2/ae2.7b/.

Do not advance to AE2.8 or create an authoritative clock from these proposals.
No song playback, engine/Python bridge, MediaPosition, product pause/resume,
seek/network or final threading architecture is implemented.
