# CORR0 — Missing-title metadata correctness fix

Date: 2026-10-27 (Asia/Almaty).

## Root Cause

The audit was completed before product edits. The production path is:

`LibraryService.rescan()` → `LibraryScanner.scan()` →
`services/library_service.py:read_metadata()` → `mutagen.File(path)` →
raw format-specific `media.tags` → nested `tag()` → normalized metadata dict →
scanner `AVAILABLE`/`ERROR` decision → SQLite `library_tracks` →
`LibraryStore.payload()` → library/search/queue/album/artist UI.

The scanner uses the production reader by default. Previously, a single helper
queried these aliases in order for every tag mapping:

| Field | Previous ordered aliases |
|---|---|
| title | `title`, `TIT2`, `©nam`, `Title` |
| artist | `artist`, `TPE1`, `©ART`, `Author` |
| album | `album`, `TALB`, `©alb`, `WM/AlbumTitle` |
| album_artist | `albumartist`, `album artist`, `TPE2`, `aART`, `WM/AlbumArtist` |
| track_no | `tracknumber`, `TRCK`, `trkn`, `WM/TrackNumber` |
| disc_no | `discnumber`, `TPOS`, `disk`, `WM/PartOfSet` |
| year | `date`, `year`, `TDRC`, `©day`, `WM/Year` |
| genre | `genre`, `TCON`, `©gen`, `WM/Genre` |

The root-cause classification is confirmed: generic fallback mixed tag-family
keys without checking the parsed mapping type. FLAC/Vorbis names are ASCII
comment keys; ID3 uses frame identifiers, MP4 uses atoms including non-ASCII
copyright atoms, and ASF uses attribute names. An absent tag is not necessarily
a safe lookup for a key from another family.

## Why valid FLAC failed

Retained input: `perf/results/audit/fixtures/missing-tags.flac`.
SHA-256: `988229e4ce32dbf20289fbbecee9f46621d34df3d63834b06598231aa6a822c5`.
Mutagen identifies `FLAC` / `VCFLACDict`, 8,000 Hz, mono, 0.025 seconds.
It has album artist, track/disc, date and genre, but no title/artist/album.

Before: `tag('title', 'TIT2', '©nam', 'Title')` checks `title` and `TIT2`,
then `tags.get('©nam')`. `VCommentDict.__getitem__()` rejects the non-ASCII
key and raises `ValueError`. The reader never reaches the filename fallback.
The scanner's existing per-file exception boundary persists an `ERROR` row.
The exact reproduced traceback is in `perf/results/corr0-missing-title/before.json`;
the original PERF0 traceback remains in the audit directory.

## Fix

The reader selects an explicit alias map using the actual Mutagen tag type:
`VCommentDict`, `ID3`, `MP4Tags`, or `ASFTags`. It queries only that family's
keys. Selection uses parsed metadata rather than the extension, so WAV/ID3 and
Ogg/Vorbis or Ogg/Opus share the correct handling. Recognized raw AAC with no
tags uses the existing missing-field defaults. No filename-specific branch,
new exception catch, schema change, provider change or performance change was
introduced. Existing artwork handling is retained.

The scanner's existing generic per-file isolation still creates `ERROR` rows
for genuine parser failures. The reader propagates I/O, container/parser and
malformed-tag exceptions. The project does not expose separate persistent error
codes for these classes; CORR0 adds no taxonomy framework. Missing fields now
follow normal normalization instead of entering the fatal-error path.

## Missing-title semantics

Existing behavior is preserved: a missing or blank title becomes `Path(path).stem`.
A missing or blank artist becomes `Unknown Artist`; album becomes `Unknown Album`.
Album artist, year and genre default to empty strings; track/disc numbers to zero.
Values are stripped, and the first value is selected from a multi-value tag,
including the existing rule that an empty first value does not select a later one.

The title remains non-null and nonempty for normal supported filenames. No UI
policy changed. SQLite identity and conflict handling use the normalized path,
not the title: equal filename stems in two directories remain two tracks.
No uniqueness index, canonical association or migration changed.

