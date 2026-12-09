# Adversarial review 2 — identity and history

Date: 2026-10-26. Reviewer: independent read-only agent `/root/review_history`. Packet: observations, dedup, identity, assertions, library/playlist/time contracts, relevant wire records and history oracle. Objective: create unrecoverable historical ambiguity.

## Findings and fixes

| Finding | Counterexample | Resolution / regression |
|---|---|---|
| Split assignment ambiguous | `(x,y), A→(B,C)` could mean either child assignment | Typed per-anchor `IdentityAssignment`, explicit null/unresolved, typed `IdentityRedirect` clearing and atomic revision; `test_split_wire_preserves_explicit_assignment_and_redirect_clear` |
| Playlist resolution unencodable | Two parents could not fit singular parent field | Plural parents, explicit PLAYLIST_RESOLVED, full ordered PlaylistItem occurrence list; `test_playlist_resolution_wire_has_all_parents_and_ordered_occurrences` |
| Availability fence bypassed | Late backdated mapping changed a saved replay | Shared receipt sequence for facts, observations, identity and assertions; mandatory high-water mark; separate cutoff/effective time; `test_historical_identity_revision_obeys_saved_receipt_high_water_mark` and cutoff tests |
| Assertions only checked at future publish | New different-recording left an existing merged mapping active | Resolve checks active constraints; same/different transitive conflict and precise scoped retraction; `test_new_user_different_assertion_blocks_already_merged_identity_until_split`, transitivity/retraction tests |
| ID-less/account imports lost history | Equal records collapsed silently, account-local event IDs collided, enrichment multiplied plays | Explicit account namespace; removable enrichment outside fact hash; multiplicity ambiguity with own receipt; namespace/ambiguity/enrichment tests |
| Wall time manufactured order | Offline add at 10 and remove at 11 treated as ordered | Causal parent DAG, distinct item occurrences, move/remove/delete/recreate; offline-branch and duplicate-occurrence tests |
| Origin claims too trusting | Arbitrary equal origin strings forced a merge | Require trusted namespaced origin evidence; untrusted/foreign-origin tests |
| Dedup and features disconnected | Three observations could inflate probe counts | End-to-end three-source listen→one feature play, true replay→two; saved receipt replay and permission overlay |
| Unknown time/add target/retraction shape | Missing reconstruction inputs accepted | Namespaced unknown provider semantics remain ineligible; add requires representation; retraction requires precise target |

A second independent retest found four further oracle contradictions: final same-recording component normalization could bypass a negative assertion, per-subject mapping selection could select another subject's snapshot, per-occurrence branch checks could manufacture coexistence of sibling additions, and move could resurrect a removed item. Fixes require vetoing final effective components, filtering personal revisions by owner, evaluating the whole playlist revision before entity projection and refusing moves of absent occurrences. Dedicated regressions accompany these fixes; final retest disposition is in the freeze report.

A parent self-review additionally found graph traversal could consult an unavailable intermediate parent; the oracle now must fence ancestor traversal with the same point-in-time availability predicate. The regression checks before/after receipt and backwards wall-clock order. PRIVATE native observations must also exclude normal-looking provider echoes in the same underlying listen.

## Retest disposition

Final independent revalidation: **PASS**, 1,579 tests. The reviewer directly repeated all four final counterexamples and the earlier receipt/import probes; no remaining freeze blocker was found in the reviewed scope. See the freeze report for the final combined regression run. Raw history remains immutable until authorized deletion; uncertain ID-less multiplicity, ambiguous origin/time, unresolved branches and unassignable split observations are preserved as uncertain rather than forced into fake historical precision.

The oracle is deliberately conservative, uses one replica-local integer fixture clock and symbolic identity names, and is not a full resolver/importer/playlist service. Foreign receipt transport, full multi-replica persistence and production mapping-manifest folding remain implementation acceptance gates, with unambiguous wire structures frozen here.
