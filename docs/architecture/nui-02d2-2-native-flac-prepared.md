# LitePlayer — NUI-02D2.2: Native FLAC Prepared Certificate & Resource Model

Isolated Rust native research; 2026-11-06, Asia/Almaty.

Evidence: [reports/rust_core/nui02d22/](../../reports/rust_core/nui02d22/).

## 1. Executive Summary

**D22_OVERALL = PARTIAL. Production migration remains NOT_AUTHORIZED.** A native FLAC structural certificate prototype and immutable bounded replay are implemented in a separate research copy. Real cold LibraryReader authorization reaches the existing native prepared worker and Grant/Commit protocol. Eleven declared PCM scenarios, seven authority/lifecycle races and three actual Slint scenarios pass. Production source, queue order owner, MAX_QUEUE=256, native output and old oracles remain unchanged.

**The hard resource gate is not closed.** The code contains an explicitly unqualified allocation proposal, not a certified upper bound. `RESOURCE_MODEL_QUALIFIED=false`; native FLAC issuance outside the diagnostics test executable returns `PreparedRuntimeProfileUncertified`, and the normal policy never carries a FLAC capability. This is a reproducible experimental handoff result, not safe production format admission. Successful decoding and low observed allocation do not replace the missing proof.

## 2. Dirty Baseline & Preservation

Actual initial HEAD `f7485adf555afee10539ead88284c1425353504c`, branch `fix/eof-auto-01`, **987** tracked/untracked nonignored files. The historical D2.1 count of 974 was not substituted. HEAD, branch, index, status, staged/unstaged binary diff, file SHA-256 and archive were captured before D22 changes.

`baseline-verification.json` verifies D2.1's 334 native files, all 5,602 sealed regular evidence hashes, candidate reproduction and patches. `predecessor-patch-integrity.json` additionally checks the verified D2 base and D21 patch chain. `preservation.json`, `patch-proof.json` and `script-reproduction.json` are the final checks: live production and all initial files unchanged, layered/full/new-driver patches applied outside live Git and compared byte for byte. No staging, commit, reset, clean or rebase occurred.

## 3. D2.1 Starting Evidence

D21_OVERALL=PARTIAL. D21 native FLAC targets reject before input construction with `PreparedLayoutUnsupported`; ordinary FLAC decoding and FLAC→AAC preparation work. `baseline-controls/` reruns AAC→AAC, FLAC→AAC and FLAC→FLAC refusal on the preserved D21 executable. The actual refusal trace and zero target commits are retained.

Graphify was requested and called: `FORBIDDEN/no_workspace`, no accessible workspaces. `graphify.json` preserves both responses; no graph coverage is claimed. Dependency analysis follows actual inspector→policy→retained owner→media/seek→native decoder callers. Ponytail was limited to post-functionality local simplification; no simplification or LOC target was applied.

## 4. Native FLAC Grammar

