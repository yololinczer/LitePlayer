# LitePlayer — NUI-02D2.1: Prepared Playback Compatibility & PCM Closure

Isolated native research. Date: 2026-11-06 (Asia/Almaty).

Evidence: [`reports/rust_core/nui02d21/`](../../reports/rust_core/nui02d21/).

## 1. Executive Summary

**D21_OVERALL=PARTIAL; NUI_02D3_READINESS=NOT_READY. Production migration remains NOT_AUTHORIZED.** The existing native engine correctly performs authorized AAC/MOV preparation and survives actual Slint window destruction/recreation at the tested handoff boundaries. No second engine, order owner or source fallback was introduced.

FLAC/MP3 targets still reject with `PreparedLayoutUnsupported`. The first cause and the separate model/certificate/time-lead obligations are established. No safe format-specific hard bound/profile was established; a parser-only extension would mislabel another codec with an AAC resource certificate, so that branch is explicitly `FORMAT_DESIGN_DECISION_REQUIRED`. There is no claim that the native Grant protocol fundamentally prohibits these codecs.

AAC seek is classified as an existing **contract limitation**, not fixed and not an erroneous sequential oracle. The 2,044-frame discrepancy is reproduced and localized to history-dependent local AAC decoding. All six declared post-seek current tails are byte-identical between original warm, D2 warm, cold and cold+prepared. Fresh decoder + replay from the source origin is bit exact; bounded local seek does not currently promise that history policy.

New evidence includes the full 8-row compatibility matrix, 24 owner seek controls, 24 decoder history controls, independent normalized CLI controls, actual Slint scenarios A–D on a real X11/winit event loop, a 16-window no-audio FD control, late MP3 races and cancellation during a real 64MiB full SHA. All requested original regression suites pass. No old oracle, root hardening, reducer, cap or Warm Undo behavior changed.

## 2. Actual Dirty Baseline

Actual HEAD `f7485adf555afee10539ead88284c1425353504c`, branch `fix/eof-auto-01`. The starting tree contains **974 tracked/untracked nonignored files**, including the completed D2 report and drivers; the historical 950-file count was not substituted. HEAD/branch/index/status/staged/unstaged binary diffs, SHA-256 manifest and a baseline archive were captured before D2.1 drivers were created.

The production working source still has the original dirty implementation; D2 leases/prepared integration exist only in `reports/rust_core/nui02d2/isolated/` and its scoped patch. A new `reports/rust_core/nui02d21/isolated/` was created from the actual current snapshot, then the verified D2 patch applied. No existing evidence was overwritten, staged or committed.

## 3. D2 Evidence Verification

Verified all 330 isolated native source hashes, all 24 D2 driver/report hashes, the baseline archive, patch reproduction and **12,708 original regular evidence hashes**. The new candidate reproduced D2 source bytes exactly before observation-only D2.1 additions. `baseline-verification.json`, `d2-raw-evidence-verification.json` and copied `d2-*.json` retain the checks.

Graphify returned `no_workspace` and an empty workspace list. No graph coverage was invented; the audit follows actual current source/callers with line references in `call-path.json`. Ponytail was limited to post-functionality local simplification by the user; no implementation simplification was applied and no size/performance gain is claimed.

## 4. Exact CRE Prepared Format Blockers

The detailed deliverable is [`prepared-format-blocker-analysis.md`](../../reports/rust_core/nui02d21/prepared-format-blocker-analysis.md). The true first refusal is the MOV atom reader (`cre/inspector.rs:197,220–240`): native FLAC's `fLaC` marker or MP3's ID3/MPEG header is interpreted as an invalid MOV atom extent; the closed grammar also requires initial `ftyp` and AAC `mp4a` configuration.

That is not the only condition. The private certificate currently carries a validated MOV layout; `cre/model.rs:57` estimates reviewed MOV/AAC allocations; metadata replay freezes allocation-driving bytes; `EncodedLeadModel` is specific to the reviewed AAC packet model. Reusing the existing numeric allowance or changing an allowlist would not establish another codec's memory/lead guarantees. Ordinary decoder capability is present and tested. No fundamental Grant/Commit constraint was demonstrated.

