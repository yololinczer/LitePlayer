# LitePlayer 0.6 native app

Independent Rust + Slint entrypoint for a local library, imported playlists and online audio. See the [installation guide](../../docs/release/native-install.md) for source matching and mixed playlist queues. The Python application retains its own profiles.

Build the default Winit + software renderer:

```sh
SLINT_STYLE=fluent cargo build --manifest-path native/Cargo.toml --release -p liteplayer-app
```

Use the same FFmpeg, PipeWire, pkg-config and libclang prerequisites as the existing Native workspace. Slint is pinned to 1.18.1, default features disabled; Qt is not enabled. An explicit GPU alternative is `--no-default-features --features gpu`. Do not enable both for the product build.

Create an independent profile and scan your music without migrating a legacy database:

```sh
install -d -m 700 /tmp/liteplayer-native-preview
native/target/release/liteplayer-app \
  --library /tmp/liteplayer-native-preview/library.db --create \
  --scan /path/to/music \
  --control /tmp/liteplayer-native-preview/control.sock
```

Subsequent runs omit `--create`; exclusive creation intentionally refuses an existing file. An existing database must already have the Native Library schema. Scanning uses the Native scanner on a separate worker. The UI loads at most 100 native results/page; Next page uses revision-checked native cursors.

Ctrl+K or `/` focuses search (the shortcut matches the physical K key on Latin and Russian ЙЦУКЕН layouts). Arrows select results, including while editing search. Enter plays the selected result; Escape clears search and returns focus. Space toggles playback outside the text field.

Queue navigation (UX-Q01): double-click/Play Now appends an occurrence and plays it without touching the existing waiting queue (a selection already queued replays that occurrence); nothing is reordered or destroyed, and the previous current track becomes reachable through playback history owned by the queue reducer. Previous restarts the current track when the confirmed position is more than 3 s in; otherwise it returns to the most recent history entry, and with empty history is rejected as `No previous track` instead of guessing. Next always continues through the live queue order and never breaks EOF/gapless preparation. Play Next inserts at the head of the pending queue, after entries consecutively added via Play Next, without interrupting the current track; Add to Queue appends at the end. Every playback action uses the existing Native queue authority; repeated instances of one track remain distinct occurrences.

Transport (UX-Q01.2): Play/Pause and Space control the authoritative session independently of the library selection. After the queue ends, Pause is a no-op; Play starts the next waiting occurrence, or restarts the completed current occurrence from the beginning if it is still queued. Play with a stopped queue starts its first occurrence; an empty queue reports `NoNext`. Once the native terminal drain is committed, its endpoint wins: Pause/Resume are no-ops until natural completion and normal queue advancement. Add and Play Next after EOF only change the future queue and wait for Play. Play Now/double-click remains the explicit action for immediately playing a library selection.

X/Quit retires the process; explicit Hide preserves playback. Relaunch with the same profile to restore it, or use the control endpoint. There is no tray/global hotkey. Reopen and quit using the same native executable, with no Python client:

```sh
native/target/release/liteplayer-app --show /tmp/liteplayer-native-preview/control.sock
native/target/release/liteplayer-app --hide /tmp/liteplayer-native-preview/control.sock
native/target/release/liteplayer-app --quit /tmp/liteplayer-native-preview/control.sock
```

These client commands do not construct another audio host or open the library. Quit requests asynchronous retirement; the application joins all owners before successful process exit. In-window Quit also works. The control socket has mode 0600 and bounded requests. `--headless --control SOCKET` provides the same host/library baseline without initializing a window.

Position is the existing logical presentation clock; it is not sample-exact physical device consumption. Seek is enabled only with current authoritative capability and exact duration. Source/library failures stay visible. A selection made before current search results are projected is rejected visibly; it never plays an older result.

The RCG-07 report, actual screenshots, process maps, binary/source hashes, independent PCM comparisons and raw measurements are under `reports/rust_core/rcg07-native-slint`. Qualification Python files orchestrate owned fixtures/processes only; the application and its native reopen client do not import Python, Qt or VLC.

## UI-0 ordinary launch

