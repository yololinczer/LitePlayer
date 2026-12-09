# LitePlayer — Theme / Pigment / Canvas — Iteration 6

Prototype only: fake music data, no audio/network/production imports or settings.
The normal demo launcher now opens `ThemeWindow`. The Iteration 5 `DemoWindow`
shell and evidence tools remain available for historical regression checks.

```sh
.venv/bin/python -m prototypes.handdrawn.demo
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q prototypes/handdrawn
QT_QPA_PLATFORM=offscreen .venv/bin/python -m prototypes.handdrawn.theme_verify --output prototypes/handdrawn/screenshots/theme
QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 .venv/bin/python -m prototypes.handdrawn.theme_verify --quick --output /tmp/lp-theme-scale-200
```

## Compositional architecture

`ThemeMode` is Dark/Light, independent of the five `PIGMENTS` (Neutral, Moss,
Terracotta, Dusty Blue, Ochre). `BackgroundMode` is Default/Imported/Custom.
`ThemeManager` owns those choices, intensity, scale, protection, animations, and
at most one source image per Imported/Custom slot. `resolve_theme` derives semantic
tokens from two neutral base sets and the selected pigment; it does not store ten
combined theme presets. Only accent tokens adapt pigment luminance. Components
use the existing semantic COLORS mapping as the single-window presentation adapter.

`ThemeWindow` reuses the stable model/delegate/layout of `DemoWindow`. Refresh does
not repolish the virtual list or reset its model. Source artwork remains warm neutral,
independent of pigment or mode. Header underline, sidebar/current markers, selected
edge, progress, active favorite/queue and tiny album corner receive pigment.
Text, PlayerBar, drawer, selection fill and focus remain neutral. Theme toggle is a
compact sun/moon control in Sidebar; pigment swatches are keyboard-accessible.
The Canvas button opens the separate appearance control panel.

## Background compositing and limits

`BackgroundRenderer` prepares the image, theme-aware mandatory veil, material pass
and caches the opaque result before painting. Fill and Fit are supported. Default
uses existing DPR-aware deterministic texture. Custom sources survive mode/pigment
changes; Imported and Custom retain separate images. Import accepts PNG/JPEG and
WebP when Qt supports it: <=25 MiB encoded, <=16 million declared pixels, decoded
source scaled to <=1920x1080. Errors leave the current background unchanged.
No blur, external URL fetching or production persistence.

Intensity is 0..100 in the UI. Effective source opacity is capped at 4.5% Dark /
6% Light with protection ON, 10% / 12% OFF, before the final material pass. Even OFF
retains a basic veil: arbitrary bright/dark images must not overwhelm small text.
This is deliberately conservative and should be visually reviewed.
Background rasters cap at 2 million physical pixels per entry and 8 entries / 32 MiB
total; large backgrounds are downsampled, UI glyphs and SVG controls are not.
Two active widget references and source images are additionally bounded.

## Canvas painter

`CanvasEditor` owns a transparent 960x540 QImage, painted via native QPainter.
Fixed logical resolution allows resize/HiDPI display without changing the drawing
and keeps multiple undo states practical. Ink uses rounded, subtly irregular
segments; Chalk/Dry Brush use fixed hashed grain and radial coverage masks, cached
at <=32 entries. Eraser uses DestinationOut with size/opacity. Six color swatches,
size/opacity sliders, Ctrl+Z/Redo, Undo/Redo buttons, Clear, Save, Apply and Cancel.
No full-image snapshot per mouseMove; snapshots happen on stroke completion.
History and redo together cap at 30 states / 32 MiB (about 16 states at this size).
Save writes PNG atomically via QSaveFile to a dedicated temporary prototype folder.
Apply publishes an image copy; Cancel leaves appearance state untouched.

## Animation architecture decision

A: QVariantAnimation interpolating every semantic token would reprepare tinted
resources and native styles on each frame. It can churn caches and repaint delegates.
B: snapshot composition resolves the theme once and animates one reusable overlay.
We chose B with a single QVariantAnimation progress: 220ms mode / 160ms pigment.

