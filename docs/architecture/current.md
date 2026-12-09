# Current production architecture — AE2.20 + STAB2

This is the current authority. Earlier AE2.x phase documents describe historical
scope; sealed certification reports remain evidence for their exact build.

## Routing and ownership

`MainWindow → PlaybackOrchestrator → preparation → AudioEngine → Native / Legacy`.
The pure source resolver ranks attached provider identities; it does not choose
an audio backend. Automatic routes certified local/HTTP AAC-LC stereo M4A/MP4
44.1/48 kHz to Native after eligibility checks. Other media remains on VLC/Qt.
Quality selection, supported codecs and fallback commitment are unchanged.
The certified environment is Fedora 44 x86_64, CPython 3.14, FFmpeg 8.1.3 and
PipeWire 1.6.9. The wheel has a cp311-abi3 native extension, not a pure-Python tag;
that build floor does not certify other runtime/platform combinations.

Python owns product intent, queue and provider preparation. Rust control owns
session/output lifecycle; liteplayer-media owns playback FFmpeg/ByteSource work;
HTTP transport has its bounded worker. Independent metadata inspection may run
on the existing preparation worker, outside GUI/GIL. A single lazy native host
is reused across tracks and Native↔Legacy. Final explicit shutdown joins and
destroys it once; later creation is typed-rejected. Destructors are a fallback,
not the application shutdown contract.

## Recording and comparison authority

CanonicalTrack is an immutable UUID entity snapshot with multiple exact provider
identities. It is not a queue row, backend, signed URL or playback generation.
RecordingVariantEvidence keeps explicit status as KNOWN_TRUE / KNOWN_FALSE /
UNKNOWN with provider/user provenance. Missing/null/malformed provider facts are
UNKNOWN. Live/remaster/edit/cover/speed and other supported title qualifiers keep
the existing separate heuristic version profile; a title label is never promoted
to a provider-declared fact. Known explicit/clean conflicts prevent AUTO_MAP even
when an exact identity proof makes the diagnostic result EXACT with an anomaly.

CanonicalMappingService.prepare_comparison publishes ordered candidate evidence
and captures source identity, target UUID, metadata fingerprints/revisions and
pipeline revision. The immutable inputs may be matched asynchronously. New
candidate facts must be published through observe_candidate **before** starting
comparisons; old worker completion calls apply, never re-observes stale input.
The attachment transaction validates the bound authority again. Wrong-pair,
unbound or obsolete grants raise MatchAuthorityError. Existing owner/conflict/
user-rejection decisions grant no new authority; duplicate Apply is harmless.
Explicit user approval remains independent of heuristic thresholds. This API is
an opt-in foundation; production does not start automatic matching/discovery.

## Durable product identity

Queue schema 2 separates queue_entry_id (UUID per occurrence), nullable
canonical_id, original_source_identity, selected_source_identity and metadata
ownership. Reorder and resolution preserve row identity; duplicate occurrences
have distinct row UUIDs. Selected source is descriptive stable identity, never
restored transport authority. Displayed logical metadata belongs to the original
selection/canonical snapshot; a transport candidate cannot replace its entity or
labels. The live orchestration controller owns the actually accepted source.

Schema 1 queues migrate conservatively: generate row UUIDs, retain valid source
intent/traversal, leave unknown canonical association null. No fuzzy population
or merge. Collections add nullable canonical association and explicit identity
metadata; new writes may associate an exact uniquely attached provider key.
Local library association has an explicit UUID API and survives scanner updates.
Migration does not infer musical identity from title/artist.

StablePersistentSource allowlists local paths, provider identities and search
intent. Generic HTTP is volatile without an explicit stable-direct assertion;
asserted direct URLs must be credential/query/fragment-free. No URL-parameter
blacklist is treated as proof of stability. Unresolved rows retain metadata and
an opaque non-playable key, requiring fresh source input/resolution. Serializer,
collection writes and recovery copies exclude unknown fields, headers and
unasserted transport URLs. Migration sanitizes logical records/backups; this is
not a claim of forensic erasure of SQLite pages or unrelated old user backups.
Play statistics apply the same redaction to new and historical transport keys.
Statistics are derived metadata, not stable-direct replay authority: unresolved
recommendations keep labels/counts but have no URL or title-search fallback.

## Snapshot facts

Rust Snapshot retains physical observations tagged by facts_generation and
facts_current. They can belong to a retiring source during logical replacement.
The Python policy projection masks foreign-generation source capabilities,
revisions and session counters; observed_* fields retain tagged diagnostics.
process_sessions/process_outputs/process_ended_count/process_volume_applications
are explicitly cumulative for this runtime. Output counters belong to an output
epoch; refresh/HTTP/rebuffer facts belong to their physical source session.
Closed summaries are tagged historical facts, not permission to start/seek.
Do not sum retiring cumulative values under a new generation.

## GUI secondary work

Album rows materialize in bounded timed batches with one cancellable timer;
Play All/order/interactions remain backed by the full album data. Queue mutations,
revision checks and model notifications remain synchronous. One coalesced pending
turn performs secondary availability/presentation/prefetch and persistence work.
Orderly shutdown stops pending timers and explicitly saves the latest queue.
This is mechanism correction, not a visual redesign or new playback feature.

Source Shift, gapless, prepared handoff and codec/provider expansion remain future
features. See tests/artifacts/stability/stab2-debt-closure for this phase's gates;
completion/readiness must be taken from its final validation, not this document.
