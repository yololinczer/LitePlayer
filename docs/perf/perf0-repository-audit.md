# PERF0.0 repository audit

Audit date: 2026-10-27 Asia/Almaty. No AGENTS.md found in repository or ancestors.
HEAD: `ef51859b9ea89ee9b640cab4ce2a7d775da57f73`. Existing working tree is heavily
modified/untracked; these changes predate PERF0 and were preserved. HEAD alone
does not identify the measured product. Runs record a source content digest.

| Subsystem | Implementation / source | Startup and hidden-window behavior |
|---|---|---|
| Entry / bootstrap | main.py:17; core/bootstrap_recovery.py | Logging, QApplication, synchronous primary profile migration/recovery, MainWindow, desktop media, Show, exec. Recovery modal prevents valid startup. |
| Persistence | core/database.py:26; utils/sqlite_store.py; utils/paths.py:211 | SQLite, schema migrations/backups; isolated LITEPLAYER_DATA_DIR prevents consumption of real profile. |
| Local library | core/local_library.py:39; services/library_service.py:153 | SQLite folders/tracks/membership; real Mutagen metadata reader; explicit scan. Startup async snapshot refresh. Two bounded pools (scan/query), queued results, generation cancellation. |
| Search | core/local_library.py:130; ui/main_window.py:3239; ui/library_view.py:182 | Global local SQL search on text changes (limit20, normalized instr); remote Enter path separate. Library filter scans loaded Python rows synchronously and returns all matches. No universal shared search latency. |
| Queue | ui/main_window.py:253; ui/queue_view.py:18 | Python queue entries/traversal, QAbstractListModel, deferred session side effects; settings restore on startup. 10K is stress only. |
| Eager UI | ui/main_window.py:881–1287 | Appearance/background controller, cache, preparation/audio wrapper, queue, local service, stats backfill/recommendation service, lyrics manager, main pages, queue and library views. |
| Lazy UI | ui/main_window.py:957,1022 | Equalizer dialog, actual artist/album content deferred. |
| Covers | utils/cover_loader.py:85,126 | Lazy singleton; synchronous memory/disk lookup, asynchronous Qt network on misses, coalesced URLs. No covers in current synthetic perf corpus: cost NOT measured. |
| Lyrics | integrations/lyrics_manager.py; ui/main_window.py:6066 | Fetch follows current track independently of visible lyrics page. Hidden state does not itself disable fetch. |
| Recommendations | core/recommendations.py:953; ui/main_window.py:939,2653,6446 | Synchronous history backfill at startup; request jobs on page navigation/refresh. |
| Native bridge | audio/native_backend.py:212; audio/engine.py:614 | Native backend created on selected route, bounded preparation workers and 50ms Qt polling. Current binary found in build/lib.linux-x86_64-cpython-314, not normally importable in .venv. |
| Compatibility audio | audio/engine.py:870,932 | VLC/Qt compatibility initialization; legacy VLC polling 200ms. Native benchmark must assert committed NATIVE backend; no silent comparison with legacy path. |
| Desktop media | integrations/mpris.py; integrations/global_hotkeys.py; integrations/discord_rpc.py | MPRIS session service started by main; hotkeys initialized, Discord sync via main timer. Shared audio-server resource use is external to process-tree PSS/CPU. |
| Logging | utils/logging_setup.py:31,60,92 | INFO console, rotating DEBUG file (2MiB, 3 backups), Qt message handling; default retained in benchmarks. |

## Background activity classification (static audit, not profiling)

| Activity | Visible / hidden | Classification | Evidence limit |
|---|---|---|---|
| Main 250ms position/Discord timer | starts eagerly, no visibility stop; ui/main_window.py:1435 | necessary during playback; hidden stopped necessity unknown | timer existence is not measured CPU/wakeups |
| Native 50ms polling | when native backend exists; audio/native_backend.py:212–245 | necessary observation mechanism under current architecture | hidden/paused overhead not measured |
| VLC 200ms timer | compatibility engine path | necessary for that backend; separate from native | no backend cross-substitution |
| Lyrics requests | track changes, independent of page | unknown for QUIET claim | network attribution not measured |
| Queue persistence/availability | zero-delay coalesced side effects | necessary persistence; cost unknown | background file checks/writes not yet sampled |
| Recommendations | explicit page/refresh jobs | necessary when requested | no evidence of periodic hidden refresh |
| Scan | explicit config/rescan | necessary when requested | must settle before resource scenarios |
| Close to tray | closeEvent hides and ignores close | keeps timers/audio active | benchmark uses hide explicitly; Gate B still required |

These are measurement leads, not measured bottlenecks. No performance fixes,
queue semantic changes, architecture changes or rewrite were made.
