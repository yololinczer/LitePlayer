# NUI-03-UI1 — Native Library & Navigation Integration

UI1-A2 Functional Integration: PASS. GUI Acceptance: PASS (X11/Wayland). Resource Scale: NOT_TESTED. Visual Design: NOT_STARTED. See the A2 section below; A1 results are historical.

## Baseline and G0

HEAD `f7485adf555afee10539ead88284c1425353504c`. Existing dirty tree includes UI0,
queue, source authority and research changes. Saved tracked patch, status and
copies of initially edited app files in `/tmp/liteplayer-ui1-baseline`. No commit,
reset, clean, rebase or push. Evidence: `tests/qualification/ui1/` (raw build/test
logs and commands). These logs include intermediate failures and are not all
successful runs.

| User action | Existing API | Existing UI | Missing behavior | Minimal change |
|---|---|---|---|---|
| Browse tracks | LibraryReader::page(Sort::Title) | 100 rows + Next | Rich metadata | Add duration; retain ListView |
| Browse albums | LibraryReader::albums | None | Navigation | Project AlbumId entities on library worker |
| Browse artists | LibraryReader::artists | None | Navigation | Project ArtistId entities on same worker |
| Open album | page(Sort::Album(id)) | None | ID-based detail | Reuse track page and queue callbacks |
| Open artist | page(Sort::Artist(id)) | None | ID-based detail | Same page API |
| Search | SearchService, SearchQuery | First 100 only | Continuation absent in API too | Revision-bound search cursor + lookahead |
| Next search page | None | Next clears query | Preserve query and ranked order | Extend native search; retain 100-row projection |
| Play / Next / Append | Command::Select → authorize → SessionHost | Implemented | Preserve authority | Reuse unchanged commands |
| Back | None | None | Parent navigation | Session view stack (bounded 16) |
| Folder rescan | add_root + scan | Add folder only | Registered roots | Bounded roots query, reuse SetupHandle |
| Release/recreate | UserInterface::release/attach | Implemented | Retain new navigation | Keep view stack outside component |

`ItemSummary`: ItemId, title, artist, album, duration, availability, artwork flag.
`ItemDetail` adds effective AlbumId, artist IDs, album artist, disc/track/year and
provenance. Album identity is already independent of title. Artist/album summaries
have track counts; no year or decoded artwork. Existing detail calls use effective
IDs and honor overrides. No schema migration is introduced.

Search previously had no pagination contract. It now has a revision/query/field
bound continuation with rank, weighted score, normalized title and ItemId. SQL
returns limit+1, publishes at most limit, and uses the extra row only to determine
continuation. UI Next preserves the query. SearchService cancellation and bridge
generation rejection remain authoritative. Library revision polling refreshes the
current view every 500 ms. Publication errors clear track and entity projections.

## Implemented functional surface

Tracks, Albums and Artists buttons, entity lists, double-click/Enter to open,
parent Back button, album and artist track pages through native Sort, ordinary
track Play/Play Next/Add callbacks, search continuation, track durations,
registered folder list and Rescan/Retry through the existing single setup worker.
Entity projections carry IDs separately from track summaries; they cannot become
fake playable tracks. Entity query publication verifies revision before/after.
Entity models are reused on playback ticks. Source panel and entity list height
are bounded. No artwork decoding/cache or additional audio/library/queue owner.

Keyboard arrows select entities or tracks; Enter opens an entity or plays a track.
Ctrl+K and slash, search typing and Space behavior are inherited. Search focus
is retained across component recreation. Navigation stack remains in UserInterface;
the adapter worker retains current view and pagination independently of the window.

## UI1-A1 limitations (historical; superseded by A2)

- Album/artist lists currently show only the first 100 entities. Prefix search,
  entity continuation and artist-to-album navigation remain outstanding.
- Back restores the parent view but does not restore its cursor, stable selection,
  scroll position or previous search string. Existing stable track selection only
  applies to updates within a displayed generation.
- Album detail currently uses the ordinary track list: named header, year,
  disc/track numbers and group actions remain outstanding.
- Opening artist/album directly from a track has not been wired.
- No group queue commands have been added; individual existing actions remain.
- Search continuation rejects stale revisions; automatic first-page recovery after
  that rejection remains to be improved.
- Source list bounded at 100 registered folders; no destructive removal.
- Loading/empty/error presentation and keyboard/mouse acceptance need further work.
- UI1-B visual system, responsive polish and full product acceptance are pending.