Run `liteplayer-app` without arguments. It creates the native database at
`$XDG_DATA_HOME/liteplayer-0.2/library.db`, or `$HOME/.local/share/liteplayer-0.2/library.db`
when XDG_DATA_HOME is unset/relative. Existing files are validated, never replaced.
No working-directory dependency or separate config file is needed: the fixed
profile path and registered roots in SQLite are the persisted configuration.
`--library PATH` takes precedence for that invocation and never silently falls
back to the default. It does not change the ordinary-launch profile.

Use **Browse…** (optional system `zenity`) or enter a directory path and choose
**Add folder**. Registration and scanning use the native Library on a cancellable
worker. Empty libraries are normal; status shows scan progress and access errors.
Imports are explicit; reopening never rescans automatically. Re-add a folder to
resume an interrupted scan using the scanner's unchanged-file handling.

**X and Quit terminate normally. Hide is explicit.** Relaunch with the same
profile to restore a hidden or released window. The first process holds an
OS file lock beside the canonical database for its entire lifetime; subsequent
launches read its IPC address and send Show before opening SQLite or audio.
A headless owner rejects Show; another owner is never created in that case.
All native app versions sharing a database must honor this guard (older binaries
and external SQLite clients are outside its scope).

The default mode-0600 socket is `liteplayer-<profile-hash>.sock` in
`$XDG_RUNTIME_DIR` (database directory if unavailable). `--control SOCKET`
overrides it. Existing `--show/--hide/--quit SOCKET`, headless and CLI scan commands
remain supported. A stale socket can be reclaimed only after acquiring the
profile lock; a live endpoint is never unlinked. Lock files intentionally persist;
the kernel releases the lock on process death. Query, selection, folder entry,
window size and playback survive UI recreation within the session.

A clean Quit saves the queue beside the catalog in
`library.db.queue`. On launch, LitePlayer checks the tracks against the current
catalog and opens the queue stopped. Order and duplicate entries are preserved.
Tracks unavailable at launch are skipped with a message. If the queue is left
unedited, reopening after reconnecting the music folder can recover those tracks.
Stable online entries are restored with the rest of the queue. Network access
still starts disabled. Expiring links, playback position, history and Undo are session-only. A forced
process kill can discard changes since the last clean Quit.

Targeted product check (private PipeWire, temporary XDG directories):

```sh
python3 tests/qualification/run_ui0_lifecycle.py \
  --binary native/target/debug/liteplayer-app --platform x11 --out /tmp/ui0-x11
# Repeat with --platform wayland and another output directory.
```

## Native release and verification

The release uses the locked dependencies and the Slint software renderer. The
packager checks the desktop entry and runs the staged executable with `--help`.
It includes the desktop icon, runtime library names, installation guide and
checksums. See the [installation guide](../../docs/release/native-install.md)
for build requirements, upgrade, and removal.

```sh
bash scripts/package_native_release.sh
```

Run under each available display backend with separate output directories:

```sh
python3 tests/qualification/run_ui0_lifecycle.py \
  --binary "$HOME/.local/bin/liteplayer" --platform x11 --out /tmp/lp-release-ui0-x11
python3 tests/qualification/run_ui1b_lifecycle_closure.py \
  --binary "$HOME/.local/bin/liteplayer" --platform x11 --out /tmp/lp-release-life-x11
python3 tests/qualification/run_native_playback.py \
  --binary "$HOME/.local/bin/liteplayer" --platform x11 --out /tmp/lp-release-playback-x11
python3 tests/qualification/run_native_release.py \
  --binary "$HOME/.local/bin/liteplayer" --platform x11 \
  --catalog-1k /path/to/1k.db --catalog-10k /path/to/10k.db --catalog-100k /path/to/100k.db \
  --query "known search term" --out /tmp/lp-release-scale-x11
```

Pass any combination of the three sizes. The `--catalog-*` inputs are static,
checkpointed SQLite snapshots. Use `--music-1k`, `--music-10k` or
`--music-100k` in place of the corresponding `--catalog-*` option to measure
an import into a fresh database. The report records the binary hash, startup
through first library page for existing catalogs, display readback, navigation
timings, current and peak RSS, PSS, CPU and file descriptors. The playback
runner uses generated FLAC, MP3 and AAC/M4A tracks and a private PipeWire sink.
