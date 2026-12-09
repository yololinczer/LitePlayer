# PERF0.0 machine fingerprint

Observed 2026-10-27 00:35:42 Asia/Almaty (raw UTC timestamp retained). This is an
audit fingerprint, not a controlled application benchmark. No host configuration
was changed. Supplementary read-only power checks have their own timestamp.

| Item | Observed value |
|---|---|
| CPU | AMD Ryzen 5 5600X, 6 cores / 12 threads, x86_64 |
| Frequency policy | performance governor, performance EPP; all current per-core frequencies retained raw |
| RAM | 8,231,153,664 bytes (~7.67 GiB); speed unavailable |
| Storage | Netac SSD 240GB, /dev/sda3, btrfs, home subvolume, zstd:1 |
| OS | Fedora Linux 44 Workstation |
| Kernel | 7.2.10-200.fc44.x86_64 |
| Desktop | GNOME Shell 50.5 |
| Display | Wayland, DP-1 current 1920×1080@360.001Hz |
| Python | 3.14.8, .venv/bin/python → /usr/bin/python |
| PyQt / Qt | 6.8.1 / 6.8.2 |
| Mutagen / NumPy | 1.48.1 / 2.5.3 |
| FFmpeg | 8.1.3, system linked libavformat62/libavcodec62/libavutil60/swresample6 |
| PipeWire | 1.6.9 |
| Output | ATK Mercury I analog stereo, default PipeWire sink; initial volume 0.82 in read-only wpctl audit; not normalized/changed |
| Power | No battery/power_supply entries; physical AC status unavailable |
| Power management | supplementary: tuned + tuned-ppd active, throughput-performance / DBus performance; TLP and power-profiles-daemon inactive |
| Sensors | k10temp Tctl 60.125°C / Tccd1 52.250°C at fingerprint; no thermal_zone readings |
| Rust / Cargo | executables unavailable in host PATH; no toolchain installed by PERF0 |
| Native binary | build/lib.linux-x86_64-cpython-314/liteplayer_native.abi3.so, existing binary; headers/runtime match |
| Native SHA256 | 4802fbc8bb2ddd3555df36886fdd072a6a7d556c96ec4fecfb7a344fa1ab5e92 |
| Native fingerprint | f700b16ae976dc80d7834915af6da4dc81e08d90986a1a5005e2afaef7d8b979 |
| Native build mode | unverified existing artifact; no current source/toolchain rebuild attestation |
| Product / harness HEAD | ef51859b9ea89ee9b640cab4ce2a7d775da57f73; both uncommitted dirty working state, separate source/contract digests retained |

ISOLATED preflight: **19.2674113009% machine CPU busy over five seconds**, threshold
<5%, **INVALID**. This is not process CPU. Active user/browser/desktop processes,
pressure/memory/swap, service inventory, audio route and monitor mode details are
retained in `perf/results/audit/environment.json`. The machine was not relabelled
REALISTIC_WORKLOAD to allow a contaminated comparison.

No primary competitor executable/Flatpak was installed. No competitor version,
settled index or configured output has been validated. All comparative metrics
are unmeasured. Raw power supplementary probes:
`perf/results/audit/environment-supplement.json`. Reproduction/source identity:
`perf/results/audit/source-identity.json` and `dataset-summary.json`.
