# Identity and revision contract v1

Separate representation identity, recording/production family, and optional work/composition relations. E1 links equivalent audio/representation families (provider/codec/region copies); E2 relates recording/production variants such as remaster, radio edit, mono/stereo; E3 relates compositions, covers, live, remix/derivative works. These are typed relations with evidence, not unconditional equivalence unions. Future ontology may evolve; Work-first recommendation identity is not frozen.

Live, remix, remaster, radio_edit, acoustic, instrumental, sped_up, slowed, cover, explicit and clean may be typed attributes/relations. Explicit/clean may be release/representation level according to source semantics. Preserve different performances as recommendation objects. ISRC/fingerprints/MBIDs are evidence, not infallible identities.

## Stable anchors and IDs

Internal entities have UUIDs never reused, including retired/merged entities. Provider representation anchors and local content/fingerprint anchors outlive mutable titles, URLs and filesystem paths. Path is a location, not permanent file identity. If no fingerprint is available, record provisional local UUID + uncertainty rather than claim path equality.

Resolution produces `(anchor, entity UUID, resolver_version, identity_mapping_version, effective_time, known_time/receipt revision, evidence)`. Raw records retain anchors and original permitted snapshots. A later correction does not rewrite a year's playback events.

`IdentityRevision` records assign/merge/split/redirect/retire, exact affected representation refs, source/target entity IDs, evidence refs, version pair, effective time and superseded revision. Each affected anchor has exactly one `IdentityAssignment(representation_ref, entity_id)`; null entity explicitly leaves it unresolved. `IdentityRedirect(source_entity_id, target_entity_id)` updates state per source; null clears a prior redirect. Assignments and redirect updates commit atomically under one revision ID, and replay folds them without consulting current tables. Redirect cycles across the folded state are rejected; target/source lists alone are never interpreted as positional assignment. Its envelope supplies local knowledge availability. A merge redirects old entity IDs to the survivor in that revision; cycles are invalid. A split appends explicit anchor reassignment and retires/supersedes the previous redirect where necessary. No single mutable `merged_into` pointer is the sole historical source. Unassignable old observations remain unresolved, not arbitrarily allocated to a child.

Historical replay uses only revisions known at T; latest-identity replay explicitly applies current allowed mappings to past anchors. Both retain historical play/like/playlist availability fences. Provider disappearance changes representation availability, not recording identity, and does not collapse unrelated objects.

## Resolver precedence and conflicts

Active user assertions > strong external identity > fingerprint/ISRC/MBID evidence > fuzzy matcher. Negative user constraints block union transitively: merging A–B and B–C cannot violate user A != C. Conflicting user assertions require an explicit user resolution/retraction; resolver confidence cannot pick a winner. See [assertion contract](identity-assertions.md). Every result lists active assertion inputs, including blocked/uncertain resolutions. Rebuilds use pinned versioned inputs with current permission overlays.
