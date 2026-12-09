# NUI-03-UI1-B — implementation in progress

Baseline HEAD `f7485adf555afee10539ead88284c1425353504c`; the pre-existing
working tree and original UI source are saved in `/tmp/liteplayer-ui1b-baseline`.
No destructive Git commands were used.

The actual attached files are `liteplayer_library_04.html`,
`liteplayer_queue_focus_09.html` and `liteplayer_now_playing_06.html`. Library
0.4 specifies warm paper/surface colors, olive selection and accents, serif
headings, a left sidebar, compact table and responsive transport. Queue and Now
Playing prototypes describe future screens.

The first changes apply warm paper, surface, ink and olive selection colors and
serif headings to the existing Slint UI. Existing callbacks and authoritative
models are unchanged. This is not a completed implementation of Library 0.4:
sidebar, density, responsive window, matching album/artist presentation,
mini-player, visual states, sorting, and artwork placeholders remain outstanding.
Current minimum window height remains 800px. No screenshot comparison or new
resource/scale measurements have been performed. Existing UI1-A2 screenshots
and measurements cannot establish UI1-B readiness.

The app library regression tests passed: 31 passed, 1 ignored (`cargo test --manifest-path native/Cargo.toml -p liteplayer-app --lib --features rcg07-tests`). This does not verify a real GUI render or full product scenarios. Raw work-in-progress evidence: `tests/qualification/ui1b/`.

```text
UI1B_VISUAL_FIDELITY: PARTIAL
UI1B_FUNCTIONAL_CORRECTNESS: NOT_TESTED
UI1B_ACCESSIBILITY_KEYBOARD: NOT_TESTED
UI1B_SCALE: NOT_TESTED
UI1B_RESOURCE_QUALIFICATION: NOT_TESTED
UI1B_X11: NOT_TESTED
UI1B_WAYLAND: NOT_TESTED
UI1B_OVERALL: PARTIAL
```

## UI1-B1 — native layout integration

The preceding section records the earlier work-in-progress state; this section
supersedes its statements about the sidebar, minimum height and GUI testing.
Baseline HEAD remained `f7485adf555afee10539ead88284c1425353504c`; pre-existing
dirty changes were preserved. The B1 baseline snapshot is under
`/tmp/liteplayer-ui1b1-baseline`; protected subsystem diff hashes are recorded in
`tests/qualification/ui1b1/protected-baseline.json`. No destructive Git operation
was used. `git diff --check` passed.

The existing Slint window now has a top identity bar, working library sidebar,
central heading, search and paginated workspace, queue panel, and bottom
transport connected to the existing player. Sidebar collapses at smaller widths;
source management remains available. The preferred size is 1200×800 and minimum
is 760×560. Noto Serif is requested for selected headings, with system fallback.
The adapter, library and queue remain authoritative; no second owner was added.
The diagnostic control gained a resize command and button coordinates for GUI
verification.

### Comparison with Library 0.4

Both captures below are actual 1200×800 outputs; the HTML prototype uses demo
data, while Slint uses an isolated 530-file tagged FLAC fixture. The prototype
image is a reference, not a native screenshot.

- [Prototype 1200×800](../../tests/qualification/ui1b1/prototype-1200x800.png)
- [Native X11 1200×800](../../tests/qualification/ui1b1/x11-proportions/tracks-1200x800.png)
- [Native X11 1000×700](../../tests/qualification/ui1b1/x11-proportions/tracks-1000x700.png)
- [Native X11 900×600](../../tests/qualification/ui1b1/x11-proportions/tracks-900x600.png)
- [Native Wayland 1200×800](../../tests/qualification/ui1b1/wayland-proportions/tracks-1200x800.png), [1000×700](../../tests/qualification/ui1b1/wayland-proportions/tracks-1000x700.png), [900×600](../../tests/qualification/ui1b1/wayland-proportions/tracks-900x600.png)
- [Compact album detail](../../tests/qualification/ui1b1/x11-proportions/album-900x600.png), [artist detail](../../tests/qualification/ui1b1/x11-proportions/artist-900x600.png), [sources](../../tests/qualification/ui1b1/x11-proportions/sources-open-900x600.png)

The structural regions, warm background, olive selection, serif heading and
compact sidebar are present. Fidelity remains incomplete: the persistent Up Next
panel consumes workspace unlike the prototype; native buttons and transport
geometry differ; album and artist screens remain lists instead of prototype
cards; table headers, density and sorting controls, artwork, icons and detailed
spacing differ. No demo artwork or unsupported controls were introduced. The
compact list may show a partially visible last row at the viewport edge; it is
scrollable. This evidence does not establish pixel fidelity or completion of
UI1-B. See the root `design-qa.md` for priority and scope distinctions.

### Verification

