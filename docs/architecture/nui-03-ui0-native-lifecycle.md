# NUI-03-UI0 — Native lifecycle and first run

## G0: baseline audit (before implementation)

Baseline HEAD `f7485adf555afee10539ead88284c1425353504c`, branch `fix/eof-auto-01`.
The working tree already contained app, library, runtime and queue changes and
research artifacts. Full tracked diff, status and copies of touched app sources
were saved in `/tmp/liteplayer-ui0-baseline` before edits. No reset, clean,
commit, rebase or push. UI-0 changes are confined to the app, its launcher,
targeted qualification and this report. Existing authority/audio/queue code is
not changed.

| Action | UI state | Core state | Restore available | Current behavior | Required change |
|---|---|---|---|---|---|
| Start | visible | one `Application` | yes | `main.rs::main` requires `--library`; `Application::start` spawns adapter | default XDG profile; lock before DB/owner |
| Create | visible | unchanged | yes | `ui.rs::UserInterface::attach` owns `Option<MainWindow>` | reuse |
| X/Close | hidden | continues | only opt-in IPC | `attach::on_close_requested` calls hide | X requests shutdown |
| Hide | hidden | continues | only opt-in IPC | `hide` / `on_hide_ui` retain component | provide default IPC and relaunch |
| Release | released | continues | only opt-in IPC | `release` takes/drops component; clears model caches | preserve navigation/geometry; prove Weak expiry |
| Restore | visible | unchanged | optional socket | `show` attaches if missing and refreshes projection | reuse; prevent stale callbacks |
| Quit | stopping → stopped | retires | n/a | Bridge shutdown → adapter host.shutdown/library.join → app.join | retain; join scanner/control on every exit |
| Headless | released | running | IPC Quit, no GUI | requires explicit `--control`; Show rejected | retain contract |
| IPC Show/Hide/Quit | according to command | same host | opt-in | `control.rs::Control` bounded channel; main `execute` | default endpoint; safe socket cleanup |
| Playback hidden/released | hidden/released | same session | opt-in | adapter owns `SessionHost`; UI owns no audio | regression verification |
| DB initialization | before UI | not started | n/a | `--create` exclusive file; `Library::open`; otherwise Reader validates | exclusive first-run creation, no fallback |
| Register/scan | any | same host | n/a | CLI scan worker calls `Library::add_root` then `scan` | UI request on cancellable joined worker |

Ownership: main owns `Application` (then Rc/RefCell in event-loop timer);
`Application` owns adapter JoinHandle. Adapter worker owns `SessionHost`, which
owns `PlaybackRuntime` and its single native ApplicationOwner. `Application::Drop`
calls join. Adapter calls host.shutdown (request shutdown, runtime shutdown,
quiescent retirement), joins library worker and publishes retired snapshot.
Native retirement releases sources/media descriptors. UserInterface alone owns
the Slint component; callbacks capture Weak handles and shared bounded projection.

Timers/workers: main Slint timer 25 ms (IPC + visible-only refresh); adapter
10 ms; library worker 5 ms with DB revision check every 500 ms; control accept
5 ms; headless 25 ms. SearchService owns a separate search worker. CLI scanner
is cancellable and joined after event loop. Slint event-loop exit explicitly
releases UI, shuts bridge down and joins app. Backend/attach failure relies on
Application Drop. Release does not end the event loop (`run_event_loop_until_quit`).
Existing tests cover projection recreation but no default first-run or
cross-process owner guard. SessionHost's in-process atomic guard cannot prevent
another process from opening the same profile. No native desktop launcher found.

## Implementation and verification

Completed below; backend status is based on actual native GUI launches.

## Implemented behavior

`src/profile.rs` resolves the product database independently of the working
directory: absolute `XDG_DATA_HOME/liteplayer/library.db`, otherwise
`HOME/.local/share/liteplayer/library.db`. `--library PATH` overrides it for that
invocation; `--create` remains exclusive and refuses existing files. Missing
explicit databases, corrupt databases and permission errors never fall back to
another profile. Only a missing default database is initialized automatically,
using exclusive file creation (0600) followed by existing `Library::open`.
Existing files are validated through `LibraryReader::revision`.

No independent config file or profile-selection UI was needed. The stable XDG
path identifies the default profile across processes, and SQLite's existing
transactions persist registered roots. Consequently there is no small JSON
configuration to update non-atomically. CLI overrides intentionally do not rewrite
the default profile. An explicitly deleted default DB becomes a new empty library
on the next ordinary launch; it is not a dangling saved pointer to another DB.

Before opening SQLite, starting the scanner or constructing `Application`, main
acquires `profile::Instance`'s OS file lock beside the canonical database. The
lock file stores the current control address, including a custom `--control`.
A second launch reads that address and sends existing `show`, with a bounded
startup wait; it opens neither the library nor another audio owner. Headless
owners reject Show and retain exclusivity. Canonical paths cover relative paths
and symlink aliases. Lock files persist; the OS releases the lock on process
exit/crash. No new single-instance dependency/framework was introduced.