A uniform Dark/Light crossfade was visually tested and rejected: opposite ink and
paper colors blend toward the same mid-gray, causing text to disappear briefly.
Mode changes therefore use a feathered snapshot reveal (roughly 36 logical pixels
of mixed edge). Most pixels show a fully readable old or new theme. No layout,
row, artwork or scroll geometry moves. Pigment changes use the normal crossfade.
Each snapshot/frame buffer caps at 2048x1536; the opaque overlay paints only
cached old/new images; sibling subtree updates are suspended only while these
snapshots are displayed, avoiding delegate redraw on animation ticks. Input on
other controls cancels the overlay so changed state is immediately visible; resizing cancels the transition safely.
Rapid changes reuse the same object, capturing the current composite. No per-row
animations. Reduce motion stops the timer, clears snapshots and applies immediately.
This edge treatment and native animation smoothness still require human review.

## Evidence and boundaries

`theme_verify` generates ten Dark/Light pigment combinations, custom canvas in both
modes, editor, control panel, transition midpoint and comparison sheets. Run fresh
Qt processes at 100/125/150/200%. It checks responsive overlay/column geometry,
100 identical Play/canvas/list repaints per combination, static performance at
50/1000/50000 rows, theme/pigment switching, custom ON/OFF, animation frames and
editor drawing latency. Stress: 300 mode switches, 501 pigments, 300 queue cycles,
501 intensity changes, 102 resizes, 300 interrupted animations, 500 editor strokes,
undo/redo/clear/save/apply. QObject/cache counts are recorded in three passes.
Measurements are offscreen, not native FPS or a Qt native heap/RSS leak guarantee.

Production backend/UI/packaging unchanged. No automatic migration. Real monitor
DPR changes, native file dialogs, live drawing feel and animation preference need
manual review before Phase 11B planning.

---

## Historical Iteration 5 documentation

# LitePlayer — Painted Canvas / Palette System — Iteration 5

**Fake data only.** This directory imports PyQt6 and the Python standard library,
never the production player. No network, credentials, persistent settings or audio.

From the repository root:

```sh
.venv/bin/python prototypes/handdrawn_ui_demo.py
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q prototypes/handdrawn
QT_QPA_PLATFORM=offscreen .venv/bin/python -m prototypes.handdrawn.painted_verify --output prototypes/handdrawn/screenshots/painted
QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 .venv/bin/python -m prototypes.handdrawn.painted_verify --quick --output /tmp/liteplayer-scale-200
```

The launcher also works from another working directory when given its absolute
path. DPI must be set before starting Qt; the demo does not pretend to change it
at runtime. Use `1`, `1.25`, `1.5`, `2`. The historical `verify` module additionally supports `--benchmark-only` and
`--memory-only`. Iteration 5 uses `painted_verify` and `painted_experiments`.

## Interactions

- The palette dropdown switches Charcoal Ivory, Sepia, Moss, Dusty Blue and
  Terracotta. State is process-local; no saved settings or animation.
- Sidebar changes the heading/active marker, not actual application pages.
- The state selector demonstrates selected, current, loading and unavailable rows.
- Double click / Enter, previous and next change fake current-track metadata.
- Play, favorite, shuffle, repeat, lyrics and mute toggle local visual states only.
- Progress/volume are real QSliders; time follows the progress value. There is no
  playback clock. Arrow keys, Home/End and dragging retain Qt semantics.
- Queue opens a 320px column at widths >=1400, an overlay below that threshold.
  Its close button restores focus to the queue toggle. No animation is used.
- Empty/error panels are component samples, not the state of the populated list.
  Retry changes only the sample caption. “More” buttons are visual placeholders.

## Organization

`tokens.py` / `theme.qss`: five immutable semantic token sets, a GUI-thread active
map, fixed structural QSS and local color QSS for native controls. Theme changes
do not repolish QListView or reset the model. Single-window demo scope.
`texture.py`: cached 64px tiles, deterministic channel variation of ±2 for painted-paper surfaces, LRU
<=32 entries keyed by surface color and DPR. Prepared on show/DPR change, never
generated during paint. Grain paints backgrounds before text/icons. Sketch OFF
disables both textured surfaces and the sketch accents for comparison.
`sketch.py`: copied deterministic QPainterPaths, dimensions rounded to 2 logical
pixels, LRU <=256 entries. No repaint randomness.
`icons.py` / `assets/`: 18 trusted monochrome SVG controls + empty illustration;
LRU <=128 rasters keyed by name, size, DPR, tint and state.
`delegates.py`: virtual generated rows and one delegate, no row widgets; artwork
uses a separate <=128-entry raster cache. Only visible rows paint. QListView still
performs an initial layout proportional to row count — model/view is not a claim
that attach/reset is constant time.
`widgets.py` / `demo.py`: fake controls and responsive layout.
`test_demo.py` / `verify.py`: explicit prototype checks and evidence generator.