## 5. FLAC Layout Analysis

The actual native streams have STREAMINFO maximum blocks of 4,608 samples. The 48kHz stereo/16-bit fixture has 17,280 source samples and a maximum encoded frame of 11,247 bytes; the 44.1kHz mono/24-bit fixture has 15,876 samples and maximum frame 12,137 bytes. Blocks, metadata extents, FFprobe packet/stream facts and source hashes are saved under `layout-audit/`.

Native FLAC, Ogg FLAC and FLAC inside MOV are separate layouts. STREAMINFO alone does not certify frame boundaries or byte/time lead. The existing FFmpeg decoder initializes from STREAMINFO and ordinary native playback converts bounded frame views; no new decoder is needed. A prepared extension still needs a bounded grammar/replay, checked metadata/frame limits and codec-specific allocation/lifetime certification. Oversized metadata is rejected. Container variants and new prepared seek behavior remain unqualified.

## 6. MP3 Layout & Gapless Metadata Analysis

The CBR 48kHz target has 16 audio packets, leading skip 1,105 and terminal discard 47 samples. The VBR 44.1kHz target has 15 packets, leading skip 1,105 and discard 299. These are measured packet side data, not guessed silence trimming. The no-Xing control has no skip/discard evidence and retains unknown encoder trim. Exact packet timestamps and raw probes are retained.

The saved FFmpeg 8.1.3 demuxer source distinguishes Xing/Info and VBRI; recognized encoder metadata combines delay with the decoder's 529 samples and derives discard endpoints from frame count/padding. Bit reservoir/priming remain the decoder's responsibility. CBR byte rate, VBR metadata and untagged MPEG cannot share an assumed sample-count certificate. Ordinary MP3 PCM passes; no new MP3 prepared handoff is claimed. See the blocker analysis for primary-source links and the required bounded ID3/frame/trim/replay/resource model.

## 7. Minimal Implementation Patch

`d21-only.patch` is the D2.1 delta; `isolated-research.patch` is the complete candidate relative to the actual dirty snapshot; `d2-base.patch` retains the verified D2 starting candidate. The D2.1 delta adds diagnostic examples/tests, existing Slint-source inclusion, a cfg(test,diagnostics) host observation tap and a test dependency. **It adds no new format-admission or playback algorithm.**

The parser-only/allowlist-only candidate was rejected because it would bypass resource/certificate meaning. No fabricated generic hard estimate, whole-source cache, pathname reopen or fixture-specific production codec grant was substituted. This is an explicit technical boundary under the supplied G2 stop/acceptance rules; a reviewed format-specific model extension within the same engine remains necessary.

## 8. BoundLocal Authority Preservation

The path remains ColdSource → real LibraryReader/full SHA/opened-root verification → original candidate equality → PinnedLocalFile → duplicated authorized descriptor → retained CRE replay → existing owner-private Grant/Ready/arm/commit/revoke/adoption. Namespace, cancellation, queue revision, accepted identity, native generation/media epoch and exact successor are independently checked.

The right production authority boundary is **ApplicationOwner's private validated path**. A public PinnedLocal Prepare command is not required: the raw public preflight still refuses it with `PreparedMetadataIdentityUnavailable` before enqueue. A valid pin alone does not authorize arbitrary queue identity. The new negative test rejects a forged canonical candidate, rejects a wrong owner revision without mutation and refuses public PinnedLocal preparation. It preserves IdentityReuse: correcting a rejected forged occurrence requires a fresh occurrence ID.

A future production owner can use the existing private protocol only after the separately reviewed runtime/resource capability is issued. `cre/profile.rs:48–57,80` currently finds a `liteplayer_native*.so` mapping, not the standalone Slint executable; its fail-closed check was preserved. A reviewed standalone build/library/platform identity and profile issuance path is still required. Therefore D21_PREPARED_AUTHORITY is PARTIAL despite passing security negatives, rather than treating a unit-test permit as production qualification. Unit-test fixture permits remain cfg(test,diagnostics), bound to the owned daemon/fixture hashes and incapable of becoming a feature-only production switch. The observer tap is test-only, one-shot and cleared; UI never receives a public grant API.

