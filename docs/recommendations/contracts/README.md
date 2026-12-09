# REC-CONTRACTS-0 — local-first data contracts v1

Status: **FROZEN v1** after three adversarial review rounds and fixes. See the [freeze report](freeze-report.md) for scope, evidence and deferred integration gates. This package freezes historical evidence and rebuild semantics; it does not implement a recommender or begin passive collection.

## Authority and artifacts

The normative contracts are this directory plus the version-1 dataclasses in `core/recommendation_contracts.py`. [JSON Schema](schemas/contracts-v1.json) describes serialization shapes; cross-field and cross-record rules below are additional requirements. Regenerate it with `python scripts/export_rec_contract_schemas.py`. No schema dependency or runtime service is introduced. Unknown object fields round-trip; unsupported types, versions and enum values quarantine the original bytes in a deletable, policy-controlled partition. They cannot silently become known labels.

Production imports none of the new records yet. The certification oracles in `tests/rec_contract_reference.py` and `tests/test_rec_contract_events.py` exercise semantics without enabling collection. They are not a production event store, identity resolver, OutcomeBuilder or feature service. A later PASSIVE-REC-EVENTS-1 implementation must satisfy these contracts and add integration/RT/persistence verification. Existing recommendation widgets and legacy aggregates are not evidence of compliance and are not migrated by this phase.

## Four subphases

1. 0.1: [events](event-contract.md), [commands](user-command-contract.md), [time](time-contract.md), [attention](attention-contract.md), [outcomes](playback-outcome-contract.md).
2. 0.2: [observations](observation-contract.md), [dedup](listen-dedup-contract.md), [identity](identity-contract.md), [assertions](identity-assertions.md), [mutations](playlist-library-events.md).
3. 0.3: [erasure](privacy-erasure-contract.md), [policy](provider-policy-contract.md), [lineage](lineage-contract.md), [impressions](recommendation-impression-contract.md).
4. 0.4: [point-in-time features](point-in-time-feature-contract.md), three adversarial reviews, freeze certification.

## Frozen boundary

System/user facts → immutable-until-erasure raw records → versioned normalization → identity → derived listens/state → OutcomeBuilder(version) → `features(entity, as_of, context)`. Every derived row is replaceable and lineage-addressable. Append-only means ordinary writes never reinterpret old facts; it does not prohibit policy purge or user erasure.

Freeze event/time/causality/identity/assertion/observation/privacy/impression/replay semantics. Leave thresholds, dedup windows, weights, fatigue models, retrieval, scoring, embeddings, graph, exploration rate and recommendation UX changeable and versioned. Work grouping is optional. MVP is local-first, SQLite when recording starts, with no server, Kafka or cross-user pool.

## Safety and migration boundary

No queue changes, audio-engine authority changes, callback formatting, JSON, SQLite, network or logging. Existing Native facts must exit through an already approved RT-safe handoff, then be interpreted off the callback. If presentation measurement or cause is unavailable, record unknown, never invent it from elapsed time or legacy `play_count`.

Wire version starts at 1; no historical v0 is invented. Additive optional fields retain version 1 only if old readers remain semantically safe. New enum meanings, required fields, changed units or reinterpretation require a new version and reviewed pure upcaster preserving original bytes/provenance. Store migration is transactional, backed up and tested against actual prior fixtures. Unsupported records cannot enter learning. Imported unknown fields inherit the most restrictive originating payload policy.

## Validation

Run `python -m pytest -q tests/test_rec_contract_events.py tests/test_rec_contract_history.py`. The event suite includes serialization/unknown versions, UUID generation, at least 1,000 command/effect sequences and a multi-axis outcome truth table. The history suite covers imports, identity revisions, lineage, purge/erasure and future leakage. Review packets deliberately separate events, history and privacy/replay; findings and retests are recorded, not claimed from test counts alone.