## Model handoff

The requested GPT-6.1 Terra change has not occurred. The current chat tools do not
expose an in-place model switch. UI1-A must be completed before starting UI1-B;
this report does not represent a model handoff or a Visual Freeze.

## Verification and resources

See raw logs in `tests/qualification/ui1/`. No release-mode resource/scale claim,
50–70 MB promise, 10k responsiveness claim or screenshot claim is made here.
Large-library, album/artist latency, scroll stalls and full-process measurements
remain NOT_TESTED. Existing UI0 evidence is historical and not UI1 evidence.

## Next stage

Complete the remaining UI1 gates and presentation pass before UI2. Proposed UI2:
full Now Playing and a fast everyday playback workflow; not started automatically.

## Verified results (debug)

- `library-final.log`: 25 tests passed, including 251-result search pagination,
  duplicate titles, query mismatch and revision rejection.
- `app-final.log`: 30 app tests passed, 1 ignored; 2 main tests passed.
  Includes entity identity/late-projection and existing repeated release regression.
- `build-verified.log`: real native Rust/Slint dev build passed.
- `queue-final.log`: queue tests passed; authoritative queue processing unchanged.
- `x11.log`, `wayland.log`: UI0 lifecycle runner PASS on both platforms, including
  background playback, release/recreate and single owner recovery.

Real GUI captures (not mockups):

![X11 ready](../../tests/qualification/ui1/x11/ready.png)
![Wayland ready](../../tests/qualification/ui1/wayland/ready.png)

These screenshots show the functional integration, not finished UI1-B styling.
They exercise UI0 startup/import, not all UI1 navigation acceptance scenarios.

### Lifecycle resource samples

Debug binary, tiny generated corpus, isolated PipeWire. CPU percentages are short
samples collected by the existing runner (startup work may affect visible idle).
They do not establish steady-state idle or large-library performance. Release
measurements and 100/1k/10k/100k library workloads remain NOT_TESTED.

| Backend | State | RSS KiB | PSS KiB | Sample CPU % |
|---|---|---:|---:|---:|
| x11 | visible-idle | 89632 | 75243 | 11.36 |
| x11 | hidden-idle | 89640 | 75251 | 0.49 |
| x11 | released-idle | 86832 | 73851 | 0.49 |
| x11 | released-playing | 97416 | 83300 | 2.96 |
| wayland | visible-idle | 93768 | 78825 | 6.41 |
| wayland | hidden-idle | 86724 | 75142 | 0.99 |
| wayland | released-idle | 86724 | 75112 | 0.49 |
| wayland | released-playing | 96768 | 83410 | 3.47 |

## UI1-A1 status (historical)

```text
UI1_BASELINE_PRESERVATION: PASS
UI1_EXISTING_API_AUDIT: PASS
UI1_TRACKS: PARTIAL
UI1_ALBUMS: PARTIAL
UI1_ARTISTS: PARTIAL
UI1_SEARCH: PARTIAL
UI1_PAGINATION: PARTIAL
UI1_NAVIGATION: PARTIAL
UI1_KEYBOARD: PARTIAL
UI1_VISUAL_SYSTEM: PARTIAL
UI1_LIBRARY_ACTIONS: PARTIAL
UI1_SOURCE_MANAGEMENT: PARTIAL
UI1_ASYNC_CORRECTNESS: PARTIAL
UI1_UI0_LIFECYCLE_PRESERVATION: PASS
UI1_LIBRARY_SCALE: NOT_TESTED
UI1_RESOURCE_MEASUREMENTS: PARTIAL
UI1_X11: PASS
UI1_WAYLAND: PASS
UI1_REGRESSION: PASS
UI1_OVERALL: PARTIAL
```

Backend PASS means actual launch/UI0 lifecycle; it does not mark UI1 scenarios
A–F as accepted. Pagination PARTIAL covers completed track/search continuation
but incomplete entity browsing. This delivery does not finish UI1-A or UI1-B.


# UI1-A2 — Complete Native Library Navigation

## Changes and preservation

This pass extends UI1-A1; it does not repeat G0 or introduce a new UI/data owner.
Pre-edit dirty tree preserved in `/tmp/liteplayer-ui1-a2-baseline`: tracked patch,
status and copies of touched sources. HEAD is unchanged. No commits, destructive
Git commands, schema changes, new dependencies, audio/PCM changes or queue/runtime
contract changes. Evidence lives in `tests/qualification/ui1/a2`; intermediate
failed logs remain alongside final runs.

