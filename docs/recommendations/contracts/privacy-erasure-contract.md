# Privacy and erasure contract v1

Append-only is the ordinary update rule, never a claim that personal data is undeletable. Opaque IDs, timestamps, duration, fingerprints, hashes and membership manifests can all be personal. The minimal envelope, body, provider payload, unknown extensions, receipt, quarantine, logs, indices, outbox, cache, derived tables and model manifest are inside the deletion boundary.

## A. Provider-policy purge

1. Resolve provider partition membership and transitive lineage, including mixed-source artifacts and policy-version dependencies.
2. Atomically deny affected artifacts/payload access; stop export, sync, learning and serving from them before asynchronous cleanup.
3. Remove restricted provider payload, snapshots, identifiers and extensions; remove/restrict provider-derived aggregates and references as required. The user's independent native envelope/body survives only with an explicit valid policy basis. It is not retained by default because it is called an envelope.
4. Invalidate dependent outcomes, listens, features, snapshots, indices and caches; rebuild only from still-allowed independent facts. Quarantine affected learned models pending compliant retraining/removal. Deleting training rows is not unlearning.
5. Verify no dangling provider-sensitive copies remain. If lineage is incomplete, conservatively quarantine the whole potentially affected artifact/partition.

A new provider policy can invalidate earlier permissions; pinning an old policy never authorizes current prohibited access. Provider disappearance can retire availability while preserving permitted independent identity/history; it is not automatically full user erasure.

## B. User erasure

History-range or full-history deletion physically removes matching personal events, observations, payloads, receipts, idempotency material revealing history, assertions where in scope, and all dependent personal derived artifacts/manifests. Rebuild unaffected derived state from surviving allowed facts. A tombstone containing track/time/duration is forbidden. Erasure completion is reported only after active stores/caches/exports under application control are cleared and affected models are quarantined or replaced.

For later SQLite storage, account for WAL, journal, free pages, backups and replicas: stop access first, checkpoint/compact securely where applicable, erase encrypted partitions/keys if supported, expire/remove controlled backups, propagate erasure to known replicas and record acknowledgements. Do not promise physical deletion on uncontrolled external exports. For offline replicas, persist a minimal opaque revocation token if necessary to prevent resurrection; treat it as personal security metadata under separate access/retention, never as anonymous listening history. Reimport/sync must apply revocations before accepting facts. If policy requires zero residual tokens, full partition/key rotation and reauthentication replace event-level retention. Exact mechanism is a later store gate; collection cannot launch without it.

## Learning exclusion is different

NORMAL, PRIVATE, GUEST and DO_NOT_LEARN are explicit scopes. Non-NORMAL events cannot feed taste learning; retaining them at all requires the user's storage/privacy setting. A `LearningExclusion` names event IDs or half-open UTC range `[from, until)` with optional devices. Current exclusions override every replay mode, even when issued after replay T. They invalidate affected derived state without rewriting unrelated raw history. Exclusion is not erasure and the UI must not claim otherwise.

Crypto-shredding by provider/user key partition is compatible and evaluated as an option, not implemented here. Shared keys or mixed partitions cannot claim targeted erasure. Cross-user learning remains disabled; any future pooling needs explicit opt-in, separate privacy terms, enforced provider permissions and no raw provider payload by default.
