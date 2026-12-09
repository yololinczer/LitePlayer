# Provider policy contract v1

`ProviderPolicy` records provider, provider_policy_version, effective_at_utc, known_at_utc, authority reference, conditions and independent may_persist / may_use_for_personalization / may_use_for_training / may_use_cross_user / may_export / may_sync_cloud permissions.

Each permission is `allow`, `deny`, `conditional` or `unknown`. Unknown and unresolved conditions fail closed for that purpose. These are architectural states, not assertions about current provider terms. This phase does not fetch legal terms or invent allowances for any provider. Future adapters must attach reviewed authority/effective scope and enforce per-field/dataset/account/region conditions where relevant.

Personalization permission does not imply training, cross-user, export or cloud permission. Policy is evaluated before ingestion persistence and again at derivation/use/export. Denied persistence cannot be bypassed by writing the full response to a debug log or quarantine. A policy unknown record may retain only independently allowed minimal security/diagnostic evidence, not the restricted source bytes by default.

Policy versions are immutable and linked to derived artifacts. Effective time and local availability are separate. Late discovery of a restriction invokes current access denial/purge even during historical replay; historical policy snapshots serve reproducibility metadata, not authorization. Conditional data requires its exact conditions/inputs in lineage; an unresolvable policy version blocks use. The stricter applicable combination governs mixed-source artifacts.

Provider partition IDs and exact lineage membership must allow discovering restricted payload and all transitive descendants. Future revocation includes model quarantine/retrain and sync/export denial where required. A saved model policy_version alone cannot replace the training-data manifest.