## Context, identity and bounded navigation

The existing stack now stores at most 16 parent `ViewContext` values: bounded
projection, query, page-start cursor, stable ItemId or entity view/ID, track/entity
scroll offsets and search/results focus. It is presentation state, not a Library
store. Back reissues the exact page query/cursor through LibraryReader and applies
the saved selection by ID after the authoritative result. Results are reloaded
rather than trusting cached data after scans. Pagination position and deterministic
ordering reproduce the page in an unchanged revision. Deleted selections become
unselected; reordering within a revision retains the selected ID.

Slint clamps content-y before a replaced ListView has layout. Scroll restoration
therefore runs after a frame (30 ms timer), guarded by wanted generation and Weak
window. Release retains a pending scroll target too; an expired window cannot
receive it. Focus and stable selection are restored after model publication.
If the revision changed, saved scroll is discarded. Hide retains the component;
Release/Recreate retains the parent stack and current presentation context.

Every browse, search, page and restore request has an explicit page-start cursor.
Continuation comes from the current published page, not a hidden worker cursor.
Latest-generation checks protect track and entity publication and effective view
updates. SearchService cancellation is preserved. Revision polling refreshes the
current page from its first page. A stale retained cursor publishes an empty error
state with **Refresh / First page**; refreshing resets the cursor. It never labels
old rows with the new revision.

## Entity continuation and real transitions

`LibraryReader::entity_page` adds revision/query/kind-bound keyset continuation,
limit+1 lookahead, deterministic `(normalized key, ID)` order and at most 100
published rows. Albums with equal titles remain separate IDs. Artist albums use
effective item credits and effective album IDs, including override behavior.
Unreferenced orphan entities are excluded from browsing.

Supported paths: Tracks/Search → effective AlbumId → tracks; Tracks/Search →
effective ArtistId → albums → album → tracks; Albums → album → tracks; Back at
each level. For multiple effective track credits, Open artist chooses the first
ID returned by the current Library detail API (a primary artist chooser is not
introduced). Entity text input filters titles/names by normalized prefix; the
Tracks view uses the existing native full search. Typing a search from an album
switches to native track search instead of mixing global hits into album actions.

Album detail shows effective title/artist, an available year, disc/track numbers,
durations and bounded track pages. Missing artwork is normal. The heading uses
the first non-empty year when an album contains differing year tags; no new album
identity or year model is inferred.

## Group queue actions and atomic rejection

Existing `SessionHandle::insert_sources_with_origins` accepts one complete ordered
source list and records one insertion edit; `replace_sources_with_origins` accepts
one complete list for Play Album. Both use the existing authoritative owner,
queue revision, capacity validation and receipt. No QueueReducer change needed.

Play Album inserts album tracks in native disc/track order at the pending head,
preserves existing occurrences and starts the first inserted occurrence only
after successful receipt. Add Album appends without interrupting playback. New
occurrences carry existing `InsertionOrigin::Album { album_id, library_revision }`.
Library worker resolves every album page and authorizes every file at the displayed
revision before submitting one AlbumReady completion. Capacity is checked before
source authorization and again at adoption; changed queue revision, cancelled
intent, missing file or changed library rejects the group. No serial per-track
queue changes are used. Stop/Next/new transport intent invalidates a late group
completion via the existing intent epoch.

## Acceptance scope and remaining work

The reproducible UI1 runner uses 530 real tagged FLAC files, 272 artists and 272
albums, including 270 duplicate album display titles under different artists,
unknown years and an album exceeding production capacity. It drives attached real
Slint windows through the existing control boundary, dispatches native key and
pointer events, and captures native window rasters. Callback invocation is used
for most navigation buttons; this is not an end-to-end desktop accessibility or
physical mouse-automation suite. Raw JSONL includes every request/response.

Resource Scale remains NOT_TESTED: a 530-track functional corpus and 301-entity
unit corpus do not establish 10k/100k responsiveness, release RSS/PSS or idle CPU.
Visual Design remains NOT_STARTED: only controls needed for A2 and minimum list
geometry were added; existing drag-and-drop regressions remain in the suite.
No UI1-B visual freeze or redesign is claimed.

Source management retains the A1 limit of 100 registered root paths. There is no
source deletion, decoded artwork cache, multi-selection, or new queue focus.
These do not block the functional navigation scope of A2. Recommended next stage,
once the verification below passes: UI1-B presentation and UX; not started here.