## Evidence and limits

`screenshots/painted/evidence.json` contains medians/p95 in milliseconds for attach,
resize, viewport repaint and scroll, sketch off/on at 50/1000/50000 rows.
Measurements include processing pending Qt events, are performed offscreen,
without vsync, after raster/path warmup, and do not predict native compositor FPS.
Attach uses ten model resets; resize alternates 1280×720 and 1440×900 twenty times;
repaint/scroll use forty samples. Scroll advances in 58px row steps.

Memory stress uses 50-row interaction samples (100 resizes and drawer open/close,
500 state changes), then nine resets across 50/1000/50000 rows per pass. One warmup
pass precedes three measured passes. QObject descendants, bounded caches and
tracemalloc retained/peak allocations are recorded. Python allocations exclude
Qt native heap; this is not a process-RSS or long-duration leak guarantee.

100 identical Play-button repaints are compared in memory and hashed at each
scale. This is a local determinism check, not a production screenshot baseline.
All required window sizes are also exercised for drawer geometry.

Iteration 1 purple screenshots/evidence remain in `screenshots/` for comparison.
Current output is in `screenshots/painted/<palette>/` with `painted-*.png` names.
The mono/contrast/warm directories retain earlier iterations.

Monochrome screenshots were inspected at 100%, 125%, 150% and 200%; human visual review is still required
for palette, sketch intensity, premium/adult feel, typography and icon character.
Native Windows/Linux compositor, real monitors and screen readers require manual
review. At minimum height album + sample panels deliberately leave less track-list
space; judge that density in the interactive demo.

Production package lists are explicit and exclude this directory. A fresh wheel
and sdist were checked; production files/test expectations were not modified.
No visual migration should begin before human approval (Phase 11B).

## Historical Iteration 2 visual decisions (superseded below)

Grayscale artwork (variant A), equal treatment of current and upcoming covers.
Selected rows use graphite fill; current rows a white waveform; keyboard focus
uses warm-white brackets. Headers use a slightly more irregular ink underline.
Play has a rough off-white circle; all control icons share warm ink. The original
layout, hitboxes and QSlider behavior are preserved. The system bold wordmark
remains legible. Muted text is brighter than the proposed initial token to keep
small labels at >=4.5:1 against selected fill; this is measured in a local test.

Canvas/premium mood is subjective: HUMAN VISUAL REVIEW REQUIRED. Native
compositors, screen readers and real-monitor multi-DPR movement need manual review.

Checked icon buttons receive a calm graphite fill, preserving their on/off
distinction without color. The central Play control keeps its circular treatment.


## Historical Iteration 3 — depth and contrast

Four backgrounds: base #0A0A0A, canvas #111111, surface #181818, elevated #242424.
Sidebar uses base, content/list canvas, PlayerBar surface, QueueDrawer elevated.
Geometry, navigation and the fake model are unchanged. SVG strokes are 2.2 logical
units in a 24×24 viewBox. Header underline is 2.8px; focus brackets 2.4px. Current
tracks have a white marker and stronger title weight. Selected fill is #3A3A3A;
small muted text is #ABA79F to keep >=4.5:1 on all three tested backgrounds.

Artwork contrast uses a 1.2 factor around level 128, with a protected black point
of 8 and ceiling 242, keeping continuous tonal detail. Optional current mode uses
1.28/248. Cache <=32 keys include fake source variant, size, DPR, mode. Normal
40/52/120px renders and current 40/52px renders are warmed before initial paint
and on DPR changes. A test verifies repaint causes no artwork cache misses.

