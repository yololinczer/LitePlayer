# Current audio backend policy (AE2.20 + STAB2)

Precedence: LITEPLAYER_AUDIO_BACKEND > QSettings audio_backend_policy > Automatic.
Values are auto, legacy, native. Invalid values warn and use Automatic. Production default is Automatic; AE2.20 certification records local and remote AAC gates.
Current architecture authority: [current.md](current.md).

Automatic chooses Native for certified local AAC-LC stereo MP4/M4A at 44.1/48 kHz
in the certified Fedora 44 x86_64/CPython 3.14/PipeWire 1.6.9/FFmpeg 8.1.3 environment.
Unsupported codecs/containers, uncertified timelines, use Legacy VLC/Qt. Certified HTTP/HTTPS AAC uses Native after the remote probe;
provider credentials and actual representation eligibility remain pre-Open gates. File URIs are normalized; source metadata is checked off-GUI,
with a passive native FFmpeg probe before constructing the host. File identity
is checked again before Open. This is current path-open semantics, not an atomic
filesystem snapshot or a promise against mutations after the final check.

Legacy skips the native adapter/import/host altogether before first native use.
Native is the certified-AAC preference: eligible sources require Native availability
and failures are visible, while unsupported formats keep compatibility
routing. It is not a request to decode unsupported codecs with Native.

Settings changes affect the next Open, never restart the current source. Legacy
toggle leaves an existing host alive/dormant. Re-enable reuses it. Final app quit
joins once. Import/ABI/platform/initial-construction failure may choose Legacy
before Open under Automatic. It does not retry a committed native attempt in VLC.

An accepted attempt has fixed backend_identity NATIVE, LEGACY_VLC or LEGACY_QT.
VLC may use Qt on pre-acceptance initialization failure; after commitment failure
is visible, and only future explicit Opens can use the new available transport.
Python owns product generation, terminal dedup, queue/repeat/shuffle; Rust only
plays one source. Source-specific Native Failed preserves a healthy host.
RuntimeClosed or a receipt-boundary BackendFailure with no valid snapshot marks
RetiredFatal. The same max-one preparation pool joins it; future Automatic Opens
may use Legacy only after join. No host resurrection is possible. If fatal join
itself fails, output ownership is unproven: new playback is refused and restart
is required. No speculative fallback can overlap that owner.

Closed is logical state and can precede output retirement. Handoff requires
Closed, generation=None, native_epoch=None, output_active=False and worker_done.
SDK output owners and actual Legacy activity are independently checked in live
certification. A historical output_active field from a non-quiescent Closed
receipt is not counted as current active ownership after SDK destruction.

The old LITEPLAYER_NATIVE_BACKEND=pilot flag is retired. VLC/Qt remain installed
compatibility paths. STAB2 does not expand provider/network/codec/DSP/device/rate scope.
