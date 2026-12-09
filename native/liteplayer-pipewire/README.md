# Isolated finite PipeWire output — AE2.7A-R PASS-C

Safe `PipeWireRuntime` owns one thread-confined main-loop/context/core for a
native audio session. Replaceable `PipeWireOutput<'runtime>` owns its stream,
stable boxed callback context and listeners. It mutably borrows runtime: only
one output can exist, and runtime cannot close/drop while that output lives.
Input is the existing `PcmConsumer`,
restricted to F32 interleaved stereo48k. No raw pointer leaves the private FFI
module. No engine, FFmpeg, Python, clock or song playback integration exists.

Finite `BatchSpec::OutputFrames` counts published media plus underrun silence;
`MediaFrames` stops at an exact accepted media count with an output budget.
An empty ring is not EOF. Queue success precedes acceptance. Matched drain is a
terminal stream barrier, not continuous or physical rendering proof. Backend
ownership is non-Clone/Send/Sync. All callbacks use the owner main loop and no
RT_PROCESS flag; this is not the final AE2.9 threading architecture.

System PipeWire1.6.9 headers/library, SPA SDK, C compiler and libclang are build
prerequisites. Python installation does not build/load this component.

Dev-only `cargo run -p liteplayer-pipewire --example pipewire-tone` emits a
finite440Hz/0.1/500ms tone through PcmBlock→bounded8192-frame ring→native output.
Optional positional arguments are duration_ms/frequency/amplitude with bounded
validation. Do not use hearing or callbacks as consumption truth.

Ordinary unit/doc tests do not open a device. The ignored
`native_output_certification` unit test uses a live desktop session and emits
silence plus deterministic low-level test samples. It instruments actual
process callbacks and exercises1200 output lifecycles plus1200 same-stream
drains under one runtime, then final runtime destruction and six partial
construction failures. Five compile-fail tests enforce runtime lifetime,
exclusive output borrowing and non-Clone/Send/Sync.

AE2.7A-R closes the resource gate by PASS-C on Fedora44/PipeWire1.6.9. Context
recreation retains about4KiB/cycle even in pure C with no server connection;
the exact allocation site/reachability remains unestablished. This limitation
is not fixed or classified as harmless allocator caching. Normal output
replacement uses one context: three C1200-cycle runs plateau within8KiB
anonymous post-warm growth, and Rust1200 replacements remain within12KiB
RSS/PSS/anonymous growth after cycle200 (predeclared32KiB band).

Final drop balances native owners/listeners and restores FD/threads, with no
probe graph objects. Repeated native-session recreation, recovery requiring a
new context, concurrent outputs and alternative formats are not certified.
No continuous consumption clock or engine/Python integration exists.

See [the lifetime ADR](../../docs/architecture/pipewire-runtime-lifetime.md)
and [the resource report](../../tests/artifacts/audio_engine_v2/ae2.7a-resource/report.md).

AE2.7B audits1.6.9 native timing but remains STOP: no continuous consumption
mapping is certified. `diagnostic_timing_snapshot` returns only owned telemetry
outside process/run; its integer conversions and observation guard do not
produce consumption deltas. Never feed ticks/queued/buffered/delay proposals
to AE2.6 confirm_consumed. The application clock remains disconnected.
See [the continuous gate](../../docs/architecture/pipewire-continuous-clock.md)
and [the timing report](../../tests/artifacts/audio_engine_v2/ae2.7b/report.md).
