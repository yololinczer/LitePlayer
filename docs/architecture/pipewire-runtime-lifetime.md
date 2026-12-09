# PipeWire Runtime Lifetime Policy — AE2.7A-R

Status: accepted for the certified Fedora44/PipeWire1.6.9 native-session scope.
This is a lifetime decision, not final AE2.9 thread orchestration.

## Evidence and classification

The first sustained retained-memory stage is context creation/destruction,
without a server connection. Init-only/loop-only stages plateau. Three cold
C processes with2000held-init contexts show comparable anonymous growth;
5000contexts extend the trend. mallinfo2 in-use bytes grow, not just free
allocator pages; diagnostic trim reduces some free pages without removing
the per-context trend. Equivalent frozen full C/Rust lifecycles show about
3880/3920KiB anonymous growth per1000cycles. No Rust-specific slope is evident.

The supported classification is **native PipeWire per-context retention**.
No claim of exact unreachable-allocation site or confirmed upstream bug is
made: Valgrind/heaptrack and usable ASan/LSan runtimes are unavailable. The
upstream1.6.9 context construction/destruction path was inspected; live-byte
retention is not classified as a harmless malloc cache without a plateau.

One context/core with10000local stream/listener cycles plateaus; three cold
C processes with1200connected stream/drain lifecycles have only8KiB anonymous
post-warm growth. One stream with1200drains is flat. Rust production-lifetime
tests use one runtime,1200replaceable outputs and1200same-stream drains;
post-warm memory remains within the predeclared32KiB band with a stable tail.
Native counters balance and final teardown restores FD/threads/no graph nodes.
Raw data: tests/artifacts/audio_engine_v2/ae2.7a-resource/.

## Ownership policy

- `PipeWireRuntime` owns balanced pw_init, main loop, context and core for a
  native audio session/application lifetime. It is not recreated per track.
- `PipeWireOutput<'runtime>` owns stream, hooks, loop sources and stable boxed
  callback data. It mutably borrows runtime, so only one output exists and runtime cannot move/drop/close while
  any output exists. Closing/dropping output does not close context/core.
- Outputs start inactive; supported48k stereo media/silence batches and output
  replacement use the same core/context. Native protocol/API explicitly allows
  streams as children of one connected core; normal data/format negotiation
  belongs to the stream. No context rebuild is required for these transitions.
- One owner main loop serializes runs. Overlapping outputs are rejected by Rust
  borrow checking; an overlapping-output experiment exposed an unmatched shared-loop
  completion, so concurrent mixing/orchestration is explicitly deferred. Runtime/output are !Send/!Sync/!Clone;
  no unsafe trait implementations. The runtime rejects nested runs. Fatal
  core errors invalidate the session; recovery orchestration is not implemented.
- Final shutdown drops outputs/listeners/sources first, then disconnects core,
  destroys context/loop and deinitializes global support. No callback data
  survives registration, and all native leases end before publication/drop.

## Why this is not masking a leak

Context lifetime is now explicit in the API, matching the native resource
hierarchy. The required normal lifecycle is independently certified at the
stream/batch level under one context. There is no trim call, tolerance increase,
periodic worker restart, hidden per-track context recreation or orphaned owner.
The context-recreation limitation remains documented rather than declared fixed.

Final RSS need not equal cold baseline: one native context's retained bytes,
loaded library pages and allocator-retained free storage can remain resident.
The production scope creates only one context per session and does not accumulate
that cost per output. Repeated native-session teardown/recreation on this host
is **not** certified bounded, nor is future exceptional recovery that requires it.
New session retries must not be used as a per-track/periodic workaround.

No engine/Python/FFmpeg integration, continuous consumption clock, MediaPosition,
pause/seek/network/recovery implementation or process-global singleton thread
manager is introduced. Those behaviors remain separate phases.

Primary contracts: [context resources](https://docs.pipewire.org/group__pw__context.html),
[stream lifecycle on a core](https://docs.pipewire.org/group__pw__stream.html).

## AE2.14-R4: enforced production process lifetime

This section supersedes the earlier unresolved allocation attribution and
per-session production wording above. It does not redefine playback sessions:
Stop/Open, tracks, Seek and native/legacy routing reuse the same application host.

On Fedora44 PipeWire1.6.9/libdbus1.16.2, context creation alone loads module-rt
and initializes libdbus global locks/message caches. Correct core disconnect and
context destruction do not clear those globals. The module unload also unloads
libdbus when it has no other loader reference, abandoning its global allocations.
The standalone diagnostic sees34 allocations/3525 requested bytes per context;
default and tcache-disabled allocators retain approximately4KiB/cycle. This is
not a harmless bounded allocator cache. A diagnostic library reference makes
the global caches bounded; isolated dbus_shutdown releases all tracked D-Bus
allocations. Neither mechanism is added to production. A plugin cannot safely
perform global D-Bus shutdown while unrelated application components use it.

Production enforcement lives at the sole PyO3 NativePlayer construction entry:

- First eligible native source reserves and creates the host lazily.
- A simultaneous owner is rejected as NativeRuntimeAlreadyActive.
- The host stays alive during Stop/Open, idle and VLC routing; there is no
  per-track or backend-toggle context construction.
- Explicit AudioEngine/MainWindow cleanup or aboutToQuit joins playback/control
  workers and destroys the host once. Double cleanup remains idempotent.
- After final cleanup, a new backend/MainWindow cannot restart native in the
  same process: NativeRuntimeRestartUnsupported. Failed construction also
  consumes the reservation, covering partially constructed SDK contexts.
- No hidden recovery, retry, destructor or settings reload resets this fence.
  Restarting the application is required after permanent host retirement.

The desktop entry creates one QApplication/MainWindow/AudioEngine. Recreating
a MainWindow after its final cleanup is outside native restart support and
must observe the explicit rejection. This policy preserves deterministic
session cleanup rather than retaining an immortal thread or relying on __del__.
The low-level Rust crates remain reusable in explicit isolated diagnostic
programs; they are not additional production host construction call sites.

Resource evidence distinguishes context reconstruction from persistent-host
session/stream recycling. See tests/artifacts/audio_engine_v2/ae2.14-r4/ for
allocation stacks, exact-source audit, long horizons, idle/switching/shutdown
measurements and test results. AE2.15 remains blocked on remaining product and
starvation closure; this policy does not itself flip the default backend.
