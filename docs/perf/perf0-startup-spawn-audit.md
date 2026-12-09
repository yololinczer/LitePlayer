# PERF0-STARTUP-CHILD-DIAG1 — STARTUP SPAWN CANDIDATES

Audit date: 2026-10-27, Asia/Almaty. Scope: current checkout's production
`main.main()` → QApplication → bootstrap → MainWindow imports/construction →
desktop media → show → event loop. No production changes or optimization.
Installed dependencies, rather than an assumed upstream version, were inspected.

| Source location | Trigger | Expected executable | Dataset-size trigger? | Expected at startup? |
|---|---|---|---|---|
| `audio/engine.py:58` → `audio/equalizer.py:300` (first import; engine also imports vlc at line 137); installed `vlc.py:51,92,182,197`; `/usr/lib64/python3.14/ctypes/util.py:382,401,438` | Import AudioEngine imports python-vlc; `find_lib()` calls `find_library("vlc")`; glibc lookup calls Popen | `/sbin/ldconfig -p` (resolved executable must be observed) | No; import/library lookup independent of track count. Timing/cache/scheduling can affect polling visibility | YES on this installed Linux lookup path, before playback and even before AudioEngine construction |
| installed `vlc.py:12711–12716` | Missing `libvlc_free` symbol triggers fallback lookup of libc | Same ldconfig; if lookup fails, compiler/linker fallback below | No | Conditional; must inspect runtime evidence rather than assume branch taken |
| `/usr/lib64/python3.14/ctypes/util.py:202–310,415–442` | ldconfig does not resolve requested soname; `_findLib_gcc`, `_findLib_ld`, `_get_soname` fallbacks | gcc/cc, ld, objdump, as applicable | No | Conditional dependency fallback; absence in one trace is not a universal guarantee |
| `audio/engine.py:445–446,469,868–906` | Qt QAudioOutput/QMediaPlayer construction; libVLC instance/player initialization | Native libraries normally in-process; any helper executable is UNKNOWN until traced | Not directly | Initialization YES; separate process not inferred from backend log |
| `services/streamer.py:650–659,702–732,790–823`; installed `yt_dlp/utils/_utils.py:842`, `postprocessor/ffmpeg.py`, `postprocessor/embedthumbnail.py`, `cookies.py`, `YoutubeDL.py:727–729` | On-demand remote extraction/download, external downloader, transcoding, thumbnail embedding, cookie-keyring lookup, terminal bidi display | Depending on selected feature: ffmpeg/ffprobe, external downloader, thumbnail/keyring/bidi helper | Collection size is not trigger; remote request/configuration is | NO for this startup scenario: no playback, remote extraction or request is issued. Product module's “no subprocess” docstring does not rule out indirect yt-dlp helpers |
| `services/library_service.py:89–95,317–318`; `audio/engine.py` metadata tasks; `utils/cover_loader.py` | Local metadata/artwork loading | None found: mutagen reads tags in-process, work dispatched to Qt thread pools | Size affects work/thread scheduling, not a process-spawn branch found here | Threads YES where requested; no external metadata/cover/thumbnail command found |
| `integrations/discord_rpc.py:39–46,80–90`; installed pypresence | Enabled Discord preference opens RPC connection | None found in inspected package: socket/async IO | No | Disabled by default; connection conditional. Discord application launch is not implemented here |
| `main.py:68`; `ui/main_window.py:6199–6213`; `integrations/mpris.py` | Register QtDBus MPRIS objects on existing session bus | No direct child invocation found; service activation elsewhere would be external system work | No | MPRIS registration YES; no dbus-launch subprocess requested by product code |
| `integrations/global_hotkeys.py:97–112,126–155` | Windows media-key registration via ctypes | None | No | Linux install returns immediately; Windows calls user32 APIs in-process |
| `ui/main_window.py:2231` | User explicitly opens logs folder via QDesktopServices | Desktop handler/file manager, platform dependent | No | NO: user-action path, not startup |
| `core/bootstrap_recovery.py`, `core/database.py`, `utils/sqlite_store.py`, `core/local_library.py` | Database open, migration, backups/index queries | None found: SQLite/filesystem calls in-process | Rows affect query/migration work, not a subprocess trigger found here | Database work YES; helper process NO in audited sources |
| `native/liteplayer-runtime/build.rs:47`; native crate build scripts | Compile native artifact | rustc/pkg-config/compiler helpers at build time | No | NO runtime trigger. Rust runtime `.spawn` occurrences inspected are threads; no runtime `Command::new`/fork found |
| `perf/cgroup.py:195`; `scripts/perf/cgroup_gate.py` | Harness creates blocked worker, moves only its PID into fresh cgroup, releases gate, execs requested worker | Python gate **execs in the same PID** into launch_probe.py | No | YES, root worker; does not by itself explain a second cgroup PID |
| `perf/evidence.py:20`, `perf/environment.py:29–51`; `run_perf0.py` audio-route probes | Harness environment/route/provenance checks | lscpu/free/lsblk/findmnt/ffmpeg/pactl/gdbus/git/etc. | No | Harness commands run outside workload cgroup. External ffmpeg here is a version probe, not playback |
| `perf/datasets.py:32`; `scripts/perf/workload.py:26`; `run_perf0.py:413` | Dataset generation; deterministic REALISTIC_WORKLOAD mode | ffmpeg; multiprocessing Python workers | Generator depends on corpus construction | NO in ISOLATED startup. Synthetic workload helper is not started in this mode |

Searches covered `subprocess.Popen/run`, `QProcess`, `multiprocessing`,
`ProcessPoolExecutor`, `os.fork`, `os.posix_spawn`, `os.system/popen`, shell
commands and native process builders. No direct production Python process
creation site was found. This is source coverage, not proof about arbitrary
native dependency behavior. Actual lifecycle trace and source stack provide the
runtime attribution; Qt/FFmpeg/VLC names in logs alone provide none.

Installed dependency versions: python-vlc 3.0.21203, mutagen 1.48.1,
yt-dlp 2026.8.19, pypresence 4.6.2; Python 3.14.8. Native libVLC reported
3.0.24 in the retained run. Local source hashes/snapshots accompany DIAG1.