## A2 final verification — 2026-11-07

Final binary: `tests/qualification/ui1/a2/binary-final.sha256` (verified after all
runs). Real native Slint dev build: `build-layout-final.log`. App tests on the
final layout: `app-layout-final.log`, **31 passed, 1 ignored** plus **2 main tests**.
That invocation's zero-test rustdoc stage encountered a missing runtime rlib during
shared-output builds; a separate sequential rerun, `doc-verified.log`, passed.
Library: `library-verified.log`, **26 passed**, including the strengthened
301-artist/album continuation test, strict ordering, unique IDs, mismatched
prefix/kind and changed revision rejection. Queue: `tests-final.log`, **22 unit +
2 differential/scalability tests passed**. No test failure remains unresolved.

`protected-baseline.json` compares protected tracked diff blocks against the A2
baseline: queue, runtime, core, engine, audio, PipeWire and FFmpeg diffs are
unchanged. `git diff --check` passes. No user music profile was used: all GUI runs
use isolated profiles, tagged fixture files and owned PipeWire servers.

| UI1 scenario | X11 | Wayland | Evidence |
|---|---|---|---|
| Native typed search, Down, pointer selection, Enter playback | PASS | PASS | `x11-final/trace.jsonl`, `wayland-isolated/trace.jsonl` |
| Track → Artist → Album → tracks | PASS | PASS | same traces + artist/album screenshots |
| Add Album preserves playback and order; one Undo removes whole group | PASS | PASS | same traces, queue receipts in app logs |
| Play Album then Next | PASS | PASS | same traces, native occurrence/generation snapshots |
| Missing source rejects whole album without mutation | PASS | PASS | same traces |
| 257-track album rejects capacity without mutation | PASS | PASS | capacity-rejected screenshots and traces |
| 272 artists/albums, duplicate display titles, continuation to end | PASS | PASS | same traces, no repeated entity IDs |
| Back restores entity ID, scroll and native search page 3 cursor | PASS | PASS | same traces |
| Search focus and selection restored after detail | PASS | PASS | same traces; stable-ID UI unit test |
| Rescan during detail; old Back cursor error and first-page recovery | PASS | PASS | same traces, changed revisions |
| Rapid query replacement | PASS | PASS | same traces; existing generation/cancellation regressions |
| Release/Restore inside Album and Artist detail | PASS | PASS | same owner occurrence/generation; same traces |
| UI0 lifecycle regression, including hidden playback | PASS | PASS | `ui0-x11/result.json`, `ui0-wayland/result.json` |

The final Wayland acceptance was run separately from lifecycle windows. An earlier
parallel desktop run lost compositor focus and failed a focus assertion; isolated
rerun passed without a product-code workaround. Earlier failed runs and the scroll
restoration/layout failures are retained as raw evidence, not counted as passes.
GUI acceptance covers the attached native UI through callback/key/pointer dispatch;
it does not claim exhaustive physical mouse/accessibility automation.

### Real final GUI captures

X11 album detail (all transport controls visible):

![UI1-A2 X11 album detail](../../tests/qualification/ui1/a2/x11-final/album-detail.png)

Wayland artist → albums detail:

![UI1-A2 Wayland artist detail](../../tests/qualification/ui1/a2/wayland-isolated/artist-detail.png)

Queue and capacity captures are adjacent to these files. Final layout keeps entity
and track lists in the same library area rather than stacking both areas. Default
window is 1000×840 with a functional minimum height of 800; compact-window and
visual polish remain UI1-B work. This change prevents new controls from clipping
the existing transport; it is not the visual redesign pass.

### Current separate gates

```text
UI1_FUNCTIONAL_INTEGRATION: PASS
UI1_GUI_ACCEPTANCE: PASS
UI1_RESOURCE_SCALE: NOT_TESTED
UI1_VISUAL_DESIGN: NOT_STARTED

UI1_A2_CONTEXT_RESTORE: PASS
UI1_A2_ENTITY_CONTINUATION: PASS
UI1_A2_EFFECTIVE_ID_TRANSITIONS: PASS
UI1_A2_ALBUM_METADATA: PASS
UI1_A2_GROUP_ACTIONS: PASS
UI1_A2_ASYNC_CORRECTNESS: PASS
UI1_A2_X11: PASS
UI1_A2_WAYLAND: PASS
UI1_A2_UI0_LIFECYCLE: PASS
UI1_A2_REGRESSION: PASS
UI1_A2_OVERALL: PASS
```