## Format matrix

The supported extension set is `.mp3`, `.flac`, `.m4a`, `.aac`, `.ogg`, `.opus`,
`.wav`, `.wma` (further gated by playback backend capabilities).

| Containers | Parsed tag family | title / artist / album | album artist | track / disc |
|---|---|---|---|---|
| FLAC, Ogg Vorbis, Opus | Vorbis comments | `title` / `artist` / `album` | `albumartist`, `album artist` | `tracknumber` / `discnumber` |
| MP3, WAV | ID3 | `TIT2` / `TPE1` / `TALB` | `TPE2` | `TRCK` / `TPOS` |
| M4A (MP4) | MP4 atoms | `©nam` / `©ART` / `©alb` | `aART` | `trkn` / `disk` |
| WMA (ASF) | ASF attributes | `Title` / `Author` / `WM/AlbumTitle` | `WM/AlbumArtist` | `WM/TrackNumber` / `WM/PartOfSet` |
| Raw AAC | No tags | Existing filename/unknown defaults | empty | zero / zero |

Year/genre keys are `date` then `year` / `genre` for Vorbis,
`TDRC` / `TCON` for ID3, `©day` / `©gen` for MP4,
and `WM/Year` / `WM/Genre` for ASF.

All seven tagged formats are exercised through real encoded files and the
production reader for title present, title absent, artist absent, album absent,
multiple absent fields, Unicode title, Cyrillic title, empty strings and duplicate
title values. Empty actual tag mapping objects and tagless raw AAC are also tested.
Existing artwork tests now use actual Mutagen mapping types instead of plain dict
stand-ins, ensuring they exercise the same family selection as production.

## Regression Evidence

Evidence directory: `perf/results/corr0-missing-title/`.

- `before.json`: source identity, exact exception/traceback, retained fixture hash,
  corpus origin and manifest hash, original 3-error scanner result, tagged results.
- `library_service.before.snapshot`: reader source retained before the fix.
- `reader.diff`: the complete product patch; edits are limited to `read_metadata()`.
- `after.json`: reader result, persisted fixture row, corpus result, new source
  identity and full normalized before/after comparisons.
- `corpus-worker.json`: independent production PERF0 backend worker, `DONE`,
  120 available, zero errors, empty error list.
- `preservation.json`: successful FFmpeg decode of the exact retained fixture
  and verification that all 15 historical audit artifact hashes are unchanged.
- `corpus/`: byte-for-byte copy of the retained unmodified 120-file corpus,
  including its original manifest and playback inputs. This is not regenerated.

The retained fixture now returns title `missing-tags`, artist `Unknown Artist`,
album `Unknown Album`, album artist `Artist 13`, track 14, disc 2, year 2018,
genre `Rock & O'Brien`, duration 0.025, and an empty cover URL. The scanner records
one `AVAILABLE` row, empty error and zero scan errors. There is no hidden
reader exception; the direct reader test asserts the full returned dict.

Before/after normalized dictionaries are identical on real, fully tagged FLAC,
MP3, M4A, WAV, Ogg, Opus and WMA files, including duration and artwork URL fields.
The retained corpus's representative tagged FLAC/M4A/WAV results are also identical.
Tests verify invalid audio remains `ERROR`, genuine read exceptions propagate,
two equal fallback titles remain separate persisted tracks, unchanged scans skip
re-reading, and library list, queue, search, tooltips and album/artist details
accept the imported missing-title track. UI verification uses isolated offscreen
Qt rendering; it is not a desktop performance or playback measurement.

## Corpus Result

| Result on the same retained 120 library files | Before | After |
|---|---:|---:|
| Processed | 120 | 120 |
| AVAILABLE | 117 | 120 |
| ERROR | 3 | 0 |
| Files lacking title | 10 | 10 |

Previously failed: `track-000013.flac`, `track-000052.flac`,
`track-000091.flac`. No other errors remain in this functional corpus.
Manifest SHA-256: `a451401cc42baad3738d043e0e7634ca6689d00c6668fc8a190255e99c24d5d7`.
Every library/playback file hash matches its original manifest before and after.
The existing tagged control fixture in the PERF0 harness tests was retained;
a separate unmodified-corpus regression now requires `DONE`, 120 available and
zero errors, and verifies unchanged file hashes and missing-title distribution.