The mode-0600 default socket is `liteplayer-<database-hash>.sock` in absolute
`XDG_RUNTIME_DIR`, falling back to the database directory. The explicit socket
option and existing protocol remain supported. A socket is reclaimed after a
crash only while holding the profile lock and after connection refusal; live
endpoints and non-socket files are not removed. `Control::drop` joins its worker
and unlinks only the inode it originally created, preserving replacements.

**X and Quit request complete shutdown. Hide is an explicit action, with the
supported Restore action being another launch of the same profile or existing
IPC Show.** Background actions are enabled only after the app establishes IPC.
The new `resources/io.liteplayer.Native.desktop` launches `liteplayer-app` without
arguments; installation instructions are in the app README. No tray is required.

`src/setup.rs::Setup` owns one cancellable import/dialog worker. UI **Browse…**
uses optional system `zenity --file-selection --directory`, without a shell.
The editable folder path plus **Add folder** works without zenity. Both feed the
same bounded request path. The worker checks access, calls existing
`Library::add_root`, then existing `Library::scan`; playback resolution still
passes through LibraryReader authorization. It never introduces LegacyLocal,
a second metadata DB or a different scanner. Setup progress is projected by the
existing visible refresh; the Library worker's existing revision check refreshes
results after import. No scan blocks Slint. Duplicate pending requests are
ignored while an import/dialog is busy. Quit cancels the scanner/chooser and
joins/reaps them. Reopening does not rescan. Re-adding a folder is the explicit
retry/resume operation.

First-run states reuse existing empty-library projection (`No tracks found`)
and expose SCANNING, READY, SCAN_ERROR, PERMISSION_ERROR and DATABASE_ERROR
messages. Empty folders finish successfully. Corrupt/unsupported media or
partial scans show a retryable scan error. An ordinary no-argument launch failure
also displays `ui::show_startup_error` in Slint, without creating an audio owner;
explicit developer commands continue reporting failure through their exit status.

## Release, persistence and resources

`UserInterface::release` still drops `Option<MainWindow>` and UI model caches.
The existing authoritative Application/SessionHost/QueueReducer remain alive.
Callbacks use the existing Weak pattern; recreated windows receive one set of
callbacks. Query, identity-based selection and the existing library/queue page
projection survive recreation. Folder entry and window size now also survive
within the session. The setup worker belongs to application scope, so releasing
UI during import neither duplicates nor abandons the operation.

| Data | Across GUI recreation | Across process restart |
|---|---|---|
| Default profile path | yes | deterministic XDG path |
| CLI profile override | yes | only if passed again |
| Registered roots / imported metadata | yes | native SQLite |
| Queue, current occurrence, history, Undo | same core | no new persistence |
| Search, selected row, current page | yes | no |
| Window size, folder entry | yes | no |
| Library/queue scroll offsets, window position | no added contract | no |

The baseline was built from the dirty working tree before app edits and measured
on X11, idle, using a private PipeWire daemon. The final debug/default software
build was measured on both real Winit backends with temporary XDG profiles and
private PipeWire. These are single approximately 2-second CPU windows, not a
performance benchmark; scheduling and allocator retention affect results.

| Build/backend/state | CPU % of one core | RSS KiB | PSS KiB | Threads | FDs |
|---|---:|---:|---:|---:|---:|
| Baseline X11 visible idle | 1.00 | 86176 | 70013 | 11 | 30 |
| Baseline X11 hidden idle | 1.00 | 86176 | 70013 | 11 | 30 |
| Baseline X11 released idle | 0.50 | 83360 | 68605 | 11 | 29 |
| UI0 X11 visible idle | 0.50 | 87584 | 73460 | 12 | 31 |
| UI0 X11 hidden idle | 0.99 | 87584 | 73460 | 12 | 31 |
| UI0 X11 released idle | 0.49 | 84776 | 72060 | 12 | 30 |
| UI0 Wayland visible idle | 0.49 | 91876 | 74032 | 11 | 34 |
| UI0 Wayland hidden idle | 0.99 | 84968 | 70575 | 11 | 31 |
| UI0 Wayland released idle | 0.99 | 85032 | 70639 | 11 | 31 |
| UI0 X11 released playing | 2.47 | 95464 | 80969 | 13 | 44 |
| UI0 Wayland released playing | 1.98 | 94592 | 79433 | 12 | 45 |

The extra idle application thread is the bounded import worker (100 ms receive
wait). Existing adapter/library/IPC polling remains: measured idle CPU is low,
and those workers serve core authority/authorization/reopen. No reactive rewrite
or speculative polling optimization was justified. The main 25 ms timer is
application-owned and remains necessary for IPC and asynchronous retirement;
window refresh is skipped while hidden/released. There are no per-component
poll timers/subscriptions or artwork resources in this slice.

Software rendering does **not** support the rendering notifier here
(`rendering_observed=false`); zero frame-counter deltas therefore are not proof
of zero rendered frames. The stronger release checks are expired old Weak,
absence of lifecycle-generated playback commands, same native generation and
queue, and one callback per explicit action over 12 component cycles. No claim
of complete Slint allocator/renderer-memory reclamation is made.