These statuses close **A2 functional navigation**. UI1 as a complete product stage
remains PARTIAL until UI1-B and the required scale/resource qualification. A 530-file
functional fixture is not 10k/100k scale evidence, and concurrent lifecycle resource
samples are not steady-state performance claims. No release resource measurements
were added by A2.

Functional blockers are closed. Recommendation: proceed to UI1-B presentation and
UX, including compact-window behavior, coherent visual states and the remaining
UI1 resource/large-library measurements. UI1-B was not started automatically; UI2
Now Playing remains a later stage.

## UI1-B2 Final — Visual System & UX Completion

This section records the final B2 work after B2.1, with remaining gates explicitly
open. Baseline: `/tmp/liteplayer-ui1bfinal-baseline/`; existing dirty changes were
preserved. Only `native/liteplayer-app/src/ui.rs` changed among the previously
modified tracked files (see `ui1b2-final/baseline-preservation.json`). No native
audio, queue, runtime or library contract was edited. No dependencies were added.

### Components and behavior

A shared native LibraryButton supplies olive active state, subtle hover, visible
focus, keyboard Return/Space activation and accessible labels. Ten small local
SVG icons replace navigation and transport glyphs. Navigation, transport and
context actions retain the original callbacks. Escape closes Actions first.
Track titles use serif typography; row numbers and the current item marker are
separate from title text. The current marker uses native ItemId, not title.

Albums now use an adaptive four/two-column grid with square 138px lightweight
placeholders. Artists use two columns on desktop and one in compact windows.
Both render only the bounded entity page (currently up to 100), with original
entity identities and continuation. This deliberately materializes one bounded
entity page, not the SQLite collection. Track ListView remains bounded and
virtualized. Grid keyboard selection adjusts scroll by displayed row.

The 72–80px mini-player uses real previous/toggle/next/seek, a small placeholder,
real title/artist/status and state-dependent play/pause icon. No volume or fake
artwork was added. Comfortable/Compact density and selected identity remain.

### Checkpoints, regressions and geometry

Checkpoint A built and captured the native grid. Checkpoint B introduced common
controls and ran GUI navigation. During qualification two defects were found:

1. A new separate empty-state block shifted synchronous test row geometry;
   it was removed. Existing empty/status reporting remains. Four pointer tests
   failed before correction; all 31 targeted app tests then passed, one ignored.