The structural validator follows the native stream organization in [RFC 9639](https://www.rfc-editor.org/rfc/rfc9639.html). This report covers a stricter research profile, not the whole RFC streamable subset. The inspector validates marker, STREAMINFO, metadata ordering/last flag/lengths, every frame header and CRC8, numbering, subframe syntax and residual lengths, zero alignment padding, CRC16, exact frame boundaries and aggregate sample count. It never reconstructs PCM; FFmpeg remains the only decoder.

Both fixed and variable blocking are accepted. Fixed frame numbers must equal the true frame index, with full maximum-size nonterminal blocks. Variable sample numbers must equal cumulative samples. Rate, channel assignment and bit depth cannot change. A second scan rejects competing FFmpeg-style valid headers inside a true frame and counts all raw sync words to investigate parser-marker allocations. Unknown/overlong true coded numbers fail closed. STREAMINFO MD5 is informational here; the authorized full encoded SHA-256 is the binding authority. Semantic LPC/residual reconstruction and MD5 verification are not implemented by this structural parser.

## 5. Supported/Unsupported Layouts

**Experimental structural scope only; safe admitted scope is currently empty outside diagnostics tests.**

| Property | Proposed validated limit |
|---|---|
| Container | Native `fLaC` only |
| Encoded bytes | ≤131,072, reusing existing LOCAL_BYTE_CAPACITY |
| Metadata | ≤32 KiB; ≤16 blocks; STREAMINFO first, once, exactly 34 bytes |
| Audio | Mono/stereo; 44,100/48,000 Hz; 16/24 bits |
| Block size | STREAMINFO min≥16, max≤8,192; terminal block may be shorter |
| Frames | 1–1,024; total samples known, nonzero, ≤max_block×1,024 |
| Frame sizes | Both nonzero STREAMINFO min/max; every actual frame within bounds |
| Metadata allowed | Zero padding, one bounded Vorbis-comment block, one bounded seek table |
| Comments | ≤32; vendor≤256 bytes; entry≤512; value≤256; explicit plain-key list |
| Seek table | ≤128 points; sorted true frame/sample/relative-byte matches; zero placeholders |

PICTURE, APPLICATION, CUESHEET, unknown metadata, changing parameters, unsupported rates/channels/depths, negative LPC shift, Ogg FLAC and FLAC-in-MOV do not enter this FLAC certificate branch. No wrapper support is inferred. Comment keys are title/artist/album/date/genre/tracknumber/discnumber/comment/encoder, case insensitive. The limits are predicates on bytes, not fixture names. The owned test execution capability separately restricts which files the experiment may open.

## 6. CRE Certificate Design

`PreparedInspectionCertificate` holds a private format variant: MOV { original Layout, HardEstimate, EncodedLeadModel } or NativeFlac { structural FlacProof, unqualified FlacEstimate }. AAC getters return `Option`; FLAC cannot be read as a numeric AAC layout or lead model. Only two legacy test getter assertions needed mechanical `.unwrap()` adjustments; the MOV parsing implementation and its meanings are preserved.

The common certificate binds original PreparationAuthority/target identity, replay identity, format-model revision and runtime policy revision. FLAC adds validated layout, full digest-matched immutable replay and the proposed component inventory. A certificate alone cannot grant admission or open a native source. Normal policy has no FLAC revision. `RESOURCE_MODEL_QUALIFIED=false` additionally blocks FLAC issuance in non-test builds. The diagnostics permit is one-use, owned-daemon/PID/socket/cookie/expiry checked; its FLAC capability is an experimental policy proposal, never an issued resource profile.

## 7. Decoder Allocation Inventory

Pinned FFmpeg n8.1.3 source is retained under `upstream/`, with URLs and hashes. `abi-proof-v2/` compiles sizeof-only translation units from the independently configured source. Examples: FLACContext=264, FLACParseContext=160, FLACHeaderMarker=80, FLACDecContext=32, DecodeContext=384, FramePool=104 bytes. Public AVCodecContext=864 and AVFrame=424. Each tested fixed structure is below the proposed 4,096-byte object slot. This proves sizes for that configuration, not simultaneous counts or distro build provenance.

| Category / allocation source | Owner and driver | Release / overlap obligation |
|---|---|---|
| flacdec.c allocate_buffers | Probe/runtime decoder; max block×channels×S32, av_fast_malloc growth | Decoder close; possible probe/runtime overlap must be proven |
| get_buffer.c FramePool / AVBufferPool | Decoder/frame references; block/channel/format/alignment | Refcounted frames can outlive pool replacement; proposed four buffers/group not certified |
| flac_parser.c FIFO/wrap/markers | Input parser; bounded immutable bytes and candidate sync headers | Parser close/recreation; realloc old/new and rescans need complete multiplicity proof |
| demux.c packet/raw/probe queues | Format context; true frames/raw fragments and references | Queue drain/input close; proposed packet/ref count is not a closed proof |
| flac demux metadata / dict / seek index | Input/stream; whitelisted counts/lengths | Input close; rejected picture/cue/application paths unavailable |
| CustomAvio / probe | Input custom source, 32 KiB initial IO plus probe/rewind behavior | AVIO teardown; separate payload/transient category not fully closed in proposal |
| AsyncLocalByteSource | Existing 128 KiB byte owner, IO stack/budget | Existing join/retirement; current and prepared coexist |
| Replay / inspector | Existing retained owner; 128 KiB image, 1,024 frame descriptors, 128 seek points, 16 KiB scratch | Inspector temporaries drop before native open; image retained until owner retirement |
| Converter / PCM | Existing converter and bounded ring/block path; ≤2 channels, conversion views≤2,048 samples | Converter drain and epoch retirement; integer/mono SWR generalization still needs proof |
| Worker/current/retiring | Existing worker; explicit 2 MiB prepared stack | Current is separate from candidate increment; global overlap is not a process RSS theorem |

The runtime decoder explicitly uses one thread; FFmpeg discovery also requests one decoder thread. No new decoder or output engine was added.

## 8. Hard Resource Bound Model

**NOT_QUALIFIED.** `cre/flac.rs::estimate` is a proposed accounting inventory retained to compare observations. It uses checked arithmetic, per-allocation rounding, parser FIFO/wrap/marker terms, packet/reference terms, seek/dictionary limits, decoded/frame buffers, replay/inspection, worker stack and the old common transport/project policy. It retains the existing 5 MiB allowance and 16 MiB proposal; no new FLAC budget was selected from two measurements.

The current proposal uses 78 fixed-object slots, two decoder groups, eight decoded frame buffers and conservative-looking packet/parser multipliers. Their exact simultaneous upper multiplicities have **not** been proven. AVIO/probe payloads do not yet have a separately closed allocation category; spare numerical headroom is not proof. The borrowed 495,616-byte AAC SWR envelope has not been independently established for every admitted integer/mono FLAC conversion. Independently configuring upstream sources does not prove private layout/configuration of the installed shared libraries. These are concrete blockers to certificate qualification, not codec decode failures.

For the initial mono 24-bit target, the proposal yields hard=9,592,832, opaque=5,242,880, predicted=14,835,712 bytes. These are **hypothesis values**, not certified limits. A structurally valid 400-frame quiet file exceeds the proposed policy; encoded size>128 KiB and excessive frame/sample limits reject. None of those refusal tests certify the unresolved multiplicities.

Because the complete allocation/lifetime proof is missing, normal FLAC certificate issuance is disabled. No test-only numeric allowance was promoted into an issued production profile.

## 9. Encoded Lead & Readiness

No AAC encoded byte/time lead model is attached to FLAC. The entire admitted experimental encoded stream fits the existing byte-window capacity and is retained immutably. Readiness continues to require the existing real decoded PCM prefill/finite sealed-tail conditions and local source readiness. Merely validating or reading the whole encoded file does not synthesize Ready.

The tested prefill request is 2,048 output frames. Armed snapshots contain actual queued PCM (e.g. 2,212–8,192 frames); the 63-sample short target becomes ready through the finite sealed-tail case. The 3.072-second quiet target has only 458 encoded bytes but produces 147,456 source samples; actual handoff and exact output show that readiness is not inferred from byte count. The metadata inspection gate asserts not Armed before release. Longer/more expensive streams may exceed the structural or proposed resource cap; unrestricted long-track preparation is unqualified.

## 10. Bounded Metadata Replay

The FLAC experiment extends the existing retained `MetadataReplay` owner to freeze **all allocation-driving encoded bytes**, up to the existing 128 KiB byte capacity. This is explicitly broader than MOV metadata-only replay. It adds a retained image of up to 128 KiB alongside the existing 128 KiB asynchronous IO window; proposed accounting charges replay as 135,168 rounded bytes. It is not a per-queue-entry cache or a second source/decoder owner.

This extension is necessary: ordinary descriptor byte reads do not continuously revalidate the file stamp, and FLAC residual bytes can contain sync-header candidates that drive parser allocations. Metadata-only replay could not bind those counts under concurrent mutation. The full immutable image is SHA-256 compared to the authorized target representation, compared again against the retained descriptor before construction, and kept with the original source owner. Original path/descriptor stamp and pin checks remain. Mutation after the final check cannot substitute native parser bytes. After retirement the replay is dropped; cold queued items and warm Undo pins do not retain it.

## 11. Actual Implementation Changes

All implementation changes are under `reports/rust_core/nui02d22/isolated/native/`, supplied as `d22-only.patch` over the verified D21 candidate and full `isolated-research.patch` over the actual dirty baseline.

New `cre/flac.rs` implements bounded syntax/CRC scanning, snapshot/digest binding, native parameter matching and an explicitly unqualified estimate. Inspector certificate discriminant/getters, owner lead dispatch and private policy FLAC revision were extended. Existing media preparation passes the retained FLAC proof into the existing seek/decode worker and validates the actual native container/codec/rate/channels/time base/duration/padding against it. The original AAC/remote scope check remains for other prepared targets. Prepared inspector workers now specify the existing host-default 2 MiB stack explicitly; ordinary worker construction is unchanged.

Only diagnostics tests can select the experimental FLAC policy. New unit/native/Slint/resource harnesses are test-only. No QueueReducer, LibraryReader, root hardening, source table, ApplicationOwner protocol, native FFmpeg facade, output path or MP3 prepared implementation changed. Initial failed handoff (AAC-only native scope check), incorrect test expectations and gate experiments are retained in raw evidence.

## 12. Authority Preservation

Source identity and order still follow ColdSource→real LibraryReader→full encoded SHA/root authority→original PinnedLocalFile→owner-private prepare. No pathname reopen, LegacyLocal substitution, generic public permit or alternative authoritative order owner was introduced. The complete frozen SHA check supplements the original authority; it does not replace it.

Certificate authority/runtime checks reject wrong identity/revision; the real native source-mutation case rejects `PreparedMetadataChanged` before an unauthorized target open. A stale R1 library revision causes authorization rejection and zero native prepare requests. Original wrong namespace, wrong canonical candidate, public PinnedLocal, cancelled authorization and security negatives remain unchanged and pass. The final preservation script separately verifies queue/library/FFmpeg/app sources and original PCM oracle bytes against the D21/baseline contracts.

## 13. Native Grant/Commit/Revoke

`flac-handoff/` uses actual ColdBoundLocal selection and the existing Message::PrepareSuccessor, native Armed state, accepted prepared boundary and owner adoption. Each of 11 declared scenarios has one real native commit, one accepted prepared switch and one candidate native input construction. Unsupported cases are not counted as cold continuation successes.

`flac-races/` tests remove, replace, Stop at inspection, Stop after Ready, Previous with real history, stale revision and source mutation. Remove has zero target commit; reordering revokes the first FLAC target, prepares the replacement and has exactly one valid prepared commit, followed by the declared natural continuation. Final native owners and local IO workers reach zero and the source-generation Weak expires. Complete combinatorial revoke/epoch/namespace interleavings for every FLAC grammar class remain unqualified.

## 14. Independent PCM Oracle

Original FLAC references are retained byte exact; independent new signals are encoded and decoded by separate FFmpeg CLI executions. Additional constant/variable-block RFC fixtures have deterministic construction and independent CLI decoding. `fixtures.py`, generation commands, raw samples and `fixtures/manifest.tsv` make reproduction explicit. No old 68-case reference was changed.

Accepted native callback samples are compared in the existing normalized representation, **48,000 Hz stereo f32le**, with frame count, first mismatch, maximum sample error, extra/missing frames, accepted spans and epoch/plan boundaries. The structural inspector never supplies expected PCM. All 11 declared cases have zero differing frames and no first mismatch, including the 340 ms current-FLAC seek case. `oracle-hashes.json` verifies 135 original manifest entries and 22 actual run FLAC reference copies against immutable independent hashes. This is an independent execution/oracle path using the same pinned FFmpeg family, not a claim of decoder-implementation diversity.

| Scenario | Accepted output frames | PCM | Prepared commits |
|---|---:|---|---:|
| d22-aac-flac | 74880 | exact | 1 |
| d22-duplicate | 34560 | exact | 1 |
| d22-equalbytes | 34560 | exact | 1 |
| d22-flac-aac | 36480 | exact | 1 |
| d22-flac-flac | 34560 | exact | 1 |
| d22-flac-same | 36280 | exact | 1 |
| d22-long-quiet | 205056 | exact | 1 |
| d22-seek | 18496 | exact | 1 |
| d22-short-current | 17520 | exact | 1 |
| d22-short-target | 17343 | exact | 1 |
| d22-variable | 65403 | exact | 1 |

## 15. Gapless/EOF Results

For pre-armed scenarios the accepted-span oracle verifies complete old prefix, exact new prefix, no inserted silence, no missing/extra frames and exactly one prepared switch. Native final snapshots independently record one committed plan. Thus the result is a real prepared boundary, not concatenation of two standalone playbacks. Successful shutdown/retirement follows the actual boundary.

The deliberately short current and 63-frame target pass, as do equal-format, rate/channel/depth normalization, variable-block and current seek near EOF. These are accepted-output continuity proofs under the private daemon and software route. Acoustic/device latency, late preparation, cold disk and general slow-storage gaplessness remain outside qualification. AAC seek retains D21's `CONTRACT_DECISION_REQUIRED`; no full-origin AAC replay was introduced.

## 16. Malformed Input Tests

Four new nonignored FLAC unit tests pass. The malformed test executes 27 named truncation/header/metadata/parameter/frame/footer/last-flag variants plus 64 deterministic payload-bit mutations. Named raw rejection enums are in `flac-units.log`; the 64 mutation assertions are reproducible from the saved source. They fail before native payload construction. A separate test covers >128 KiB input, excessive frame/sample layout and a valid 400-frame input exceeding the proposed charge.

Full replay tests prove wrong encoded SHA→InvalidIdentity, wrong certificate authority/revision→StalePreparation, descriptor-byte change→PreparedMetadataChanged, expired inspection→PreparedAdmissionCancelled, and immutable replay returning original bytes after an underlying mutation. Native source mutation is separately exercised through the real owner. Invalid marker/wrapper dispatch remains fail closed. The new negative corpus does not include an independently generated actual Ogg-FLAC or FLAC-in-MOV prepared run, every maximum metadata/subframe combination, or allocation-fault injection; those are explicit gaps. No unsupported rejection is counted as prepared success.

## 17. Race & Cancellation

All seven `flac-races/` cases pass. The test-only metadata checkpoint is inside actual FLAC inspection and the real cancellation token is checked when it resumes. Stop/Previous are submitted while inspection is held, then the artificial hold is released; command completion and retirement are awaited. An earlier harness waited for Stop while holding the worker itself and timed out; that harness failure remains under `flac-races1/` and was corrected without changing production cancellation behavior. Previous initially had no history and correctly returned NoPrevious; the final test establishes real history before preparation.

The final stale-revision test changes Library revision before target authorization and observes an authorization rejection with zero native requests. The source-mutation test holds before-open verification and changes the actual selected file. Remove/replacement validate revoke and zero stale target commit; replacement PCM is exact. Total race elapsed and process samples are retained, but they do not isolate command cancellation or resource-release latency. No latency certificate is claimed from an artificial test hold.

## 18. Slint Lifecycle

Three **actual winit/software X11 event-loop** FLAC scenarios compile the exact existing application Adapter/UI: release during FLAC metadata inspection; release after Armed/before boundary; release after native commit/before owner adoption. The first uses the historical case name `d22-ui-auth-hide`, but actually calls component `release()` and asserts the old Weak expired while inspection is blocked. The recreated GUI restores authoritative order, accepted occurrence and transport, with one commit and exact PCM.

Measured restore calls are approximately 24.9–27.3 ms and release calls 0.95–1.15 ms in these instrumented runs. Final media FD=0. Total FD returns to initial+4, matching D21's separately preserved 16-window no-audio desktop behavior; no new all-FD-baseline claim is made. Four original AAC desktop controls, including replan, also pass. GUI never grants playback authority. Hardware output/compositor-independent latency remains unqualified.

## 19. FD/RSS/PSS/CPU

Final 16/256-item FLAC and AAC controls ran sequentially after builds/regressions, using the existing resource harness and fixed fixtures. Cold admission has zero media FD, playing/paused two, prepared four, Stop zero at the sampled phase snapshots. A transient **five** media FDs is observed in one FLAC loop sample; phase counts must not be misreported as a global maximum. All native owners/IO workers join and final descriptors/source generations are released.

| Final measured control | smaps peak RSS KiB | peak PSS KiB | observed VmHWM KiB | process CPU s | peak total/media FD |
|---|---:|---:|---:|---:|---|
| d22-cold-16 | 81572 | 65084 | 81544 | 0.32 | 36/5 |
| d22-cold-256 | 83188 | 66652 | 83140 | 1.27 | 36/4 |
| cold-16 | 83748 | 67027 | 83676 | 0.31 | 36/4 |
| cold-256 | 84036 | 67742 | 84028 | 1.10 | 36/4 |

VmHWM and smaps_rollup are different kernel observations and may differ slightly. These are whole-process measurements, not candidate incremental allocation. CPU includes authorization/inspection/test orchestration/playback; isolated preparation CPU is not measured. Native post-inspection Prepare/Ready timestamps are retained (roughly 2.3–5.5 ms in declared cases); they are not the total cold SHA+inspection→Armed latency. Cancellation/release latency is not separately certified.

`allocation-components/` observes native custom-AVIO open/discovery/full decode/conversion/close without Rust or output authority. Across the nine initial component runs, observed allocation delta peaks are 147,632–366,656 bytes. Post-close allocator delta is 10,192–14,064 bytes; it is not interpreted as leaked native owners. The probe excludes Rust replay/stacks/transport/current+retirement overlap and does not certify the full bound. Sources, commands and raw stage counts are saved. Initial resource/UI runs overlapped compilation; final controls are separately named. No RAM reduction or general maximum-performance promise is made.

## 20. Regression Matrix

| Required control | Executed result |
|---|---|
| Original accepted PCM | 68/68 pass |
| D2 selected cases | 43/43 pass |
| Remote playback/security | 8/8 pass |
| Original runtime unit identities | All 86 preserved and pass; 102 total with feature/new tests |
| Library | 24/24 pass |
| App with rcg07-tests | 28/28 pass; default 12-test run retained separately |
| AAC/MOV compatibility | 8/8 declared outcomes, including legacy FLAC/MP3 refusal |
| AAC local seek controls | 18/18 behavior observations; existing strict bit-identity decision remains open |
| Actual AAC Slint desktop | 4/4 pass |
| Existing prepared protocol negatives | 12/12 pass |
| New structural FLAC units | 4/4 pass with internal valid/adversarial cases |
| New native handoff / races / desktop | 11/11, 7/7, 3/3 pass |
| New final queue resource controls | 16 and 256 pass |
| Non-test diagnostics build | cargo check passes; FLAC issuance explicitly blocked |

`regression-commands.json`, per-case execution.json, immutable executable hashes and logs identify each actual run. Zero-test execution is rejected by the new runner. The old 86 runtime test names are matched individually in `runtime-regression-identity.json`. Security behavior passed even where a new process-observer exit race produced a StopIteration; raw log is retained, observer fixed, no memory conclusion drawn from that affected run. Original oracle manifests and AAC seek implementation remain unchanged.

## 21. Rejected Alternatives

Rejected: treating FLAC as AAC with another allowlist; using STREAMINFO numbers without scanning frames; inferring Ready from compressed byte count; keeping mutable payload while claiming exact parser allocation counts; opening a path instead of the authorized descriptor; cold continuation counted as prepared; generic MP3/codec framework; new authoritative playback/order owner; arbitrary fixed FLAC memory allowance; declaring the 78-slot proposal proven from low observed peaks; silently enabling production after unit-test success.

The bounded full encoded replay is an explicit FLAC research contract extension, with its extra retained cost documented. Ordinary AAC local seek was not changed to full-origin replay. No simplification was applied to verified contracts.

## 22. Remaining Qualification Gaps

The blocker is **safe class-wide resource admission**, not native decoding or Grant/Commit. To qualify this candidate: close exact simultaneous fixed-object, packet/ref, frame-pool and parser/realloc bounds; explicitly include AVIO/probe/rewind payloads; validate integer/mono SWR allocation envelope; bind the proof to actual native library build/configuration and allocator profile; then stress all maxima and current/prepare/commit/retirement overlap. Existing source snapshots and sizeof tests cannot establish those missing facts.

Also outstanding: independent differential syntax/adversarial coverage of LPC/Rice5/escape/wasted-bit extremes and valid embedded competing headers, actual Ogg/MOV-FLAC negative native runs, FLAC-specific cross-namespace/Grant interleavings, allocation-failure injection, isolated preparation CPU and cancellation/release latency, storage/hardware/long-duration qualification. These gaps keep grammar/security/resource status partial and the whole research status PARTIAL. Normal format admission stays closed.

## 23. MP3 Preparation Implications

MP3_PREPARED remains NOT_QUALIFIED, with no implementation expansion. Reusable mechanisms are original descriptor/root/identity authority, one-use owned admission, format discrimination, immutable replay ownership, cancellation, PCM prefill, Grant/epoch/revoke and retirement tests. FLAC frame grammar, buffer multipliers, STREAMINFO properties and compressed-byte scope are not MP3 proofs.

MP3 still needs independent ID3 limits, MPEG frame/reservoir/VBR/Xing/VBRI/trim and resync/resource/replay validation. No future-framework abstraction was added merely to anticipate it.

## 24. Standalone Profile Requirements

STANDALONE_PRODUCTION_PROFILE=NOT_QUALIFIED. No profile was issued. D21's native-executable identity/profile gap remains: the existing production profile discovery expects the liteplayer_native shared object. The diagnostics daemon/PID/socket/cookie permit is private test authorization and is never a substitute for an actual native runtime/library/build/allocator resource certificate.

Before D3: close the FLAC hard model and safe issuance; qualify standalone executable/profile binding; close remaining format/security/resource measurements; separately decide the AAC local-seek bit contract and outstanding D2 Previous/Undo/revision/error budgets; review any MP3 proposal separately; obtain separate authorization before production migration. MAX_QUEUE remains 256; native 100k and D3 are not ready.

## 25. Reproduction Commands

Run from repository root. Existing fixed original fixture corpora, system FFmpeg/PipeWire/Slint libraries and a live X11 DISPLAY for actual desktop tests are prerequisites. Use fresh output directories for individual repeats; supplied scripts retain exact selected binary hashes. `prepare.py` refuses an existing destination.

```bash
python3 tests/qualification/native_flac_prepared/fixtures.py
python3 tests/qualification/native_flac_prepared/prepare.py \
  --evidence reports/rust_core/nui02d22 --source /absolute/fresh/d22-candidate
CARGO_TARGET_DIR="$PWD/native/target" CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 \
  cargo test --manifest-path /absolute/fresh/d22-candidate/native/Cargo.toml \
  --offline -j1 -p liteplayer-runtime --lib --features slint-qualification \
  --no-run --message-format=json
# Copy the compiler-artifact executable before another build overwrites it.
python3 tests/qualification/native_flac_prepared/qualify.py --binary "$BINARY"
python3 tests/qualification/native_flac_prepared/regressions.py --binary "$BINARY"
python3 tests/qualification/native_flac_prepared/summarize.py
python3 tests/qualification/native_flac_prepared/report.py
python3 tests/qualification/native_flac_prepared/preserve.py \
  --evidence reports/rust_core/nui02d22
```

The qualification/measurement scripts write under the D22 evidence namespace; archive prior output or choose fresh per-case `run.py --out` destinations before repeating a full suite. Exact native/remote/resource argv is in execution.json and command manifests. Actual desktop orchestration removes WAYLAND_DISPLAY. The allocation component compile commands are in allocation-components/commands.json; ABI reproduction is `abi_probe.py --source CONFIGURED_FFMPEG_SOURCE --out FRESH_DIR`. The package is a byte-exact source reconstruction, not a clean-room reproducible distro binary certificate.

## 26. Source/Binary/Oracle Hashes

`source-binary-hashes.json` covers final isolated native source, selected and historical executables, drivers/report, baseline archive and layered/full/new-driver patches. `patch-proof.json` actually applies all three package forms outside live Git and verifies resulting bytes; `script-reproduction.json` exercises the supplied reconstruction command.

`oracle-hashes.json` verifies all original 8 AAC and 127 codec manifest entries plus D22 fixtures and actual run reference copies. Native accepted.f32le/reference.f32le, accepted-spans.tsv, snapshots, owner event/authorization logs, source/binary identities, process samples and failed experiments are retained. `evidence-integrity.json` seals regular raw evidence without traversing isolated source/fixture symlinks. Upstream archives/source URLs/hashes and independently configured ABI probes are retained; they are not misrepresented as the installed distro library build provenance.

## 27. Final Status

```text
D22_BASELINE_PRESERVATION: PASS
D22_FLAC_GRAMMAR: PARTIAL
D22_FLAC_CERTIFICATE: NOT_QUALIFIED
D22_FLAC_HARD_RESOURCE_MODEL: NOT_QUALIFIED
D22_FLAC_LEAD_READINESS: PASS
D22_FLAC_PREPARED: NOT_QUALIFIED
D22_FLAC_PCM: PASS
D22_FLAC_GAPLESS: PASS
D22_FLAC_SECURITY: PARTIAL
D22_FLAC_LIFECYCLE: PASS
D22_RESOURCE_QUALIFICATION: PARTIAL
D22_REGRESSION: PASS
D22_OVERALL: PARTIAL
MP3_PREPARED: NOT_QUALIFIED
STANDALONE_PRODUCTION_PROFILE: NOT_QUALIFIED
PRODUCTION_MIGRATION: NOT_AUTHORIZED
NATIVE_100K: NOT_QUALIFIED
NUI_02D3_READINESS: NOT_READY
CONFIDENCE: MEDIUM
```

Each PASS is limited to the saved fixture/experimental scope in final-status.json. Resource qualification is intentionally not inferred from functional success.

1. **Supported subset?** No newly certified normal-build prepared subset. The diagnostics experiment accepts the explicitly bounded native FLAC grammar in section 5 and demonstrates 11 real handoffs; its hard model is not qualified.
2. **Certificate properties?** Exact marker/STREAMINFO/metadata bounds, rate/channel/depth/block/frame/sample consistency, numbering/CRC/frame boundaries, comment/seek restrictions, immutable whole encoded image and matching authorized full SHA, original authority and revisions. The resource proposal is explicitly not a reviewed proof.
3. **Allocation/lifetime upper bound?** Not yet proven. Source/ABI inventory and component observations exist, but simultaneous object/frame-pool/packet/parser/AVIO/SWR lifetimes and installed native build binding remain open. Therefore normal issuance refuses; neither measured peaks nor budget headroom is called a hard bound.
4. **Real Ready?** Existing actual PCM prefill or a sealed finite short tail plus native/local readiness, under the original authority. No bytes-to-bitrate readiness formula.
5. **FLAC→FLAC Grant/Commit?** Yes in the private experiment, with Armed before boundary, one committed plan, exact accepted old/new spans, normal retirement and original source type/owner.
6. **Independent PCM?** All 11 declared scenarios are exact in 48 kHz stereo f32le, plus replacement and actual UI cases. Original references remain unchanged, 22 used FLAC reference copies are hash-checked. This is independent CLI/oracle execution, not a different decoder implementation.
7. **Cancellation/Stop/Previous/UI?** Seven real races and three actual Slint release/recreate boundaries pass; source replacement and stale revision fail closed, no stale target commit, final native owners/workers/media FDs release. Artificial test holds do not establish a cancellation-latency upper bound.
8. **Cost?** Extra retained FLAC image≤128 KiB alongside existing IO window; explicit 2 MiB prepared stack. Measured FLAC 16/256 controls peak smaps RSS 81,572/83,188 KiB, PSS 65,084/66,652 KiB, process CPU 0.32/1.27 s. Prepared phase media FD=4, observed transient maximum=5; final=0. Native timing and UI restore measurements are scoped as described; isolated preparation/cancel/release latency remains unqualified.
9. **Reuse for MP3?** Common descriptor/identity/format-discriminated admission/replay/PCM/Grant/retirement machinery. No reuse claim for FLAC grammar, frame/resource/lead scalars or trim semantics.
10. **D3 blockers?** Closed safe FLAC resource/certificate/profile proof, native standalone executable/library/allocator identity, missing adversarial/resource/storage/hardware coverage, AAC seek contract decision and separately reviewed remaining D2/product budgets and production migration. MP3 and native100k stay unqualified.
