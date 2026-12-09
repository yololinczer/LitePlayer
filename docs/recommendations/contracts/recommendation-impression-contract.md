# Recommendation request, slate and impression v1

This is a future attribution contract; no recommendation surface is built. Request records request ID, surface, objective, removable context ref, model/policy versions and FeatureContext. A slate records request/slate IDs, candidate set, eligible support, final ordered positions, deterministic/randomized mode and support definition. All candidate identities are removable local anchors; score/reason/attribution can also be personal data.

Generated, rendered, visible and interacted are distinct exposure states. Store only states actually observed. Later exposure observations append the same impression ID with new event IDs; never overwrite the prior fact. Visibility requires reliable UI evidence; rendering or generation cannot fabricate it. No generated-but-unshown or ignored item becomes a strong negative. An impression's position is zero-based and tied to one slate revision. Every slate revision has a distinct immutable slate ID. Repeated observations of one impression retain candidate, request, slate, position, probability, support and feature context; only exposure evidence and its event envelope change.

Impression holds candidate source, reason code, position, scorer/policy versions, optional score, required propensity, explicit probability semantics/support definition, feature context and optional feature snapshot. PlaybackStarted links impression ID; commands/context can link selection where applicable. Referential validation must verify request/slate/candidate/position consistency; dangling references remain unattributed until available.

## Propensity

Deterministic selection uses 1.0 **conditional on the explicitly defined deterministic support**, not probability of exposure among every track. This provides no meaningful OPE guarantee. Do not assign 1.0 to excluded or unshown candidates as though sampled exposure occurred.

Randomized selections preserve eligible support and final probability after all filters, without-replacement rules, dedup, reordering and constraints, or enough versioned policy/seed/constraint state to reconstruct that probability mathematically. `propensity_semantics` distinguishes final item-at-position marginal from joint-slate probability; these are not interchangeable. Selected probability must be in `(0,1]`. A generated selection probability is not viewport-visibility probability. Missing/incomplete support makes that observation ineligible for propensity-based evaluation.

No random exploration is required now. Unknown or unlogged selection constraints cannot be repaired by calling an earlier candidate-sampling probability the final propensity. Cross-record checks require selected candidates/positions to lie in eligible support and deterministic probabilities to match mode.

FeatureContext pins feature/resolver/mapping/outcome/policy versions, identity mode, knowledge replica/revision and cutoff/as_of. Either store features-at-show or exact permitted input versions/membership sufficient to reproduce them. A hash without inputs is insufficient. Purge/erasure may intentionally remove reproducibility; mark snapshots unavailable and invalidate dependent evaluation.

The pure `validate_impression_attribution` guard validates available request/slate/position/support/context joins, deterministic vs randomized semantics and immutable repeated exposure selection. Missing references return unattributed; contradictory references raise a conflict. Mathematical probability reconstruction and reliable visibility observation remain future integration gates.
