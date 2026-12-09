# Adversarial review 3 — privacy, lineage and replay

Date: 2026-10-26. Reviewer: independent read-only agent `/root/review_privacy`. Packet: envelope/payload, policy/erasure, lineage/manifests, impression and feature contracts, relevant codec/records, history oracle. Objective: find undeletable personal data, nonreproducible training, future leakage or invalid propensity.

## Findings and fixes

| Finding | Counterexample | Resolution / regression |
|---|---|---|
| Identity ignored receipt boundary | Append backdated m2 after saved revision; old A count changed | Shared durable receipt fence and separate knowledge cutoff; historical/late-identity tests |
| Erasure left identity snapshots | Private fingerprint remained in mapping revision/version | Personal identity revisions/assertions/retractions included in erasure; explicit catalog data survives only by declaration; erasure test |
| Identity-only descendants survived erase | Feature depended only on mapping version, no play IDs | Seed lineage with removed mapping/assertion IDs before deleting; transitive feature/aggregate/model regression; model quarantined |
| Provider purge missed untagged descendants | Artifact parent=provider observation but no repeated provider tag | Seed traversal from discovered raw IDs as well as policy/partition dependencies; untagged+mixed descendants regression |
| Default purge retained personal bodies | Entire fact/canonical JSON retained by default | Default remove; retention requires explicit persistence basis; retention/default-removal tests |
| Attribution guard missing | Candidate/position/support/context/probability disagreed with slate | `validate_impression_attribution`, dangling→unattributed, wrong joins reject, repeated selection immutable; cross-record adversarial tests |

Independent retest repeated original probes after fixes and reran both suites. Negative counters/private scope/unknown measurement checks from round 1 also passed. Reviewer reported **no remaining freeze blocker** in the reviewed privacy/replay scope. The final frozen tree's test totals are recorded in [freeze report](freeze-report.md), since later history regressions add cases beyond the initial retest.

## Explicit production gates

The review does not certify a live store. Before collection, implement durable receipts/migrations, reviewed policy authorities and conditions, complete exact manifests/reverse dependencies, access denial before cleanup, missing-lineage quarantine, constrained-sampling probability reconstruction, reliable visibility evidence, transactional deletion including journals/backups/replicas, reimport revocation and model quarantine/retraining. Contract records and test oracles do not substitute for those mechanisms.

Data needed for exact replay may intentionally disappear under erasure/policy purge; report unavailable. A pinned old policy cannot authorize access. Deleting raw rows does not unlearn a model. No provider permission or legal basis is invented by this phase.