## 9. Codec Compatibility Matrix

| Current → target | Actual result | Accepted frames / differing | Prepared switches |
| --- | --- | --- | --- |
| aac → aac | PASS in scope | 76800 / 0 | 1 |
| aac → flac | NOT_QUALIFIED: PreparedLayoutUnsupported | target never accepted | 0 |
| aac → mp3 | NOT_QUALIFIED: PreparedLayoutUnsupported | target never accepted | 0 |
| flac → aac | PASS in scope | 36480 / 0 | 1 |
| flac → flac | NOT_QUALIFIED: PreparedLayoutUnsupported | target never accepted | 0 |
| flac → mp3 | NOT_QUALIFIED: PreparedLayoutUnsupported | target never accepted | 0 |
| mp3 → flac | NOT_QUALIFIED: PreparedLayoutUnsupported | target never accepted | 0 |
| mp3 → mp3 | NOT_QUALIFIED: PreparedLayoutUnsupported | target never accepted | 0 |

Every row uses actual Cold BoundLocal authorization and native preparation. Six successful rejection tests are not successful prepared formats and were not replaced with cold continuation. Output is the existing 48kHz stereo interleaved f32 representation; CLI codec references use the unchanged SWR normalization and fixed manifest hashes. No incompatible representations or tolerances were compared.

## 10. Prepared Grant/Ready/Commit/Revoke Results

The two supported matrix rows reach the existing authorized inspection/certificate/admission, Ready, arm, actual native commit, owner adoption and retirement. Accepted PCM spans carry native plan/generation/epoch and boundary prefix/new media; exactly one handoff is asserted. Original D2 preparation/replacement/revoke/Stop/Previous/Undo tests all pass again.

Twelve additional existing protocol cases pass: stale/duplicate, supersede, revoke at inspecting/ready/armed/native-armed, metadata change, budget refusal, private permit/outside/cookie rejection and commit-wins. These qualify shared protocol guards; their legacy AutomaticLocal fixture path does not itself qualify public PinnedLocal. New unsupported formats never obtain a successful target commit.

## 11. Independent PCM Oracle Results

`accepted.f32le`, `reference.f32le`, segment/span records and `pcm-result.json` retain exact comparisons. AAC→AAC accepts 76,800 frames with one switch and zero differences; FLAC→AAC accepts 36,480 frames with one switch and zero differences. Actual Slint A–C cases also accept 76,800 exact frames; replan A→C→B accepts 134,400 exact frames with one prepared switch followed by ordinary continuation.

The existing sequential AAC reference and fixed CLI codec references are unchanged. Full frame counts, declared source endpoints, no accepted silence, exact segment lengths and actual callback handoff are asserted. Hardware/acoustic latency is not measured. A correctly concatenated cold continuation or deliberately late preparation is not called gapless.

## 12. AAC Seek Root-Cause Analysis

**AAC_CONTRACT_LIMITATION / D21_AAC_SEEK=CONTRACT_DECISION_REQUIRED.** No decoder fix or oracle error is declared. Requested nanoseconds use the existing ceil-to-source-sample mapping, 48kHz timebase, 2,048-sample preroll, decoder flush, crop and declared 57,600-sample playable endpoint. First/last positions and the near-packet boundary are tested. Frame counts agree; the mismatch is not an extra/missing-frame or shifted-source finding.

Existing `liteplayer-ffmpeg/tests/seek.rs:255` explicitly uses region identification because AAC PNS state can differ after reset; source position is checked independently. `media/seek.rs:541–586` preserves the persistent decoder for local/prepared seek, while the already strict remote path rebuilds and replays from origin under its own budget. FFmpeg initializes PNS random state at decoder construction and advances it during noise-band decode; flush clears overlap without resetting that state. Saved tag source and URLs are in `upstream/sources.json`.

