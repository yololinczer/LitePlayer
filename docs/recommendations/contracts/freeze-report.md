# REC-CONTRACTS-0 — freeze certification

Date: 2026-10-26 (Asia/Almaty). Contract/wire version: **1**.

**REC-CONTRACTS-0 COMPLETE — RECOMMENDATION EVENT, CAUSALITY, IDENTITY, PRIVACY AND REPLAY CONTRACTS FROZEN**

This verdict is a **data-contract freeze**, not certification of an event collector, persistent store, production identity resolver, feature service, provider-policy implementation or recommender. Those systems are deliberately not introduced here. Three adversarial review rounds found concrete defects; all reported freeze blockers were fixed and independently revalidated before this verdict.

## Delivered

- All 20 requested Markdown documents, including the three review reports and this certification.
- 29 immutable dataclass wire shapes in `core/recommendation_contracts.py`, stdlib JSON codec, UUIDv7 generator, necessary causal-proof predicate and request/slate/impression attribution guard.
- Versioned [machine-readable JSON Schema](schemas/contracts-v1.json), generated with the stdlib exporter `scripts/export_rec_contract_schemas.py`. It describes wire shape; normative value/cross-record rules also apply. It introduces no new dependency or schema framework.
- Test-only certification builder/truth table plus history/dedup/identity/privacy/shared-feature oracle. These are not imported into application behavior.
- [Reproducible validation summary](validation-results.json) with commands, test totals and source/schema digests.

Existing application changes present before this work were preserved. No existing source file, playback/queue behavior, AE3 authority, recommendation UI, model, package dependency or RT callback was changed. The entire task's implementation is additive in the new module, exporter, tests and this directory.

## Review dispositions

| Round | Independent reviewer | Final disposition |
|---|---|---|
| 1 — events/labels | `/root/review_privacy`, read-only reviewer, not event author | PASS after counter, scope, measurement, volume provenance and explicit-preference causality fixes |
| 2 — identity/history | `/root/review_history`, read-only reviewer, not oracle author | PASS after explicit split/resolution encoding, receipt fences, assertions, namespace/ambiguity, whole-playlist branch and move fixes |
| 3 — privacy/replay | `/root/review_privacy`, separate scoped round | PASS after personal identity erasure/descendant invalidation, raw-ID provider lineage, fail-closed purge and impression joins |

Round 1 and round 3 used the same independent reviewer with different packets; these are three adversarial rounds, not a claim of three distinct reviewers. Implementation author for the history oracle was `/root/contract_reference`; the parent authored schemas/events/docs. See [round 1](adversarial-review-1.md), [round 2](adversarial-review-2.md), [round 3](adversarial-review-3.md) for findings and counterexamples.

Both reviewers independently reran **1,579 contract tests** and directly repeated their original counterexamples against the final implementation. No remaining blocker was found in their reviewed scope.

## Freeze gate matrix

