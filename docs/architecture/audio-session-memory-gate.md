# AE2.8-R — cancellation memory/resource certification

AE2.8 logical cancellation contracts remain unchanged. The native resource gate is
closed under the documented one-runtime protocol; AE2.9 is not implemented here.

The historical112KiB resident spread was compared with a different preconditioned
workload/metric. Its exact allocator event is not retrospectively attributable.
Three unchanged-test repetitions returned16/12/16KiB. One frozen A/B binary then
completed drain/cancel5000×3 each, plus a separate5000-output final validation and
pure C5000no-drain control. Owner counters, in-use/live allocation and resources
plateau; fixed expected-pattern instrumentation accounts for32768live Rust bytes.

No backend/ownership fix or threshold widening was applied. Stop still disconnects
without requiring drain; every source gets a fresh ring; output replacement waits
for quiescence; one runtime survives ordinary lifecycle transitions.

Resident range is evidence alongside allocator in-use, exact Rust live bytes, native
owner counts, settled FD/thread/graph state and measured tail slope. The independent
final criterion was frozen before validation; all checks passed. Historical and
inconvenient runs are retained, including40KiB resident variation in silence controls.
No claim of a universal allocator bound, physical instantaneous silence, final
threading or a complete FFmpeg-to-PipeWire pipeline is made.

See [full report](../../tests/artifacts/audio_engine_v2/ae2.8-resource/report.md),
[methodology](../../tests/artifacts/audio_engine_v2/ae2.8-resource/memory-gate-methodology.md),
[protocol comparison](../../tests/artifacts/audio_engine_v2/ae2.8-resource/protocol-comparison.md),
and [independent final gate](../../tests/artifacts/audio_engine_v2/ae2.8-resource/final_native_gate.json).