Controlled diagnosis separates a fresh/persistent decoder from demux seek/origin replay. Only fresh decoder + origin replay matches all six sequential suffixes bit-for-bit. Rebuilding without the same packet history is insufficient. A normalized independent CLI sequential/trim pipeline matches the unchanged reference; demux seek produces 2,489 differing frames in its own 4,800-frame tail. **Proven observations:** declared tail/count equality and sensitivity to decoder/packet history. **Mechanistic inference:** PNS state explains this sensitivity consistently with the saved FFmpeg source; no private RNG address/value or exclusive attribution of every differing bit was instrumented. **Proven contract boundary:** existing local seek tests explicitly exclude codec-noise bit identity while checking source landing. No identical private RNG values across builds are claimed.

| Target source sample | Original warm / D2 warm / cold / cold+prepared current tail | Sequential-reference differing frames (D2 modes) |
| --- | --- | --- |
| 0 | byte-identical across all four controls | 44387 |
| 9600 | byte-identical across all four controls | 34845 |
| 28800 | byte-identical across all four controls | 15870 |
| 52800 | byte-identical across all four controls | 2044 |
| 53248 | byte-identical across all four controls | 2044 |
| 57599 | byte-identical across all four controls | 1 |

The exact D2 number 2,044 is therefore evidence for this fixture/history, not a universal AAC seek error count. Strict local bit identity would require a separately budgeted replay/state contract; applying track-length replay silently would change latency and cancellation cost. The existing strict oracle failure remains visible and is not relabelled a PCM PASS.

## 13. AAC Original Baseline Comparison

The historical D2 prepared trace has 24,256 frames, the original warm control 5,056; **the entire 5,056-frame prefix is byte-identical in both actual and expected streams** (`d2-seek-prefix-comparison.json`). The remaining 19,200 frames are the declared successor, not an unexplained length difference.

New observations cover original warm, D2 warm, D2 cold without preparation and D2 cold with preparation at six positions. The declared current-source tails (57,600, 48,000, 28,800, 4,800, 4,352 and 1 frame) are byte-identical across all four modes. `aac-source-tail-comparison.json` records each comparison. The original implementation copy differs only by an additive observational test module; no lease or prepared implementation is imported into it.

The separate decoder control deliberately primes three packets before seek; its mismatch counts differ with decoder history, which is expected and is not misrepresented as reproducing the exact runtime prefill state. The failed initial untrimmed CLI comparison is retained; its 768 extra AAC tail samples are excluded only by the already established playable endpoint in the normalized control.

## 14. Native Format/Seek Regression

All 68 original application PCM cases pass unchanged. The 43 selected D2 cases pass again, including ordinary FLAC/MP3 exact PCM, namespace/source failures, prepared AAC, duplicates/equal bytes, short current, seek-FLAC→AAC, replan/revoke/Stop, cold/warm Undo and both original EOF/Previous race orderings. Exact warm Undo still retains eight restored pins after Stop in its budget test.

The original FFmpeg seek integration suite passes all three tests, including 512 persistent AAC seeks with independently checked source landing/region discrimination. These historical tests explicitly do not promise AAC noise bit identity. New seek observation tests passing their lifecycle/count assertions does not turn their strict PCM comparison into PASS. Boundary coverage for a new FLAC/MP3 prepared target remains NOT_QUALIFIED; no new short prepared-codec, no-Xing prepared or Ogg-FLAC scenario is invented.

## 15. Actual Slint Handoff Lifecycle

All four scenarios run in **actual winit/software X11 Slint event loops**, compiling the exact Adapter/UI source used by the candidate. Separate testing-backend component tests also pass. A hides the window while B authorization is held, then commits and restores. B destroys the component while B is armed, performs handoff without GUI, and creates a new component. C holds owner promotion after real callback acceptance, releases the window, queues removal through the Adapter, then allows adoption/retirement. D releases the window, changes next through Adapter DragQueue, revokes B, prepares C and observes A→C→B in authoritative order.

Every release verifies the old component Weak cannot upgrade. PCM is bit exact, commit count is one, authoritative order/current/transport are restored and the Adapter joins. Generation changes are the actual expected source transitions (1→2, or 1→3 with later ordinary continuation), not a false invariant that all sources share one generation. Deferred removal after commit succeeds with an empty UI error and actual queue revision 3.