The isolated experiment sheet compares texture 0/subtle/medium, dark/light
PlayerBar, outline/inverted Play, and uniform/current-enhanced artwork. Chosen:
subtle (+/-1), PlayerBar surface, inverted Play, uniform +20% artwork. No double
ink stroke: heavier single strokes provide emphasis without extra decoration.
Run the experiment without touching the normal demo state:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m prototypes.handdrawn.experiments --output prototypes/handdrawn/screenshots/warm
```

Iteration 2 evidence remains under screenshots/mono. Iteration 3 evidence is
under screenshots/contrast. The comparison harness measures drawer toggle as
well as repaint, resize and scroll; no animations are used. Texture tiles reuse
one opaque blit instead of filling then blitting the same background twice.

Experiments and screenshot comparisons are presentation-only. Human visual
review is required before any separate Phase 11B production migration plan.


## Iteration 4 — temperature and material

Warm near-monochrome: deep #0D0C0B, base #12110F, canvas #181614,
surface #211F1C, elevated #2A2723, selected #393530. Text #F4EFE5,
ink/playing #FFF8EA; muted #ADA397 preserves small-label contrast on selected.
The sidebar uses deep, content canvas, PlayerBar surface, drawer elevated.
No geometry, navigation, demo data or production code changes.

Artwork retains 20% contrast around 128, protected tonal range and midtones.
A tiny RGB mapping warms shadows and highlights; channel spread stays <=9 levels.
The default 'contrast' mode is warm print, 'neutral' reproduces Iteration 3,
'current' offers optional 26% contrast. Normal/current assets are primed before
paint, keyed by source variant, size, DPR, mode, in a <=32 cache. Uniform warm
print was chosen over current-only emphasis.

Texture experiments compare neutral grain, warm paper grain, sparse directional
fibers. Chosen: soft fiber, intensity 1, at most +/-1 per channel on selected
material. It is a prepared 64 logical-pixel tile, LRU <=16, keyed by color, DPR,
intensity and material. No stains, animation or paint-time pixel processing.
Header has a delicate second pass; focus joins are gently rounded. Filled Play
uses a cached imperfect path rather than a perfect ellipse, ivory fill and dark
triangle. The alternative outline has a faint second pass. Hitboxes stay native.

Evidence: screenshots/warm, warm-experiments.png, warm-comparison.png,
evidence.json and comparison.json. Iteration 3 snapshots remain in screenshots/contrast.
Screenshots and contrast ratios do not prove premium mood or native-compositor
quality. Human review is required for warmth versus beige, material intensity,
artwork print quality, Play, focus and queue clarity. No production migration.


## Iteration 5 visual decisions

Five matte pigment palettes, no glass/blur/glow. Default remains Charcoal Ivory.
Neutral grain, canvas fiber and directional painted paper were compared; the last
is chosen at intensity 2. Opaque selected wash uses a fixed uneven path, textured
fill and pigment edge, independent from bright focus brackets and the waveform.
Header, sidebar marker and active slider line use muted pigment tokens. Play uses
a paper disk and dark triangle; pigment disk and outlined-center alternatives
remain in the experiment sheet. Artwork uses +20% contrast with palette-specific
paper highlights; stronger pigment toning was compared but is not the default.
Tone mapping uses a 256-entry lookup and padded RGB byte rows, rather than
Python Qt calls per pixel. Logical material texels are expanded to the target DPR
without per-pixel QImage writes. Both retain deterministic pixel values.
Raster keys include source variant, size, DPR, palette and treatment mode. All
normal raster variants are prepared before paint. Palette switching refreshes
PlayerBar/QueueDrawer/empty-state QLabel pixmaps as well as custom paint colors.

`painted_verify` captures wide/queue/states/minimum for every palette and checks
100 deterministic repaints of Play, canvas, artwork and list. Run in fresh Qt
processes with QT_SCALE_FACTOR 1/1.25/1.5/2. It benchmarks repaint, scroll, resize,
drawer, reset/attach and palette switches at 50/1000/50000 rows. Four repeated
passes of 100 palette changes plus queue cycles record bounded caches/QObjects.
Textures cap at 32 tiles, artwork at 128, icons at 128, paths at 256. Native heap
and actual compositor performance still require manual verification.

Full tokens: `screenshots/painted/palette-tokens.json`. Screenshot inventory and
contrast measurements: `screenshots/painted/summary.json`. Human review should
compare canvas intensity, coldness of Dusty Blue, warmth of Sepia/Terracotta,
readability and real album art. Production migration is not authorized by these
measurements; Phase 11B planning follows human approval.