The real debug binary was built with `cargo build --manifest-path native/Cargo.toml -p liteplayer-app`;
SHA-256 `c46f38d87f0409c54ec170ffb1d48d0871989d742bb11c36a6c85216fa241315`.
`cargo test --manifest-path native/Cargo.toml -p liteplayer-app --lib --features rcg07-tests`
passed 31 tests, with one ignored. GUI runners on X11 and Wayland confirmed the
three exact window sizes and exercised sidebar mouse navigation, search and
keyboard playback, track → album → back, artist → album, album queue action,
and hide/show and release/recreate with playback. UI0 lifecycle runner also
passed on both backends. The scenarios combine real GUI input with diagnostic
state assertions; they do not cover every possible mouse/keyboard interaction.
Exact commands and raw traces are in `tests/qualification/ui1b1/commands.txt`,
`x11-proportions/`, `wayland-proportions/`, `ui0-x11-final/` and
`ui0-wayland-final/`. Release-mode resource measurements, large-library
qualification and a comprehensive accessibility audit were not performed in B1.

```text
UI1B1_LAYOUT: PASS
UI1B1_SIDEBAR: PASS
UI1B1_CENTRAL_WORKSPACE: PASS
UI1B1_TRANSPORT: PASS
UI1B1_COMPACT_WINDOW: PASS
UI1B1_VISUAL_COMPARISON: PARTIAL
UI1B1_FUNCTIONAL_REGRESSION: PASS
UI1B1_X11: PASS
UI1B1_WAYLAND: PASS
UI1B1_OVERALL: PARTIAL
```

Visual comparison is PARTIAL because substantial prototype differences remain,
not because a comparison was omitted. Overall remains PARTIAL for the same
reason. UI1-B2, Queue Focus and Now Playing were not started.

## UI1-B2 — presentation work (partial)

The existing dirty tree was retained; B2 baseline is in
`/tmp/liteplayer-ui1b2-baseline`. The queue is now collapsed by default and
opened with the sidebar's Up next button. Its existing drop targets, undo and
remove commands remain available when open. The track list has column headings,
hover treatment and a current-track marker keyed by native item ID. Album and
artist results have bounded placeholder tiles with title and metadata; no
artwork or new cache was introduced. Existing ID-based commands, queue owner and
library projection remain in use. The existing drag tests explicitly open the
queue before exercising the same operations.

### Evidence and limitations

Debug build and `cargo test --manifest-path native/Cargo.toml -p liteplayer-app
--lib --features rcg07-tests`: 31 passed, one ignored. No binding-loop warnings
in the final build. Native GUI runner passed on X11 and Wayland with actual
1200×800, 1000×700, 900×600 and 760×560 windows and captured Tracks, Albums,
Artists, Search and Album detail. It exercised search/play, Track → Album →
Back, Artist → Album, Add Album, hide/show, release/recreate and real sidebar
clicks. It mixes physical input with diagnostics and does not establish complete
keyboard/mouse parity. UI0 lifecycle passed on Wayland and on X11 retry. The
first X11 UI0 attempt failed waiting for Tracks after the view unexpectedly
changed to Albums; cause is not established and both logs are retained. Empty
library and scan failure are exercised by UI0; B2 did not separately qualify
long strings, revision changes, or all states and controls at every size.

Browser reference: [760×560](../../tests/qualification/ui1b2/prototype-760x560.png),
[1000×700](../../tests/qualification/ui1b2/prototype-1000x700.png), with prior
[900×600](../../tests/qualification/ui1b1/prototype-900x600.png) and
[1200×800](../../tests/qualification/ui1b1/prototype-1200x800.png). The HTML
uses demonstration data; native captures use isolated real tagged FLAC data.
Native samples: [Tracks 760×560](../../tests/qualification/ui1b2/x11-verified/tracks-760x560.png),
[Albums 1200×800](../../tests/qualification/ui1b2/x11-verified/sized-albums-1200x800.png),
[Artists 760×560](../../tests/qualification/ui1b2/x11-verified/sized-artists-760x560.png),
[Album 760×560](../../tests/qualification/ui1b2/x11-verified/album-760x560.png),
[Queue open](../../tests/qualification/ui1b2/x11-verified/queue-open.png).
Wayland captures and traces are in `tests/qualification/ui1b2/wayland-verified/`.

Remaining deviations, ordered by priority:

- P1: Albums and Artists are vertically arranged tiles, not the prototype's
  card grid; entity and detail hierarchy remain incomplete.
- P1: transport, navigation and action controls still use standard button
  geometry; compact album screenshot does not establish legibility of every
  action. Full responsive and interaction acceptance is therefore incomplete.
- P1: track table lacks the requested density switch and full visual treatment;
  no interactive unsupported sorting control was added.
- P2: artwork, typography, icons, row density, spacing and some states differ;
  full reference comparisons for every non-track state are outstanding.
- P2: resource and large-library performance were not requalified in B2.

Exact commands and raw logs are under `tests/qualification/ui1b2/`. Final debug
binary SHA-256: `019b55ef1124e3183853d4a7bbddbcb40cd9f3b71de2ac4252af8eb056d60d61`.