## Executed checks

- `cargo build --manifest-path native/Cargo.toml -p liteplayer-app`: PASS.
- `cargo test --manifest-path native/Cargo.toml -p liteplayer-app --features rcg07-tests`:
  **29 library/UI tests + 2 binary profile/control tests PASS**; 1 pre-existing
  explicitly ignored synthetic performance test; doctests PASS (zero cases).
  A transient rustdoc name-resolution failure during concurrent builds disappeared
  on the final serialized run. The saved baseline doc-only build also passed.
- `cargo test --manifest-path native/Cargo.toml -p liteplayer-library`:
  **24 PASS**, including authority, root locks, interruption and cancellation.
- `cargo test --manifest-path native/Cargo.toml -p liteplayer-queue`:
  **22 unit + 2 scalability checks PASS**; no queue code changed.
- New `tests/qualification/run_ui0_lifecycle.py`: **X11 PASS, Wayland PASS**.
  Both actually launched the native Slint/Winit/software GUI. Missing config/default
  DB, empty folder, FLAC folder, spaces/Cyrillic paths, missing source, directory
  permission failure, DB permission failure, corrupt saved/default DB, missing
  explicit DB, repeat launch without reimport, explicit CLI DB/create/scan,
  explicit control and headless mode were exercised with isolated XDG state.
- Both backends: 20 alternating Hide/Release → relaunch cycles during native
  playback preserved exact current occurrence, native generation, queue and title;
  position advanced while hidden/released. X/Close, Hidden → Quit and Released →
  Quit exited successfully, joined owners and removed the socket/process.
- Both backends: a real running native scan was cancelled by Quit, its SQLite
  scan epoch recorded `cancelled`, and explicit retry completed on the next run.
  Browse was invoked and Quit reaped the owned chooser child. Folder selection
  itself was automated through the same Add-folder callback/path-entry flow;
  manual selection inside zenity was not tested.
- Additional X11 recovery run: owned process killed while idle; restart acquired
  the released kernel lock, reclaimed its stale socket and exited normally.
- Existing `run_playback_lifecycle.py --platform x11 --label ui0-playback-regressions`:
  **visible/hidden/released PASS**, including EOF advancement, ended-state restore,
  transport/seek/replay/Previous and 10 repeated hide/show cycles per mode.
- `desktop-file-validate native/liteplayer-app/resources/io.liteplayer.Native.desktop`: PASS.
- `git diff --check`: PASS. Historical adapter source is byte-identical to the
  saved baseline. Comparison of full tracked diffs confirms all newly changed
  tracked sections are within `native/liteplayer-app`; library/runtime/queue/audio
  and the PCM oracle are untouched. No historical tests were removed.

Evidence (local, intentionally ignored reports directory):
`reports/rust_core/nui03-ui0/` contains baseline diff/status, UI0-only source
patch, build/test logs, binary SHA-256, raw resource observations, X11/Wayland
results and first-run/ready screenshots. Full existing playback traces are in
`reports/rust_core/rcg07-native-slint/ui0-playback-regressions/`.
The initial pre-edit preservation copy remains in `/tmp/liteplayer-ui0-baseline`.

## Remaining limits

- Verified debug/default software renderer; GPU renderer and packaged distribution
  installation are NOT_TESTED. Desktop entry is supplied with installation instructions.
- X11 Show restores visibility; Wayland Show is subject to compositor focus policy.
  No global focus-stealing/tray mechanism was added.
- The instance guard protects cooperating app versions using the canonical DB
  path, not old binaries, external SQLite writers or hard-link aliases. Existing
  Library transaction/root-scan locking remains unchanged.
- If XDG_RUNTIME_DIR is absent and the database directory is too long for a Unix
  socket, startup reports an error; `--control` with a short path is the override.
- No cross-process queue/history/Undo or window-geometry persistence was added.
- No new audio correctness/PCM certification claim: audio internals and oracle
  remain unchanged. Playback preservation is observed through native session facts.

## Final status

```text
UI0_BASELINE_PRESERVATION: PASS
UI0_EXISTING_LIFECYCLE_AUDIT: PASS
UI0_WINDOW_CLOSE_POLICY: PASS
UI0_HIDE_RESTORE: PASS
UI0_RELEASE_RECREATE: PASS
UI0_CORE_CONTINUITY: PASS
UI0_NO_DUPLICATE_OWNERS: PASS
UI0_FIRST_RUN: PASS
UI0_LIBRARY_REGISTRATION: PASS
UI0_CLI_COMPATIBILITY: PASS
UI0_IPC_RESTORE: PASS
UI0_RESOURCE_LIFECYCLE: PASS
UI0_NATIVE_REGRESSIONS: PASS
UI0_WAYLAND: PASS
UI0_X11: PASS
UI0_OVERALL: PASS
```

Next UI stage: compact Library source management (list registered folders,
explicit rescan/retry and clearer empty/error messages), using the same native
registration/reader contracts. It was not started as part of UI-0.
