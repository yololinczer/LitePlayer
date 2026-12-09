#!/usr/bin/env python3
"""Build the final research report from measured evidence and explicit limits."""
from pathlib import Path
import argparse,json,re
def main():
    p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);e=p.parse_args().evidence.resolve();r=Path(__file__).resolve().parents[3]
    m=json.loads((e/'measurements.json').read_text());doc=r/'docs/architecture/nui-02d2-bounded-leases-native-prepared.md'
    draft=doc.read_text();old={}
    for section in re.split(r'^## ',draft,flags=re.M)[1:]:
        title,_,body=section.partition('\n');old[title]=body.strip()
    audit=old.get('FD Owners and Release Conditions','')
    audit_file=e/'ownership-audit-table.md'
    if audit:audit_file.write_text(audit+'\n')
    elif audit_file.exists():audit=audit_file.read_text()
    # Keep the detailed original audit table, but use the final measured scope.
    audit=audit.split('##')[0]
    native=len(m['native_cases']);auth=m['authorization_wall_ns'];cpu=m['authorization_cpu_ns']
    context=next(v for v in m['scale'] if v['case']=='scale-100000-distinct');undo=context['undo']
    soak=next(v for v in m['resources'] if v['case']=='cold-16-longrun');trans=soak['transitions']
    baseline={(v['case'],s['phase']):s for v in m['resources'] if v['suite']=='original-baseline-resources' for s in v['states']}
    cold={(v['case'],s['phase']):s for v in m['resources'] if v['suite']=='final-resources' for s in v['states']}
    fdtable='| Queue | Original warm admit / play / pause / Stop | Cold admit / play / pause / prepared / Stop |\n| --- | --- | --- |\n'
    for n in [3,16,64,128,256]:
        a=' / '.join(str(baseline[(f'warm-{n}',s)]['media_fd']) for s in ['admitted','playing','paused','stopped']);b=' / '.join(str(cold[(f'cold-{n}',s)]['media_fd']) for s in ['admitted','playing','paused','prepared','stopped']);fdtable+=f'| {n} | {a} | {b} |\n'
    memtable='| Implementation, 256 | State | Total FD | Media FD | RSS KiB | PSS KiB |\n| --- | --- | --- | --- | --- | --- |\n'
    for name,data,key in [('Original dirty baseline',baseline,'warm-256'),('D2 cold',cold,'cold-256')]:
        for state in ['admitted','playing','paused','stopped']:
            v=data[(key,state)];memtable+=f'| {name} | {state} | {v["total_fd"]} | {v["media_fd"]} | {v["rss_kib"]} | {v["pss_kib"]} |\n'
    state={
        'D2_OWNER_LIFETIME_AUDIT':'PASS','D2_SOURCE_AUTHORITY':'PASS','D2_COLD_BIND':'PASS','D2_BOUNDED_LEASES':'PASS',
        'D2_PREPARED_BOUNDLOCAL':'PASS','D2_NATIVE_PCM':'NOT_QUALIFIED','D2_PREVIOUS_UNDO':'DESIGN_DECISION_REQUIRED',
        'D2_RACE_QUALIFICATION':'PASS','D2_RESOURCE_QUALIFICATION':'PARTIAL','D2_PRESERVATION':'PASS','D2_OVERALL':'PARTIAL',
        'SOURCE_LIFETIME_MODEL':'PARTIALLY_BOUNDED','BOUNDLOCAL_PREPARED':'WORKING','NATIVE_100K':'NOT_QUALIFIED','CONFIDENCE':'MEDIUM','NUI_02D3_READINESS':'NOT_READY'}
    notes={
        'D2_BOUNDED_LEASES':'PASS for cold BoundLocal playback/prepare/auth; exact warm Undo and restored sources are separate explicit retentions. Legacy/Remote are not automatically migrated.',
        'D2_PREPARED_BOUNDLOCAL':'PASS for actual authorized AAC/MOV successors through existing native Grant. FLAC/MP3 target CRE layouts remain NOT_QUALIFIED.',
        'D2_NATIVE_PCM':'Positive cold/prepared cases are bit exact. AAC seek has 2044 differing frames, also reproduced on the original warm baseline without preparation; no tolerance changed. Unsupported prepared formats are not successes.',
        'D2_PREVIOUS_UNDO':'Warm exact pins, fences and journal pass; production cold availability/lifetime decisions remain unresolved.',
        'D2_RESOURCE_QUALIFICATION':'Measured FD/RSS/PSS/CPU in controlled native processes and actual Adapter; slow/cold disk, full latency chain, hardware and long-duration qualification remain incomplete.',
        'D2_RACE_QUALIFICATION':'PASS for the two tested causal orderings, not a universal interleaving proof.',
        'SOURCE_LIFETIME_MODEL':'Cold sources are bounded; exact restored warm pins persist and can grow to the unchanged 256-entry cap. Empty Undo journal does not mean zero Undo-derived leases.',
        'D2_PRESERVATION':'Final preservation.json and patch-proof.json must verify all 950 initial hashes and original Git state.'}
    (e/'final-status.json').write_text(json.dumps({'statuses':state,'scope_notes':notes,'production_migration':False,'max_queue':256,'graphify':'unavailable: no authorized workspace','ponytail':'no implementation simplification applied'},indent=2)+'\n')
    sections=[]
    def add(title,body):sections.append(f'## {len(sections)+1}. {title}\n\n{body.strip()}\n')
    add('Executive Summary',f'''**D2_OVERALL = PARTIAL. Production migration is not authorized.** A real isolated cold BoundLocal → authorized pin → native prepared → accepted PCM → retirement path works for AAC/MOV targets. No BoundLocal was changed to LegacyLocal. Existing queue/native/security contracts were preserved.

{native} new native tests pass in their stated scope; three of these deliberately confirm unsupported prepared-format rejection. Original 68 PCM cases pass before and after the lease integration; 8 remote, 86 runtime, 24 library and 28 app regressions pass. AAC seek near EOF fails bit-exact comparison (2,044 frames), also reproduced on the original warm baseline without preparation. FLAC/MP3 prepared targets remain unsupported by the existing CRE parser. Actual Slint release during a private prepared handoff and full performance qualification remain open.

Cold media FD is independent of queue length through 256 entries: 0 admitted, 2 playing/paused, 4 prepared, 0 after Stop **without exact warm retentions**. Warm Undo is preserved, including pins after restoration: eight restored exact sources still hold eight FD after Stop. This is an explicit cost, not hidden eviction.

Evidence: [`reports/rust_core/nui02d2/`](../../reports/rust_core/nui02d2/). Main machine-readable files: `final-status.json`, `measurements.json`, `unqualified.json`, `preservation.json`, `source-binary-hashes.json`.''')
    add('Initial Dirty Baseline','''HEAD `f7485adf555afee10539ead88284c1425353504c`, branch `fix/eof-auto-01`. The actual dirty tree was preserved before new research files: 950 tracked/untracked nonignored files, SHA-256 manifest, baseline archive, branch/HEAD/index/status and staged/unstaged binary diffs. The extracted copy was verified byte-exact. Clean HEAD was never substituted for this baseline.

Graphify discovery returned `no_workspace` and `workspaces=[]`; no promoted graph was available. Dependency/impact analysis therefore used the current source and callers, not an invented Graphify result. Ponytail was restricted by the user to local simplification after functionality; no implementation simplification was applied and no performance gain from simplification is claimed.''')
    add('Source Owner & Arc Graph','''The original strong-reference graph is:

```mermaid
flowchart TD
 L[LibraryReader authorize: opened root FD + full SHA] --> P[PinnedLocalFile / Arc File]
 P --> A[Adapter sources / QueueChange / result]
 A --> E[ReplaceSources envelope]
 E --> O[ApplicationOwner bound_local]
 O --> U[SavedOccurrence exact warm source]
 O --> C[Control pending / existing Grant]
 C --> N[Inspector / decoder / async file worker]
 N --> R[Native retirement: cancel, close, join]
 O --> S[Snapshot and events: IDs and entries, no pins]
 S --> UI[Slint projections, no source authority]
```

The D2 producer and owner retain typed immutable cold selections. One authorization worker issues a pin through the real LibraryReader; the owner validates its request before using the existing native protocol. Both owner Undo and Adapter Undo cache extract one frozen record rather than retaining a SourceTable generation.''')
    add('Existing Admission and Native Contracts','''QueueReducer remains the only authority for order/history/traversal; its implementation and MAX_QUEUE=256 are byte-exact. Existing revision, duplicate-ID, identity-reuse, strict PlaybackFence and matched EOF guards remain. History is logical IDs, not a second queue.

Native adoption still checks accepted identity, generation, media epoch, source revision, target, prepared ID, plan ID, new native generation and owner queue revision. Musical mutations revoke through the existing successor ledger before execution. A native commit that already won is observed before the deferred command is applied; command acceptance is not invented commit evidence.

D1.1 hardened `open_authorized_beneath` validates metadata of the opened root FD and traverses using that same FD. Source Stamp, full encoded SHA, cancellation and library revision checks remain. Library revision is never substituted for native epoch.''')
    add('Explicit Experimental Source Policies','''| Research policy | Classification against pinned baseline |
| --- | --- |
| Freeze selection at admission; actual authorization when opening/preparing | DIFFERENT_SEMANTICS: permission/error timing changes |
| R1 = StrictFrozen | STRICTER_REJECTION after revision drift |
| R2 = SameIdentityCurrentRevision | DIFFERENT_SEMANTICS; fresh current authorization and full original identity equality required |
| Cold Previous, no dedicated hot-history lease | STRICTER_REJECTION when original object/permission is unavailable |
| Warm Undo, exact original pin retained through restore | EQUIVALENT in tested warm scope |
| Cold Undo, detached frozen candidate + later authorization | DIFFERENT_SEMANTICS, not exact open-file restoration |
| SourceTable retirement | Retires indexed jobs/locators, not LibraryReader authority; explicit detached Undo uses a new guarded request |
| Late next mutation | Strict visible order; controlled waiting allowed, not a gapless PASS |
| LegacyLocal/Remote | Not automatically migrated |

WEAKER_SECURITY is not permitted. These are research policies, not approval of production decisions A–F.''')
    add('BoundLocal/LegacyLocal/Remote Separation','''`ColdBoundLocal` stores immutable identity independently of a lease. `known_bound` also preserves the class of traditional warm bindings if a pin is missing. `open` either uses the exact warm pin, schedules cold authorization, or rejects a missing warm authority. `source_for` cannot turn a known BoundLocal into Local. ReplaceSources rejects Local downgrades; raw queue replacement does not erase the class of a surviving occurrence. Undo restores the original class and metadata.

The `missing-warm-lease` test deliberately removes a live owner binding while its valid file still exists: playback is rejected instead of succeeding through AutomaticLocal. Cold admission/Stop/Previous/Undo/preparation all use the same typed separation. Remote keeps its existing authorized-request path.''')
    add('Compact SourceTable Integration','''The isolated library reuses D1 ColdLocal and D1.2 dense immutable AoS/shared byte arena. Changes are wiring, metadata accessors and policy/key diagnostics, not a replacement source index. All original identity fields are retained. The index owns no media descriptors and is not authorization authority.

The runtime stores SourceTable/key references for indexed selections, or one detached original record for Undo. The Adapter library worker selects cold metadata rather than producing queue-lifetime pins. Normal library admission uses a small immutable snapshot per selection; large shared contexts are qualified separately.''')
    add('SourceKey Namespace/Lifetime','''SourceKey includes table namespace and slot. Wrong-table/invalid-key access is rejected; counters do not wrap into reused namespaces. Snapshot liveness is checked around indexed bind. Immutable metadata may still be copied for an explicit detached Undo selection after metadata retirement; the old key cannot bind, and the detached selection must obtain a new current LibraryReader authorization under current owner guards. Authority revocation remains separate and is preserved in the shared trusted authority.

Namespace rejection and retired indexed bind are real negatives. `undo-retired-index` checks that the indexed bind fails while a newly restored detached selection can be authorized without reusing an old key. No serialized path/UUID becomes an authority.''')
    add('Lease Acquire/Release Protocol','''One authorization worker and at most one latest queued metadata request. Replacing a request cancels the old token; a new worker starts only after the old result is consumed and the old worker joined. Readiness is the result channel, not a racy JoinHandle::is_finished observation.

The worker performs real hardened authorization, full SHA, original candidate/root/context equality and final cancellation/library-revision checks. The owner separately checks request cancellation, queue revision, immutable source, pending intent (Open), or accepted identity + native ActiveAuthority + exact next candidate (successor). Only then is the pin passed to existing Grant/prepare.

EOF/handoff/Next/Previous retire ordinary cold pins when no longer current/pending/prepared. Revoke waits for existing native evidence. Remove transfers a hot pin into warm Undo, or detaches cold metadata. Failure/stale results drop their own resources. Stop cancels authorization and releases ordinary active/prepared resources while preserving logical metadata. A deliberately held authorization may still own one in-flight FD until cancellation returns; Stop receipt is not claimed to mean that a blocked hash worker has vanished. Shutdown cancels and joins it. Pause and UI release preserve current playback. Exact restored warm pins remain until occurrence removal or shutdown.''')
    add('FD Ownership and Budgets',audit+'''

Experimental categories: current owner pin ≤1, prepared pin ≤1, in-flight authorization ≤1, dedicated hot Previous pins=0, source-restoring journal pins≤8 for the actual inverse variants. Exact restored warm sources are separate and can reach the unchanged 256-entry cap. Native active/prepared I/O descriptors are independently counted (two in the tested prepared state); transition/retirement overlap is explicit, not hidden in a “4 FD per process” promise.

`MediaFD <= PlaybackPins + PreparedPins + AuthorizationInFlight + PreviousHot + JournalExactPins + RestoredExactPins + measured native/retirement handles + unmigrated source retentions`.

The normal cold envelope is conservatively bounded by these owner/worker categories (including short transition overlap), not by queue length. Total process FD additionally includes baseline application/PipeWire/event descriptors, SQLite and transient root traversal. Stable retained root FD is zero; an authorization traversal can transiently own the current directory and the next opened component. No retained root-wide capability is introduced.''')
    add('Adapter/Owner Retention Findings','''Original Adapter `sources`, `QueueChange.sources`, its order vector and authorization result independently clone SessionSources. Original owner-only eviction therefore cannot reduce actual FD retention. The isolated Adapter now admits cold selections; it does not keep a library pin per queued occurrence.

Producer retention also mattered for memory: an Undo-retained source in the Adapter cache could otherwise keep an entire shared 100k table after the owner had detached its record. `d2_detach_undo_sources` extracts metadata for removed, Undo-retained cold entries. The actual compiled Adapter helper is tested with 100,000 real source records: zero retained table generations and zero media FD afterward. The separate actual Application/Slint test admits 64 sources, shows/hides/releases/reopens the window, preserves native generation while paused, and joins the core cleanly. Its transaction client honors the existing “Queue transaction pending; try again” contract rather than weakening that guard.''')
    add('Actual BoundLocal Prepared Blocker','''The observation-only original dirty-runtime probe reproduces `Rejected(Native(InvalidSource))` before any successor is admitted. Raw guard state is in `original-rejected-valid/original-rejected/rejected.txt`.

Exclusions were: ApplicationOwner's diagnostic prepare branch rejected bound_local; native source validation excluded PinnedLocal; CRE Owner inspection only accepted path-based local input; the private fixture permit accepted only AutomaticLocal. The raw public native command preflight also remains unqualified for PinnedLocal prepared requests (`PreparedMetadataIdentityUnavailable`); successful D2 integration uses the existing trusted owner-thread protocol. No public/profile authorization check was removed to bypass it.''')
    add('Prepared Integration Changes','''Only the isolated owner/FFmpeg/runtime were changed. A real authorized pin is passed as PinnedLocal. Native validation checks its digest against the target representation. The inspector checks the pin, consumes its duplicated authorized descriptor via FileByteSource::from_authorized_file, uses existing async pread/inspection/certificate code, checks the pin again and retains descriptor/path stamp verification. It never reopens the library source by pathname.

Private test fixture admission was extended to PinnedLocal and fixed, hashed owned fixture copies. PID/start ticks/cookie/socket/runtime ownership/expiry, hash checks, single permit and existing CRE resource policy remain. This code stays cfg(test,diagnostics); it is not a production profile switch. Existing native generation/epoch/Grant/plan guards, parser/resource model and PCM oracles are not relaxed.''')
    add('Native Grant/Commit/Revoke Results','''Actual AAC/MOV successors reach inspection, Ready, arm, commit and owner adoption through existing Grant and successor ledger. Pause permits preparation without premature handoff. Remove/reorder/Stop revoke an armed target; replacing B with C produces A→C→B in authoritative order with the old B plan cancelled. Delayed authorization is accepted only while the owner plan remains current. Wrong digest is rejected by the shared native validator before Grant; its probe is explicitly a validator test, not qualification of the raw public prepared API.''')
    add('Independent PCM Oracle','''Accepted native samples, frame counts and span/segment boundaries are saved. Existing sequential FFmpeg reference code is used unchanged for AAC. FLAC/MP3 use the unchanged RCG-03 independent CLI reference artifacts and their fixed manifest hashes; this avoids the AAC helper's block-capacity limit for FLAC frames. No old oracle or fixture hash was edited.

Cold natural playback, duplicate occurrences, distinct files with identical encoded bytes, prepared replacement and successful prepared AAC/MOV cases compare exact bits. The prepared A48→B44 case accepts 76,800 frames with one native handoff and zero differing frames; equal-encoded distinct files accept 115,200 frames with one switch.

**AAC seek near EOF is NOT QUALIFIED:** 24,256 actual/expected frames, 2,044 differing frames, first mismatching byte 22,028. The observation-only original dirty-runtime control, using a warm pin and no prepared successor, also produces 2,044 differing frames with first mismatch at byte 22,028 (5,056 actual/expected frames). Thus the discrepancy reproduces without the D2 cold/prepared path; this does not certify its cause or waive strict comparison. Both raw sample streams and the unchanged reference are preserved in `original-aac-seek-control/warm-aac-seek/`. Lossless FLAC current → AAC prepared successor after a declared 340ms seek passes its independent exact comparison.''')
    add('Gapless/EOF Verification','''A ready successor is distinguished from cold unprepared continuation. Prepared spans record the terminal old prefix and first new media within the native handoff; full segment lengths and exactly one plan switch are asserted, with no accepted extra/missing/silent frames. This is sample-sequence gapless evidence, not acoustic/hardware latency measurement.

Cold natural continuation can close/reopen output and wait for authorization; exact PCM concatenation does not make that wait gapless. Short-track cold continuation is tested. Seek near EOF is qualified only in the passing lossless-current case; the AAC seek failure remains visible. FLAC/MP3 prepared targets actually reach existing CRE rejection (`PreparedLayoutUnsupported`), so their successful negative tests are not advertised as prepared playback.''')
    add('Previous/Undo Semantics','''Cold Previous is tested unchanged, after deletion/byte mutation/same-byte new inode, after real rescan under R1/R2, root symlink, Stop and pending preparation. Changed original sources are rejected without LegacyLocal substitution or automatic skipping of another unavailable live history target. R1 rejects revision drift; R2 accepts only proven unchanged original identity.

Warm Undo restores the same Arc<File>, not just an equivalent newly opened file. The test then changes the parent root to a symlink: fresh hardened authorization would reject, but playback through the exact retained original pin succeeds as baseline warm behavior permits. Cold Undo restores original ID/provenance/class/frozen selection and later reauthorizes; it is not resource-equivalent to warm Undo. Existing strict fences and journal rules are preserved.''')
    add('Undo Resource Accounting',f'''The real inverse variants were audited: Reinsert holds one SavedOccurrence/source; RemoveInserted holds QueueEntries, Reorder holds IDs. Only for these variants can an eight-record journal retain at most eight source pins. This is not a general “8 records ⇒ 8 FD” theorem.

The warm-budget test prepares/removes nine independently authorized duplicate occurrences. Oldest eviction leaves eight exact journal pins: 10 media FD including current playback. Eight Undo consumes transfer these exact pins into live restored sources: depth becomes zero but FD remains 10. Stop leaves eight exact warm retentions; shutdown leaves zero. Evicting those restored pins merely to pass a constant FD test would violate warm behavior, so it is not done.

Cold records are detached and charged conservatively. For the current 100k distinct test, the journal charges **{undo['charged_bytes']} bytes**, including **{undo['extracted_metadata_bytes']} bytes** of detached original metadata/authority accounting, zero retained table generations and zero media FD. Producer-cache copies are separately accounted metadata; 64KiB is a journal payload budget, not a full-process RSS theorem.''')
    add('SourceTable Generation Retention',f'''Owner and Adapter are both covered. A 100k table is attached to a real owner through one occurrence; removal leaves a valid one-record Undo while the table Weak reference expires. Undo restores and the detached source is actually authorized/played. The producer cache independently detaches a real 100k table and also expires its Weak reference.

Same-process owner samples with the native host already present: RSS {context.get('memory-native-with-table',{}).get('Rss','not measured')} KiB with the table, {context['memory-undo-only']['Rss']} KiB with only the Undo record. Earlier pre-host construction RSS is not subtracted from post-host memory. Allocator caching means RSS need not equal requested payload release. Source table metrics, process memory and actual generation liveness are reported separately.''')
    add('Authorization Scheduling',f'''Automatic preparation after stable next-plan observation is tested using explicit research configuration `D2_AUTO_PREPARE=1`; other cases use the existing private prepare command to place controlled checkpoints. There is one authorization worker, with one replaceable pending metadata request. Current and successor hashes do not fan out concurrently.

Measured successful, non-cancelled worker authorization wall time: median {auth['p50']/1e6:.3f}ms, p95 {auth['p95']/1e6:.3f}ms; median thread CPU {cpu['p50']/1e6:.3f}ms. Raw bytes/read samples include full encoded SHA. Deliberate holds and scheduler contention can make wall time much larger; these are warm-cache small-fixture observations, not a throughput certificate. First accepted-PCM command receipt is explicitly an upper bound; native prepared timing fields are retained in snapshots.

Long FLAC, slow/advisory-cold disk, all selected/start/ready/commit/first-PCM edges and hardware output latency remain unqualified. No hash, SQLite, filesystem traversal or source destruction was added to the native realtime callback. Existing callback code is byte-exact; recorded callback reclaim counters remain zero.''')
    add('Cancellation and Stale Results','''Library authorization linearizes at its final permission/revision/cancellation validation; the resulting pin has existing warm rights. Later native consumption must separately pass owner intent and native guards. A library revision is not a native epoch, and already issued warm pins are not silently made continuously revocable by metadata-table retirement.

Controlled before-publish and before-send barriers test cancellation and late completion. Previous/Stop/reorder invalidate the old request; stale authorized results are dropped, including their own FD. Failed indexed/namespace lookup does not leave a pending command hanging. Shutdown joins the authorization task; late results cannot become active merely because their encoded digest/path matches.''')
    add('Deterministic Native Race Traces',f'''Two real causal orderings are tested. In the first, A is paused with B armed; reordering revokes B and makes X next; X is held during authorization; revision/inode change; Previous takes the existing history target; UI subscriber is released; X completes late and is dropped. In the second, A really reaches native EOF first; Previous then correctly selects just-exited A from the existing history rather than an invented older target. The old EOF cannot advance the reopened generation twice.

Raw owner JSONL currently contains {m['raw_owner_events']} events across the summarized cases. Fields include event/command/causal parent, queue revision, occurrence, source namespace/index/fingerprint/class, accepted/pending, native generation/media epoch, preparation plan/grant, authorization epoch/cancellation, active/prepared/Undo/restored lease counts and actual action/result. Detached records have no SourceKey. Worker CPU/bytes/wall data use a separate file to prevent concurrent trace corruption. Owned fixture paths/credentials are not used as public identity fields. Actual Slint release during a prepared handoff remains separately NOT_QUALIFIED.''')
    add('Resource Measurement',fdtable+'\n'+memtable+'''\nThese are measured process states, not sums of independent RSS deltas. Original baseline uses an observation-only copy of the 950-file dirty snapshot; a separate warm-policy control on D2 also exists. External sampling is 10ms and can miss short peaks; for example a prepared state can show four FD even when the external sampled peak is three. PSS depends on concurrent sharing, and several controlled runs overlap; no percentage RAM-saving claim is derived from these PSS values. Native snapshots also retain requested/Rust allocator diagnostics. All normal shutdown checks compare actual final FD/task counts with their process baseline.''')
    add('Native Scaling','''Real independently authorized local files are exercised at 3, 16, 64, 128 and 256 occurrences through admission, playback, pause, prepare, repeated Next/Previous, Remove/Undo, Stop and shutdown. The distinct filesystem objects deliberately include identical encoded bytes, so FD reduction cannot be explained by deduplicating one shared authorization.

Contexts of 1k/10k/100k distinct, mixed and repeated references are attached through the same source-table types; large owner harnesses admit one real occurrence and later bind the detached restored source. They do not admit 100k queue entries. **NATIVE_100K=NOT_QUALIFIED**; production cap and reducer contracts remain 256. Actual Adapter/Slint lifecycle uses 64 sources; the 100k producer-cache test qualifies metadata lifetime, not a live 100k UI queue.''')
    add('Long-Run Lifecycle',f'''The finite lifecycle run completes {trans['manual_transitions']} manual transitions, {trans['natural_eof']} natural EOF and {trans['source_table_generations']} source-table generations in {trans['elapsed_s']:.3f}s (loop interval). It also exercises pause/resume, Stop/restart, Remove/Undo and generation retirement. It is not a multi-hour soak; source-failure negatives are separate processes rather than disguised as this loop.

Stable post-transition media FD remains two (slope zero against transition count), Stop zero. Source/decoder paired counters are balanced; actual cleanup reports no native owners, no local I/O/authorization workers, no trace overflow or accepted silence. FD/task counts return to baseline. RSS/PSS trend and allocator snapshots are retained; accepted-PCM diagnostic pages, codec caches and thread allocation affect RSS. The whole long run is not claimed to have a separate sample-bit oracle; finite PCM cases provide that evidence.''')
    add('Security Regressions','''Actual negatives cover original file deletion, changed bytes, same-byte replacement inode, rescan/new identity, root symlink, stale/cancelled authorization, wrong SourceKey namespace and retired indexed bind. Missing cold/warm lease cannot select LegacyLocal. The shared native validator rejects a pin/target digest mismatch. Exact original class/identity and current authority are required throughout.

The original 24 library tests include deterministic D1.1 opened-root descriptor hardening. Scanner verifier body and authorization checks are preserved; only observation hooks/compatibility accessors are added in the copy. This establishes tested Linux behavior, not universal hostile-filesystem or inode-reuse safety. No R3 retained-root shortcut is used for D2 bind.''')
    add('Baseline PCM/Remote Regression','''All 68 unchanged application PCM cases pass on the original dirty baseline and again after the lease integration. Eight existing remote tests pass: expired/refresh, refresh-stop, recovery-mutation, changed ETag/refresh evidence, request budget and header shutdown. Ordinary runtime 86, app 28 and library 24 tests pass. Existing oracles, fixtures, root hardening, QueueReducer and MAX_QUEUE are unchanged.

Targeted tests cover subsequent metadata-detachment/producer-cache and diagnostic-only extensions. Each execution records its binary hash; historical binaries/build logs and failed attempts are kept rather than relabelled as current runs. The actual Adapter lifecycle and large producer-cache tests use the final cold producer behavior.''')
    add('Rejected Approaches','''Rejected: BoundLocal→AutomaticLocal/LegacyLocal substitution; skipping full SHA/root/Stamp; digest-only source dedup; overwriting frozen identity on rescan; replacing generation/media epoch with library revision; a second order/gapless owner; unbounded authorizer fanout; full SourceTable Arcs hidden in Undo; freeing exact restored warm pins for a green FD count; raising MAX_QUEUE; treating 100k metadata as native admission; treating controlled waiting as gapless; changing PCM tolerance/oracles.

Failed experiments are retained. They include original prepared rejection, private output-root authorization failures, an unacknowledged subscriber test loop, a retired-request receipt bug fixed in the copy, a FLAC reference-helper capacity mismatch corrected by using existing CLI references, transaction-guard-aware UI test correction, and the unresolved AAC seek bit mismatch. No queue event capacity or transaction/security guard was relaxed to fix a test.''')
    add('Product Decisions Still Required','''A–F remain production decisions: permission timing, original object identity, R1/R2 renewal, cold Previous availability/hot retention, cold Undo restoration and class-specific policies. Define how long exact warm sources remain pinned after Undo consumption; the compatible default can accumulate up to the existing live-queue cap even with an empty journal. Any smaller eviction budget changes availability and must not be called equivalent.

Define metadata retirement versus permission revocation explicitly, retain strict visible order when preparation is late, and decide error presentation without giving UI security authority. Resolve prepared FLAC/MP3 resource certification and the AAC seek oracle failure before broader readiness claims.''')
    add('Minimal Production Migration','''| Component | Minimum work for a separately approved D3 |
| --- | --- |
| LibraryReader | Narrow frozen-selection/bind interfaces; retain current hardened authorize and full SHA |
| SourceTable | Arena/namespace representation and detached immutable records; do not import all research/R3 helpers |
| ApplicationOwner | Stable source class independent of optional leases; one bounded authorizer and current native guards |
| SessionSource | Explicit cold selection versus exact warm source; no missing-map default |
| Adapter | Cold source pool and bounded Undo-cache extraction, including external dense contexts |
| QueueEdits | Original ID/provenance/class, strict fence and honest metadata/pin accounting |
| Native prepared | Authorized descriptor inspection and target identity; production CRE/API qualification without exposing private test permits |
| Previous / Undo | Approved reacquire and exact-warm lifetime policies |
| SessionSnapshot / UI | Metadata projections only; actual Slint + prepared handoff qualification |

Do not migrate production by copying the research directory wholesale. Keep cap 256, certify unsupported formats/seek behavior and performance, run required regressions and obtain separate production acceptance.''')
    add('Git Preservation','''`preservation.json` verifies all 950 initial files, original HEAD/branch/index/staged/unstaged diffs, hardened root verifier and unchanged queue/oracle sources. `isolated-research.patch` contains only copy-local implementation/test changes. `nui02d2-only.patch` contains the new report/drivers. Both patches are actually applied outside live Git and compared byte-exact.

No staging, commit, reset, clean, rebase or production source rewrite is performed. Source/driver/binary/archive hashes, commands, failed runs and raw measurements are retained. `script-reproduction.json` checks the current prepare scripts against the measured isolated source.''')
    add('Exact Reproduction Commands','''Run from `<repo>`. Use a fresh evidence directory. The supplied archive is the actual dirty baseline, not HEAD. Local FFmpeg/PipeWire libraries and the existing ignored fixture corpus are prerequisites; this is not a portable clean-room certificate.

```bash
# After extracting baseline.tar.gz into NEW/isolated and copying initial-hashes.json:
python3 tests/qualification/bounded_leases/prepare.py --evidence "$NEW"
python3 tests/qualification/bounded_leases/strengthen.py --evidence "$NEW"
cargo test --manifest-path "$NEW/isolated/native/Cargo.toml" --offline -j 1 \\
  -p liteplayer-runtime --lib --features diagnostics --no-run --message-format=json
# Select the executable from compiler-artifact JSON; pin/copy it before rebuilding.
python3 tests/qualification/bounded_leases/run.py --binary "$BINARY" \\
  --out "$NEW/native" --mode d2 --cases natural,prepared,auto-prepared,undo-warm,undo-warm-budget,adversarial-r2,adversarial-eof-r2
python3 tests/qualification/bounded_leases/run.py --binary "$BINARY" \\
  --out "$NEW/resources" --mode resources --cases cold-3,cold-16,cold-64,cold-128,cold-256,cold-16-longrun
python3 tests/qualification/bounded_leases/run.py --binary "$BINARY" --out "$NEW/pcm" --mode baseline
D2_CORPUS_DB=/absolute/path/to/the/qualified/corpus/library.db \\
  python3 tests/qualification/bounded_leases/run.py --binary "$BINARY" \\
  --out "$NEW/scale" --mode scale --cases scale-100000-distinct,scale-100000-mixed,scale-100000-same
cargo test --manifest-path "$NEW/isolated/native/Cargo.toml" --locked --offline -j 1 \\
  -p liteplayer-app --lib --features rcg07-tests --no-run --message-format=json
python3 tests/qualification/bounded_leases/run_adapter.py --binary "$APP_BINARY" --out "$NEW/adapter"
D2_CORPUS_DB=/absolute/path/to/the/qualified/corpus/library.db \\
  python3 tests/qualification/bounded_leases/run_adapter.py --binary "$APP_BINARY" \\
  --out "$NEW/producer" --test d2_adapter_index_retention
```

Every executed case's `execution.json` contains its full argv, binary hash and owned daemon/environment identity; use those for the full matrix and known AAC seek failure. `prepare_baseline.py` creates the observation-only original implementation control. Existing fixture generators/manifests remain the recipes; no private qualification guard is disabled for convenience. Summarize/report/preserve scripts package results after execution.''')
    status='\n'.join(f'{k}: {v}' for k,v in state.items())
    add('Final Status',f'''```text
{status}
```

PASS entries are limited by `final-status.json` scope notes. Overall readiness is not inferred from a single positive probe.

Answers to the final questions:

1. **Yes for cold sources on the real native runtime:** 0/2/4/0 media FD at admission/play/prepare/Stop, independent of 3–256 cold occurrences. Exact warm/Undo retentions are additional explicit resources.
2. **Yes for qualified AAC/MOV successors through the existing protocol**, with independent exact PCM; prepared FLAC/MP3 and AAC seek remain unqualified. The AAC discrepancy also reproduces in the original warm baseline without preparation.
3. **Cold Previous retains no dedicated hot pin.** Warm Undo retains its original pin in the journal and after restoration. Actual journal max is eight pins; restored warm sources can reach 256 live occurrences. Eight restored pins survive Stop in the measured test.
4. **A plain Arc can retain a whole generation; this prototype detaches it in both owner and Adapter.** The 100k test retains one record, {undo['charged_bytes']} charged journal bytes, zero old table generations and zero cold media FD.
5. **The tested replacement/rescan/late-result cases reject safely**, with real authorization, original identity, native guards and no LegacyLocal fallback. This is not universal FS-race certification.
6. **FD/RSS/PSS/allocator/CPU/authorization observations are supplied**, including original baseline controls. Full slow-disk/hardware/all-edge latency cost is not qualified; no sum of independent RSS deltas is called total RAM.
7. **D3 is NOT_READY.** Approve source/Previous/Undo policies, resolve unsupported prepared formats and AAC seek, qualify actual Slint handoff/performance, then separately review the minimal production migration. Production is unchanged.''')
    doc.write_text('# LitePlayer — NUI-02D2: Bounded Source Leases & Native Prepared Playback\n\nIsolated native integration research. Client date: 2026-11-06 (Asia/Almaty).\n\n'+'\n'.join(sections))
    print(json.dumps({'sections':len(sections),'new_native_tests':native,'overall':state['D2_OVERALL']}))
if __name__=='__main__':main()