| Frozen requirement | Evidence / disposition |
|---|---|
| Raw facts vs derived interpretations | Typed raw records, separate Outcome/DerivedListen/Lineage, versioned test-only builders; no raw dislike inference |
| User skip requires causality | Exact command/type/user-origin/target/execution-device/effect proof; 1,000 generated sequences; unmatched/delayed/superseded/wrong-instance cases |
| Technical failure cannot become a taste negative | Technical truth-table cases, full-stream contamination, global/server/output loss, gap/reset/regression tests |
| Missing end and unknown presentation | CENSORED/UNATTRIBUTED; nullable measurement and explicit basis; no elapsed-wall approximation |
| Time/import semantics | Original provider time/semantics retained; unknown namespaced semantics ineligible; trusted receipt high-water fences backdated imports |
| Historically representable library/playlist | Committed mutations, distinct item occurrences, multiple parents, complete explicit resolution; uncertain snapshot cannot fabricate earlier state |
| Observation is not Listen | Three-source end-to-end probe yields one listen; true replay yields two; aggregates never become fake plays |
| Idempotent import | Source/account namespace + versioned content identity, conflicts reject, mutable enrichment separated, ID-less multiplicity remains explicit uncertainty |
| Identity merge/split rebuildable | Stable anchors, explicit assignments/null unresolved, redirect updates/clears, versioned immutable history and effective/knowledge times |
| Assertions survive resolver evolution | Active same/different components, final negative veto, precise retractions, subject scope and saved receipt regression |
| Provider disappearance/local-file move | Anchor retained independently of mutable path/metadata/availability; permitted history can rebuild without provider lookup |
| Provider purge differs from user erase | Independent payload purge with explicit retention basis; full personal facts/identity/receipts/idempotency data removed under erasure |
| Restricted metadata removable | Provider payload/partitions plus most-restrictive treatment of unknown extensions; no undeletable personal envelope |
| Lineage discovers affected derivations | Raw and identity/assertion dependency seeds, transitive mixed-source invalidation; models quarantined, no claimed unlearning |
| Impression attribution/propensity | Request/slate/position/support/context joins, immutable repeated selection, explicit probability unit/mode; no fabricated visibility |
| Learning scope and retrospective exclusion | Non-NORMAL facts excluded, private native/provider echo cannot reenter learning, current time-range exclusions override old replay |
| One point-in-time feature contract | One shared oracle path; occurrence/effective + known-at + replica HWM fences plays/likes/playlist/identity; explicit latest-identity exception only |
| Multi-device future-safe identity/order | UUIDv7 uniqueness and clock rollback, device/epoch/sequence provenance, causal DAG branches remain uncertain under skew; no synchronized-clock requirement |

All hard-stop conditions in the request are resolved **at the contract boundary**. Incomplete real-world evidence remains unknown/uncertain; the freeze does not promise to reconstruct facts never observed or data correctly removed for privacy.

## Validation

Final parent run: **3,936 tests passed in 12.69s**, comprising **1,579 new contract tests** and **2,357 nearby existing regression cases**. The event suite contains the deterministic **1,440-row** multi-axis truth table and **1,000 seeded command/playback sequences** (the latter run inside one test), plus wire/measurement/preference/impression cases. The history suite has **64 cases**. UUID generation checks 10,000 IDs including version/variant and explicit clock rollback. Serialization covers every one of the 29 wire shapes, nested unknown object fields, unknown versions/types/enums and duplicate-key rejection.

Ruff check and formatting check: **PASS for all five new Python files**. Schema exporter output is compared to the checked-in schema by the test suite. Existing regression scope: canonical/mapping identity, provider trust/capabilities, search contracts, playback observation, server loss and output routing. A full application suite, audio soak or Native build was not run; this additive, unconnected contract package does not change those implementations.

## Intentionally unfrozen and deferred

Thresholds, weights, negative strength, fatigue/cooldown models, dedup windows, ontology expansion, candidate generators, retrieval/scoring, audio embeddings, graph structure, exploration rate and UX remain replaceable/versioned. No Smart Queue, Session Radio, Rediscover ranking, Home recommendations, model training, pooled ML, server dependency or collection activation is part of this change.

`PASSIVE-REC-EVENTS-1` is the next recommendation-data phase only when authorized. Before recording, it must implement the acceptance gates already specified: durable replica receipts and transactional migrations; safe bounded off-RT publication with explicit gaps; real Native presentation/cause provenance; reviewed per-purpose provider authorities/conditions; complete manifests/reverse dependencies and missing-lineage quarantine; physical deletion across SQLite journals/backups/known replicas plus reimport revocation; model blocking/retraining where applicable. Probability reconstruction and actual visibility observation are gates when recommendation serving is later built. Passing an oracle is not evidence those integrations exist.

Then continue the main roadmap: AE3.3-B1 → AE3 closure → AE4 → later recommendation phases. Real recommendation behavior starts at its planned roadmap phase.