Normal window backend retains four additional process FDs after first event-loop use. A no-audio-core control reproduces precisely 10→14 FD and stays 14 through all 16 release/recreate cycles. No media FD remains after desktop handoff cleanup; this stable backend retention is explicitly separate from native/media leases. No compositor frame-presentation or hardware/audio-route latency guarantee is asserted.

## 16. Deterministic Race Traces

Two new MP3 authorization interleavings use real LibraryReader/full SHA with a barrier at `hash_read`, not a completed synthetic pin: H→A, B armed, next changed to MP3 X, X hash held, actual library revision and replacement inode changed, then Previous with or without real A EOF first. X's stale completion never becomes a Grant/active source; existing Previous history and matched EOF guards remain authoritative. Raw owner authorization/plan/cancellation traces and exact PCM are retained in `late-mp3-races/`.

Actual desktop C records commit-before-release-before-owner-adoption and a deferred queue mutation; D records release-before-replan-before-new-commit. Stop during full SHA is separately controlled and joined. These test concrete causal orders, not all interleavings. **FLAC-ready replacement is NOT_QUALIFIED** because that target cannot pass current format admission; the race gate remains PARTIAL rather than disguising an earlier rejection as a successful prepared race.

## 17. FD Ownership and Release

D2.1 changes no lease policy: admission is metadata-only, normal current/prepared pins remain bounded, and native I/O descriptors have distinct owners. One authorizer plus one latest metadata request is preserved; cancel/revoke/retire eventually drop their own descriptors. Exact warm journal/restored pins are separately retained, including after Undo consumption and Stop.

The large source is **67115701 bytes** with valid MOV payload padding and real frozen identity. During its held full SHA: active media FD=2 plus authorizer FD=1. Stop receipt takes 1.338ms and leaves **1** blocked-worker FD visible; eventual release is observed 3.956ms from Stop after the barrier is released. Shutdown joins. Stop receipt was never treated as proof that an executing hash worker vanished.

Queue 16/256 controls exercise admission/play/pause/prepare, six transitions, Remove/Undo, Stop and shutdown. Their stable media FD envelope remains 0/2/2/4/0. Existing source-generation detachment code is byte-exact to D2 and Undo weak-lifetime cases pass; no new 100k native queue claim is made.

## 18. RSS/PSS/CPU/Latency Measurements

| Build | Cold queue | Prepared RSS / PSS KiB | Sampled peak RSS KiB | Whole-case CPU s / wall s |
| --- | --- | --- | --- | --- |
| D2 | 16 | 69144 / 55640 | 70608 | 0.31 / 0.523 |
| D2 | 256 | 69768 / 56384 | 71200 | 1.12 / 3.216 |
| D2.1 | 16 | 68472 / 55017 | 69972 | 0.30 / 0.523 |
| D2.1 | 256 | 69112 / 55679 | 71400 | 1.08 / 2.995 |

| Actual desktop scenario | First release ms | Restore ms | Whole-case CPU s |
| --- | --- | --- | --- |
| ui-armed-release | 1.177 | 26.013 | 1.08 |
| ui-auth-hide | 1.048 | 57.738 | 1.09 |
| ui-commit-release | 1.156 | 24.824 | 1.41 |
| ui-replan | 1.035 | 25.613 | 1.57 |

D2/D2.1 resource controls run sequentially with the same fixed AAC fixtures and private daemon setup. These are single warm-cache observations, not a statistically certified speedup. In particular, 256-case sampled peak RSS is slightly higher in D2.1 despite lower prepared-state RSS. PSS depends on library sharing; no sum of unrelated process RSS deltas is called total memory.

`measurements.json` includes UI phase-tagged hidden intervals, CPU tick deltas, RSS/PSS before/after, native hard/requested allocator metrics and actual preparation timing fields (`request→constructed`, `target→landed`, `request→ready`, `commit→accepted`). A zero/not-yet-recorded edge is not manufactured into a duration. Sampling is 10ms and can miss short peaks. UI restore includes actual component creation/projection; it is measured, not described as instant.

