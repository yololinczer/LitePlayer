# Derived lineage and training manifests v1

Every derived artifact has stable artifact ID/kind, exact input refs, provider/data partition membership, policy versions, feature builder, resolver, identity mapping and outcome builder versions, build timestamp and immutable input-membership manifest ref. Every referenced manifest is itself personal, removable and lineage-addressable. Opaque hashes alone do not prove reproducibility after their inputs are gone.

Maintain reverse dependencies from inputs/partitions/policy versions through derived listens, outcomes, identity results, features, recommendation snapshots and trained models. Transitive invalidation must include mixed-source descendants. Cyclic lineage is invalid; absent dependencies cause conservative quarantine. A coarse partition manifest is acceptable for conservative invalidation; exact revision/membership is required for a claim of reproducible training/replay.

No derived table is sole source of truth. Rebuild requires still-allowed raw facts, identity/assertion revisions, policy sources and pinned code/config versions. Derived labels must not depend on an unavailable private cache. A rebuild that lacks inputs reports incomplete/unavailable and cannot fabricate past state. Content digests are optional integrity checks and remain erasable if linkable to personal history.

A future `TrainingManifest` names model, lineage, exact training_data_partitions and membership manifest, policy versions, feature code, resolver, identity mapping, outcome builder and training timestamp. Include any random seeds/configuration and source snapshot versions necessary to reproduce the model in its referenced manifest. Dataset partition names alone are insufficient.

A policy change or erasure immediately blocks affected serving artifacts before rebuild. Learned models may require retraining; no machine-unlearning guarantee is made. Quarantine/remove affected model + training manifest as required while retaining only permissible operational proof of completion. Deleting raw rows without model invalidation violates this contract.