```text
UI1B2_LIBRARY_LAYOUT: PARTIAL
UI1B2_TRACK_TABLE: PARTIAL
UI1B2_ALBUM_CARDS: PARTIAL
UI1B2_ARTIST_PRESENTATION: PARTIAL
UI1B2_DETAIL_SCREENS: PARTIAL
UI1B2_MINI_PLAYER: PARTIAL
UI1B2_VISUAL_STATES: PARTIAL
UI1B2_COMPACT_760X560: PARTIAL
UI1B2_KEYBOARD_MOUSE: PARTIAL
UI1B2_VISUAL_COMPARISON: PARTIAL
UI1B2_FUNCTIONAL_REGRESSION: PARTIAL
UI1B2_X11: PASS
UI1B2_WAYLAND: PASS
UI1B2_OVERALL: PARTIAL
```

## UI1-B2.1 — Density & Interaction Correction

Baseline: current dirty diff and ui.rs saved under
`/tmp/liteplayer-ui1b21-baseline`. No destructive Git operation was performed.
Changes remain in the existing Slint window and its existing callbacks.

Geometry audit from actual B2 screenshots: at 760×560 the library began at
x124/y180 and exposed three complete 56px rows; the 96–110px transport and two
permanent 32px action rows consumed vertical space. The HTML reference has a
narrow 65px sidebar, shorter transport and approximately five complete rows.
B2.1 narrows compact navigation to 64px, moves track actions behind Actions,
and shortens transport to 72–80px. Actual B2.1 760×560 screenshots show four
complete Comfortable rows and six Compact rows. These counts describe fixture
screenshots, not a universal density target. Header remains larger than the
prototype; no pixel-perfect or full fidelity claim is made.

The same bounded ListView supports 56px/40px density. Selection movement uses
the current row height; switching density changes no model or native command.
The GUI test asserts unchanged track IDs and selected index. Icon navigation
retains accessible names; tooltip support remains outstanding. Album group
actions remain exposed on detail. Track actions can be revealed by the ordinary
focusable Actions button. Previous/Next retain accessible labels, seek and
playback state remain bound to the same owner. Stop is no longer displayed.

Evidence: `tests/qualification/ui1b21/`. Build and app tests passed (31 passed,
1 ignored). X11 and Wayland native scenarios captured four actual window sizes
and navigated Tracks/Albums/Artists, Search/Play, Album/Back, queue addition and
release/restore. Wayland additionally captured density and Actions interaction.
References remain the real browser screenshots in ui1b1/ui1b2; they were not
regenerated because the HTML is unchanged. Key native captures:

- [Comfortable minimum](../../tests/qualification/ui1b21/x11/tracks-760x560.png)
- [Compact minimum](../../tests/qualification/ui1b21/wayland/dense-760x560.png)
- [Actions minimum](../../tests/qualification/ui1b21/wayland/actions-760x560.png)
- [Desktop](../../tests/qualification/ui1b21/x11/tracks-1200x800.png)

X11 intermittent failure investigation: initial Projection and Bridge default
to Tracks; only explicit browse/open commands request entity views. No cause
for the prior unexpected Albums transition was established. The new X11 UI0
run passed, but this does not close the issue: UNRESOLVED. The older failing
trace remains under ui1b2; no product behavior was changed to conceal it.

Outstanding: responsive album grid, prototype artist presentation, tooltips,
full contextual-toolbar styling, long-title and all-state screenshot coverage,
full matching reference/native comparisons, and repeated flake diagnosis.
Consequently overall acceptance remains PARTIAL. No B3 or future player screen
was started.

```text
UI1B21_SIDEBAR: PARTIAL
UI1B21_WORKSPACE_DENSITY: PASS
UI1B21_CONTEXT_ACTIONS: PARTIAL
UI1B21_TRACK_TABLE: PARTIAL
UI1B21_DENSITY_MODES: PASS
UI1B21_ALBUM_GRID: NOT_TESTED
UI1B21_ARTIST_PRESENTATION: PARTIAL
UI1B21_DETAIL_LAYOUT: PARTIAL
UI1B21_MINI_PLAYER: PARTIAL
UI1B21_COMPACT_760X560: PARTIAL
UI1B21_KEYBOARD_MOUSE: PARTIAL
UI1B21_VISUAL_COMPARISON: PARTIAL
UI1B21_X11_FLAKE: UNRESOLVED
UI1B21_UI0_REGRESSION: PARTIAL
UI1B21_UI1_REGRESSION: PASS
UI1B21_X11: PASS
UI1B21_WAYLAND: PASS
UI1B21_OVERALL: PARTIAL
```

The subsequent UI1-B2 Final report, final statuses and remaining gates are in
[nui-03-ui1-library-navigation.md](nui-03-ui1-library-navigation.md), section
“UI1-B2 Final — Visual System & UX Completion”. Evidence lives under
`tests/qualification/ui1b2-final/`. Older B2/B2.1 entries remain historical.