New FLAC/MP3 Ready/commit memory or latency does not exist and is NOT_QUALIFIED; measured refusal is not a fast prepared implementation. Large-file authorization cancellation is qualified separately from successful prepared admission. Advisory-cold/slow physical I/O, all-edge hardware latency, multi-hour soak and final allocator certification remain NOT_QUALIFIED. No output-callback hash/filesystem/destruction work or new format allocation path was added.

## 19. Security Regression

Fresh source/digest/canonical/selected identity remains independent of playback generation/media epoch. D1.1 scanner/root verifier and LibraryReader authorization are unchanged from D2; original root hardening tests pass. D2 negatives repeat deletion, bytes, replacement inode/rescan, symlink root, missing warm pin, wrong namespace, retirement and class downgrade.

The shared native validator rejects a wrong pin/target digest before Grant. New real-owner tests reject a forged candidate and wrong queue revision, and the unauthorized public caller cannot enqueue PinnedLocal preparation. Shared protocol tests reject stale/revoked plans and altered metadata; original bounded inspector tests run in the 86-test suite. No new-codec malformed decoder path is qualified because those formats fail closed before target native input construction. Private permit, cookie, outside path and profile gates remain intact.

## 20. Existing PCM/Remote/App Regression

Behavioral suites actually executed: **68/68 original PCM, 8/8 remote, 86 runtime, 24 library, 28 app**, plus the three original FFmpeg seek integration tests and all **43 selected D2 cases**. The remote wrapper uses a new evidence namespace and does not overwrite previous latest-run records. Exact execution argv, selected binary hash, owned daemon context, stdout/stderr and raw PCM are preserved.

Twelve shared prepared protocol cases also pass, as do the eight compatibility request tests, 24 native owner seek observations, four component lifecycle tests, four actual desktop scenarios, 16-window no-core control, real authority negative, 64MiB cancellation and two new MP3 race orderings. Tests count actual execution: the D2.1 runner checks the selected test exists and exactly one test passed; compilation or a zero-test process is never accepted as behavior evidence.

## 21. Rejected Approaches

Rejected: parser/allowlist-only format admission; reusing the AAC hard estimate for FLAC/MP3; claiming production resource certification from a private fixture permit; arbitrary pathname reopen; digest-only source substitution; LegacyLocal fallback; new output/order owner; relaxed generation/epoch/Grant or Undo fences; changing the original PCM tolerance/reference; replacing actual Slint with subscriber release; suppressing warm Undo pins to pass FD limits; silently adding source-length replay to local seek.

Historical failed attempts remain indexed in `failed-experiments.json`: the first seek diagnostic's landing ledger bug; untrimmed CLI endpoint mismatch; a zero-test authority attempt excluded as NOT_RUN; a correction attempt rejected by unchanged IdentityReuse (fixed by a fresh test occurrence ID); a 64MiB free metadata block correctly rejected by the library before changing the fixture to valid payload padding; and two cleanup assertions made before dropping test-owned hook/log handles. These are harness corrections, not removed production guards. Strict AAC mismatches remain unresolved by policy, not hidden by a green test-process status.

## 22. Unresolved Technical Risks

1. FLAC/MP3 need independently reviewed bounded grammar/replay, decoder/parser/metadata lifetime estimates, packet/trim/time-lead evidence and a current admission profile; none is issued here. Standalone owner profile identity/issuance also remains unqualified; the existing identity code requires the native extension mapping.
2. A local AAC bit-identical seek policy would need explicit replay/state and latency/cancellation budgets. Current source landing is correct under its established contract; strict sequential PCM remains unqualified.
3. Malformed/oversized new-codec prepared inputs, new short prepared successors, no-Xing trim and FLAC container variants are not qualified.
4. Physical cold/slow-disk throughput, new-codec preparation deadlines, hardware output latency and long-duration resource behavior remain absent.
5. Actual desktop backend retains a stable measured four-FD process overhead; native/media resources return independently. The backend control identifies its subsystem without claiming the exact internal four handle owners.

