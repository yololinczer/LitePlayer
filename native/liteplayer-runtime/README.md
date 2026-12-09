# liteplayer-runtime

Isolated AE2.9/AE2.10 threading and non-destructive Pause/Resume. `PlaybackRuntime::new()` starts one control
owner and one persistent media worker. `handle().try_command(...)` returns typed
QueueFull/Closed or a receipt for logical application. Commands: Open local AAC or
quiet synthetic fixture, Pause, Resume, Stop, Snapshot, Shutdown. `request_shutdown()` is a
capacity-independent terminal request. `shutdown()` joins all Rust workers;
Drop is a blocking, non-panicking cancellation/join fallback for local calls.

FFmpeg owners stay on media, PipeWire owners and engine mutations stay on control.
PCM uses the bounded SPSC only. A full producer parks; the non-RT control owner
unparks it after native dispatch and on cancellation. Callback never sends
channels or wakes threads. Runtime creates no workers per track.

Producer EOF is observable as sealing, while output remains active until explicit
Stop/Shutdown. No product EOF/continuous presentation policy, Seek, provider/network,
Python bridge or UI integration is implemented. The opt-in `diagnostics` feature
and `certify` example measure architecture; they are not a song player.

See `docs/architecture/audio-runtime-threading.md` and phase evidence for protocol,
thread traits, shutdown, panic and resource gates. Both native and diagnostics
remain excluded from the existing wheel and sdist.

Pause/Resume receipts acknowledge intent. Inspect `Snapshot.execution`: `Paused`
is the completed barrier (worker checkpoint or naturally finished job, output
inactive); `Running` after Resume includes sufficient priming or a finite tail.
`Pausing`/`Resuming` are execution states, separate from Player. Startup Pause is
rejected with InvalidPlaybackState. Repeated intents are idempotent; opposite
pending intents coalesce. Cancellation always dominates, with the original token.
A revisioned per-job run gate prevents stale acknowledgement/lost wake. Media
retains its current packet/frame/block and converter state while parked. Native
pause preserves stream/batch/ring and uses set_active(false), never flush/drain.
Pause during an outstanding terminal drain is explicitly rejected: 1.6.9
set_active clears native drain state. AE2.10 therefore has a PARTIAL terminal-edge
certificate; no product terminal completion is invented in this runtime.
PresentationClock freezes an existing verified anchor on Pause. Runtime has no
verified source coordinate/eligible horizon yet (`presentation=None`); Resume
cannot manufacture one from native accepted frames. The pure clock tests certify
same-coordinate/new-monotonic-anchor resumption under an explicit horizon.
The `pause_certify` example is a quiet native diagnostic, excluded from packages.