2. Entity views inherited a maximum window height of 560px, causing automatic
   shrinking. Explicit unbounded maximum height on Window fixes this without
   changing the 760×560 minimum. The GUI runner now asserts actual raster sizes
   for entity views as well as Tracks. Earlier `qualified-*` captures with sizes
   in filenames that differ from the raster are intermediate evidence, not final
   qualification. Use **window-x11/** and **window-wayland/**.

Final visual GUI matrix passed on both backends: 1200×800, 1000×700, 900×600,
760×560; Tracks, Albums, Artists, search, album detail, artist detail, Actions,
queue, density, playing/paused/stopped, hide/show and release/recreate. Tests
combine actual mouse/keyboard input with diagnostic commands and identity/state
assertions; this is not exhaustive keyboard or screen-reader qualification.
`tests-window.log`: 31 passed, 1 ignored. Final accessibility-label-only change
was built separately; it changes no geometry or command behavior.

### Visual comparison

Browser references are actual Firefox screenshots of the approved HTML. Only
initial page and playback selection were set in a temporary copy; CSS, renderers
and demo music were unchanged. No HTML runs inside LitePlayer. Demo artwork is
not expected to match native placeholders. Reference files and native files are
under `tests/qualification/ui1b2-final/`.

| Element | Reference | Native | Severity | Resolution |
|---|---|---|---|---|
| Albums | Four artwork cards wide | Four/two cards with square placeholders | P2 | Structure implemented; artwork deferred by scope |
| Artists | Two columns, circular identity | Two/one columns, small vector identity | P2 | Structure implemented; shape differs |
| Navigation | Flat olive rows | Shared olive controls with SVG and focus | P2 | Native proportions and accessible names preserved |
| Tracks | Serif titles, metadata, row status | Serif titles, metadata, number/current marker, two densities | P2 | Year/format omitted because projection lacks them |
| Detail | Separate identity/metadata hero | Combined existing heading with track/group commands | P1 | Incomplete visual hierarchy; compact heading may elide metadata |
| Mini-player | Artwork, central transport, status | Placeholder, real central transport, status | P2 | Real commands and states captured; slider uses platform appearance |
| Empty/error | Editorial message surfaces | Existing header/source status and retry | P1 | Full state styling and user-language cleanup remain open |
| Context actions | Compact contextual controls | Focusable Actions disclosure, Escape closes it | P2 | Full tab/focus traversal not exhaustively qualified |

Representative comparison pairs: `reference-albums-1200x800.png` against
`window-x11/sized-albums-1200x800.png`; `reference-artists-1200x800.png` against
`window-x11/sized-artists-1200x800.png`; `reference-tracks-760x560.png` against
`window-x11/dense-760x560.png` (reference comfortable vs native compact is a
mode-density comparison, not an identical-state fidelity claim). Playing,
paused, stopped and compact detail captures are also in each native directory.

### X11 investigation and remaining gates

Bridge/Projection defaults and navigation callbacks were inspected. The new
UI0 trace wrapper logs monotonic start/end timestamps, command, view and query
versions. Xvfb is unavailable, so an independently isolated X11 display was not
available; the shared desktop remains a confounder. A successful rerun cannot
explain the older unexpected Albums transition. Keep **UNRESOLVED** and retain
old failure evidence under ui1b2. No product navigation behavior was changed to
hide the failure. Current UI0 results are recorded in the adjacent raw logs.

Remaining qualification: complete empty/error state coverage and microcopy,
separate detail metadata/hero, long-string fixture coverage, full keyboard tab
matrix, and the isolated X11 diagnosis. Visual fidelity and overall completion
remain PARTIAL because the table still contains P1 items. B3 should wait for
these visual/interaction gates. No performance qualification or future player
screen was started.

Final lifecycle evidence: the first X11 run failed occurrence preservation on
restore (different from the older Tracks → Albums failure). Its initial trace
contained navigation fields only; the repeated run with full snapshots passed.
The failing assertion and the repeat are both retained. No cause is established,
so lifecycle qualification is PARTIAL rather than a clean PASS. Trace files:
`ui0-x11.events.jsonl`, `ui0-x11-repeat.events.jsonl`, and
`ui0-wayland.events.jsonl`. The repeat does not close either unexplained event.

```text
UI1B_FINAL_SIDEBAR: PASS
UI1B_FINAL_VISUAL_SYSTEM: PASS
UI1B_FINAL_TRACKS: PASS
UI1B_FINAL_ALBUMS: PASS
UI1B_FINAL_ARTISTS: PASS
UI1B_FINAL_DETAIL_SCREENS: PARTIAL
UI1B_FINAL_MINI_PLAYER: PASS
UI1B_FINAL_CONTEXT_ACTIONS: PARTIAL
UI1B_FINAL_EMPTY_ERROR_STATES: PARTIAL
UI1B_FINAL_KEYBOARD_MOUSE: PARTIAL
UI1B_FINAL_COMPACT_WINDOW: PASS
UI1B_FINAL_VISUAL_FIDELITY: PARTIAL
UI1B_FINAL_FUNCTIONAL_REGRESSION: PARTIAL
UI1B_FINAL_UI0_LIFECYCLE: PARTIAL
UI1B_FINAL_X11_FLAKE: UNRESOLVED
UI1B_FINAL_X11: PASS
UI1B_FINAL_WAYLAND: PASS
UI1B_FINAL_OVERALL: PARTIAL
```

PASS for a presentation component applies to the implemented bounded fixture
scope. It does not imply comprehensive accessibility, all-state qualification,
release performance or large-corpus testing. The remaining P1 gates above mean
B2 is **not certified complete** and a B3 readiness recommendation is withheld.

Wayland UI0 trace run passed; X11 repeat passed. Real first-run/ready PNGs were
converted losslessly from the captured RGBA files in `ui0-x11-repeat/` and
`ui0-wayland/`. The UI0 gate remains PARTIAL because the initial X11 restore
assertion failed and is unexplained. No historical failure was discarded.

## UI1-B2 Lifecycle Regression Closure

See [the closure report](nui-03-ui1b-lifecycle-regression-closure.md). A real X11
trace reproduces the old occurrence baseline predicate failure (Playing with
cached occurrence=None while authority already has the accepted ID). The harness
now waits for acceptance and compares direct authority. Lifecycle and navigation
regressions pass on both backends. The older unsolicited Tracks → Albums event
remains UNRESOLVED; overall closure is PARTIAL.