These are explicit technical limits, not universal filesystem race or format-safety certificates.

## 23. Product Decisions Still Required

D2 policies remain research choices: Cold Previous availability/hot retention, exact Warm Undo and restored source lifetime, Cold Undo reacquisition, permission/error timing, R1/R2 revision renewal, strict visible order when preparation is late, and acceptable FD/RSS/latency budgets. No policy was changed to obtain a test result.

Decide whether local AAC seek promises sample-accurate region landing or sequential bit identity, and approve the cost if full history is required. Decide format/layout support only after technical resource/PCM qualification. A private owner-authorized path is sufficient; public API expansion is not a product prerequisite.

## 24. D3 Readiness Assessment

**NOT_READY.** Actual Slint prepared handoff and the authority boundary have substantially stronger evidence. AAC behavior is now an explicitly documented contract decision with independent controls, rather than an unexplained D2-only discrepancy. Required new FLAC/MP3 prepared support and its resource/PCM matrix are still technically unqualified; overall PASS would be false.

Before D3: complete the bounded format-specific CRE models/profile and new-codec prepared matrix, qualify standalone owner build identity/profile issuance, decide/qualify local AAC seek policy, close remaining resource/performance limits, approve D2 Previous/Undo/revision/error budgets, then separately review minimal production migration. MAX_QUEUE stays 256; no native 100k admission or automatic Remote/Legacy migration is authorized.

## 25. Exact Reproduction Commands

Use the supplied actual dirty archive and verified D2/D2.1 patches. Existing fixed fixture corpora and local FFmpeg/PipeWire/Slint libraries are prerequisites; commands are offline and use the saved manifests. Run from repository root; choose a fresh destination.

```bash
python3 tests/qualification/prepared_compatibility/prepare.py \
  --evidence reports/rust_core/nui02d21 --source /absolute/fresh/d21-candidate
CARGO_TARGET_DIR="$PWD/native/target" CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 \
  cargo test --manifest-path /absolute/fresh/d21-candidate/native/Cargo.toml \
  --offline -j 1 -p liteplayer-runtime --lib --features slint-qualification \
  --no-run --message-format=json
# Select/copy compiler-artifact executable before another rebuild.
python3 tests/qualification/prepared_compatibility/run.py --binary "$BINARY" \
  --out /absolute/fresh/matrix --mode d2 \
  --test qualification::d21_tests::d21_native \
  --cases matrix-aac-aac,matrix-aac-flac,matrix-flac-flac,matrix-flac-mp3,matrix-mp3-mp3,matrix-mp3-flac,matrix-aac-mp3,matrix-flac-aac
env -u WAYLAND_DISPLAY python3 tests/qualification/prepared_compatibility/run.py \
  --binary "$BINARY" --out /absolute/fresh/desktop --mode d2 \
  --test qualification::slint_tests::d21::d21_slint_desktop \
  --cases ui-auth-hide,ui-armed-release,ui-commit-release,ui-replan
```

Each selected execution.json gives full argv/binary/environment for seek, races, resources and regressions. `seek_probe.rs` is the independent history example; `original_seek.rs` is the observation-only original implementation control, not the D2 candidate. `layout_audit.py`, `remote.py`, `summarize.py`, `report.py` and `preserve.py` preserve the analysis/package steps. A live authorized DISPLAY is required for the actual X11 desktop cases; testing backend does not replace them. The evidence bundle is not a clean-room binary reproducibility certificate.

## 26. Source/Binary/Oracle Hashes

`source-binary-hashes.json` records final isolated native source, new drivers/report, selected and historical binaries, patches and baseline archive. `oracle-hashes.json` verifies **8 fixed AAC fixtures and 127 codec corpus/metadata/reference files** against their unchanged manifests. Original application PCM oracle, sequential reference, queue sources and root authorization are separately preserved byte-exact as applicable.

`upstream/sources.json` pins saved FFmpeg 8.1.3 source URLs and SHA-256 for decoder/format reasoning; it is not represented as a reproducible proof of the distro's build provenance. `evidence-integrity.json` inventories regular raw evidence without traversing source/fixture symlinks. Selected runs reference their actual executable hashes, not a relabelled latest build.