## Validation

Relevant run: **643 passed**, 9 pytest warnings, 139.03 seconds. Reader, scanner,
library, normalization, all six PERF0 harness modules, appearance library/search,
appearance queue and queue UX suites passed. The warnings concern existing
`record_property` usage with JUnit xunit2; they are not reader/scanner failures.
Logs: `relevant-pytest.txt` and `relevant-junit.xml` in the evidence directory.
The earlier `targeted-pytest.txt` records one resolved test-fixture issue: a new
0.1-second raw-AAC template was too short for Mutagen sync detection. Only new
unit-test templates were extended to one second; no PERF0 input was changed.

Full run: **9,617 passed, 1 failed**, 14 subtests passed, 17 warnings,
784.34 seconds. No tests were skipped. Logs: `full-pytest.txt` and `full-junit.xml`.
JUnit counts the additional subtests in its aggregate test count.

The sole failure is
`tests/test_appearance_primitives.py::test_installed_wheel_resources_render_outside_checkout`:
its wheel-build step exits with `error: can't find Rust compiler`. It fails before
the installed-resource smoke test or metadata reader runs. A separate isolated
wheel build using the exact pre-CORR0 reader reproduces the same error; see
`before-wheel-build.json` and `before-wheel-build.log`. This is an existing build
environment limitation, not a metadata/scanner/UI/persistence regression. No Rust
toolchain was installed and no unrelated packaging code was changed.

Reproduction commands (from the repository root):

```sh
.venv/bin/python -m pytest tests/test_library_metadata.py tests/test_library_scenarios.py tests/test_metadata_normalization.py tests/test_perf0_*.py tests/test_appearance_library_search.py tests/test_appearance_queue.py tests/test_queue_ux_scenarios.py -q
.venv/bin/python -m pytest -q
```

## PERF0 impact

The missing-title functional blocker is cleared. This is functional correctness
evidence, not a controlled baseline or performance certification. The frozen
PERF0 contract, dataset generator, working datasets and historical INVALID/ERROR
audit evidence are unchanged. No PERF1 optimization or competitor work was started.

Product/harness HEAD remains `ef51859b9ea89ee9b640cab4ce2a7d775da57f73`;
the working tree already contained extensive uncommitted work. New source identity
is recorded by `perf.evidence.provenance()` in `after.json`:
`d3e71e9e2cba65f23831af8a3108fb838c915e0de446105e4de15cfd822cb7fe`.
Frozen contract SHA-256 remains
`014c28713f17e7a8d08cfe122d16ec0379263a546705cdee0bb400f707fda9b9`.
No commit was created from the unrelated working-tree changes.

Next stage: **PERF0.3-R1 — Controlled LitePlayer Baseline**, using this new source
identity and a new result directory: isolated host preflight (<5% machine CPU),
LitePlayer baseline, Gate B, then competitor preparation. That controlled run
must satisfy its independent environment and measurement gates; CORR0 does not
certify them.

## Final verdict

**A — CORR0 COMPLETE.** Missing-title metadata correctness restored;
the PERF0 missing-title functional blocker is cleared. All CORR0-specific and
related regressions pass. The independent full-suite wheel-build failure due to
the absent Rust compiler is retained and classified above; the full suite is
not claimed to be entirely green.

- [x] Exact retained FLAC reads without exception and decodes successfully.
- [x] Production scanner persists it as AVAILABLE, without an error.
- [x] No broad exception swallowing added; real failures remain failures.
- [x] Fully tagged normalized metadata matches the previous reader.
- [x] FLAC / MP3 / M4A / WAV and other supported families covered.
- [x] Same 120-file corpus: zero missing-title errors, zero other scan errors.
- [x] Original corpus semantics, file hashes and historical evidence preserved.
- [x] Relevant reader/scanner/library/PERF0/UI tests pass.
