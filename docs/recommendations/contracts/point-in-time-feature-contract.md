# Point-in-time feature and replay contract v1

Freeze one semantic entry point: `features(entity, as_of=UTC, context=FeatureContext)`. Live requests and offline replay call the same builder implementation with explicit versioned context. Serving may cache its result but cannot maintain a separate subtly different online definition. This phase supplies a test-only common-path oracle, not production features.

## Bitemporal inclusion

A fact is historically eligible only if its occurrence/effective time is at or before as_of, it was locally available by knowledge_cutoff, and its receipt belongs to the declared replica high-water mark. FeatureContext requires replica + revision; never infer availability from source time. Unknown timestamps, uncertain mutation times or ambiguous revision order are excluded from exact historical features (or exposed separately as unknown). Current playlist/library tables cannot substitute for folds of retained mutations.

Historical examples: future play/like/addition excluded; old provider play imported tomorrow excluded from yesterday; a current playlist snapshot is not proof of old membership. An imported end-time scrobble cannot masquerade as a known start. Corrections and retractions are facts with their own availability, not in-place historical edits.

## Identity mode

`identity_as_known_at_T`: only identity/assertion revisions available by the same cutoff/high-water mark and effective at T may resolve anchors. Future merge/split is invisible.

`latest_identity_applied_to_past`: explicitly apply latest permitted resolver/assertions to historical anchors. This exception affects **identity only**. It does not allow future plays, likes, imported observations or playlist changes. Results record that reinterpretation and cannot be compared as though historical identity was used. Other present-day reinterpretation experiments require a separately named context/version and are not ordinary point-in-time replay.

## Permission overlay

Both modes enforce current provider permissions, user erasure and retrospective exclusions before reading features. Pinned historical policies cannot restore erased/forbidden data. If necessary inputs were removed, exact replay is unavailable rather than reconstructed from a forbidden cache or current state. Feature contexts contain policy mode `current_permissions` only.

All output includes builder/version context and lineage/input manifest; snapshots also capture knowledge boundaries. Counter-based listened time, outcomes, dedup clusters and resolver outputs must be available/versioned as of the request, or recomputed using only allowed historical inputs with that version. A later derived correction cannot leak future evidence into historical features.

## Certification and implementation gates

The shared oracle is exercised for future plays, likes, playlist edits, late imports, identity corrections, current exclusions, skewed receipt clocks and purge/erasure invalidation. Its simple counts are probes, not recommendation features frozen for production. A production implementation must preserve the same inclusion API and pass these cases with its actual persistent receipts, revisions, transactional migrations, gaps and model manifests. No integration compliance is asserted by this contract-only phase.