## 27. Git Preservation

`preservation.json` verifies all **974 initial working files** and original HEAD/branch/index/staged/unstaged diffs. Production source is unchanged; original dirty changes and D2 artifacts are retained. No staging, commit, reset, clean or rebase occurred.

`d21-only.patch`, full `isolated-research.patch` and new-file `nui02d21-only.patch` are actually applied in a fresh extracted copy outside live Git, with byte-exact comparisons. `script-reproduction.json` verifies the supplied prepare command recreates final candidate native source. Root hardening, QueueReducer/MAX_QUEUE, original PCM/security references, EOF/epoch/Grant policies and warm Undo are not rewritten.

## 28. Final Status

```text
D21_BASELINE_PRESERVATION: PASS
D21_CRE_ROOT_CAUSE: PASS
D21_FLAC_PREPARED: NOT_QUALIFIED
D21_MP3_PREPARED: NOT_QUALIFIED
D21_MIXED_CODEC_PCM: PARTIAL
D21_AAC_SEEK: CONTRACT_DECISION_REQUIRED
D21_PREPARED_AUTHORITY: PARTIAL
D21_ACTUAL_SLINT_HANDOFF: PASS
D21_RACE_QUALIFICATION: PARTIAL
D21_RESOURCE_SAFETY: PARTIAL
D21_REGRESSION: PASS
D21_OVERALL: PARTIAL
PRODUCTION_MIGRATION: NOT_AUTHORIZED
NATIVE_100K: NOT_QUALIFIED
NUI_02D3_READINESS: NOT_READY
CONFIDENCE: MEDIUM
```

All PASS entries are limited by `final-status.json` scope notes.

1. **Why rejection?** The closed MOV/AAC atom/config parser is the first refusal; native FLAC/MP3 also lack reviewed metadata/replay, codec resource and time-lead certificate variants. The ordinary FFmpeg codecs are present.
2. **Are FLAC/MP3 now prepared?** No. Six actual matrix target requests reject with `PreparedLayoutUnsupported`, zero valid target commits. AAC→AAC and FLAC→AAC are real exact prepared handoffs; no cold continuation is substituted.
3. **Delay/padding/priming?** Actual MP3 packet evidence is 1,105 leading skip and 47/299 terminal discard for the fixed CBR/VBR targets; no-Xing trim remains unknown. Ordinary decode passes, but prepared MP3 correctness is not qualified. Existing AAC priming/tail handling and references are unchanged.
4. **Why 2,044 AAC frames?** Current-source samples are identical across original warm/D2 warm/cold/prepared. Fresh decoder+origin replay is exact; persistent/different packet history changes AAC noise samples. Existing local contract does not promise sequential PNS bit identity. No fix or oracle-error PASS is claimed.
5. **Authority contract?** Keep the verified ApplicationOwner-private path, full source identity and native Grant/epoch/plan guards. Raw public PinnedLocal Prepare stays refused; no public grant expansion is needed. Production standalone runtime identity/resource profile issuance remains unqualified; authority status is PARTIAL.
6. **Can Slint fully release at handoff?** Yes in all four actual winit/software X11 scenarios: old component Weak expires, exact PCM/native commit/order survive, and recreated UI matches authoritative state. Media FD ends at zero. Stable +4 desktop FDs are separately reproduced in a 16-window no-audio control.
7. **Cost?** Sequential D2/D2.1 16/256 controls retain 0/2/2/4/0 cold media FD with process RSS/PSS/CPU/timing records. Actual UI release/restore and hidden CPU are measured. There is no new-format Ready cost to report; slow disk/hardware/allocation certification remains incomplete.
8. **D3 blockers?** Technical: safe FLAC/MP3 CRE models/profile, standalone owner profile identity/issuance, new prepared PCM/trim/races and remaining resource qualification. Product: local AAC bit contract, Previous/Undo lifetime, revision renewal, permission/error timing, budgets and separately approved production migration.
