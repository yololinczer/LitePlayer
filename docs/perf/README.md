# PERF0 evidence index

Current decision: **D — INCONCLUSIVE / PARTIAL — STOP**. This directory contains
an audit and pending-phase ledgers, not completed competitive certification.

| Artifact | Location |
|---|---|
| Certification and complete coverage ledger | docs/perf/perf0-certification.md |
| Frozen benchmark definitions | docs/perf/perf0-benchmark-contract.md |
| Static repository audit | docs/perf/perf0-repository-audit.md |
| Human-readable machine fingerprint | docs/perf/perf0-environment.md |
| Generated report / run index | docs/perf/perf0-report.md |
| LitePlayer baseline (incomplete) | docs/perf/perf0-liteplayer-baseline.md |
| Competitor baseline (pending) | docs/perf/perf0-competitor-baseline.md |
| Gap analysis (pending; measurement blockers) | docs/perf/perf0-gap-analysis.md |
| Product budget (NOT FROZEN) | docs/perf/performance-budget-v1.md |
| Native Windows pass | docs/perf/PERF0-WINDOWS-PENDING.md |
| Reproduction commands / limitations | perf/README.md |
| Scenario definitions / schema | perf/scenarios.json; perf/schemas/run.schema.json |
| Competitor setup template (not configured) | perf/competitors/setup-template.json |
| Synthetic workload config | perf/config/realistic.json |
| Raw host fingerprint | perf/results/audit/environment.json |
| Supplementary power profile/service probes | perf/results/audit/environment-supplement.json |
| Final working-source identity | perf/results/audit/source-identity.json |
| INVALID controlled preflight | perf/results/audit/liteplayer/preflight/0975637126af4c54a2fbce2f4e7f7d97.json |
| Dataset manifests (generated scratch) | perf/work/datasets/DS-1000/manifest.json; DS-5000/manifest.json; DS-20000/manifest.json; DS-50000/manifest.json |
| Manifest/hash/distribution summary | perf/results/audit/dataset-summary.json |
| Metadata reader functional reproduction | perf/results/audit/library-reader-reproduction.json |
| Reproduction input (synthetic FLAC) | perf/results/audit/fixtures/missing-tags.flac |
| Automated validation command/results | perf/results/audit/validation.json |
| Raw pytest output / JUnit | perf/results/audit/validation-pytest.txt; validation-junit.xml; validation-followup-junit.xml |
| Normalized CSV (no eligible measurements) | perf/results/audit/perf0-results.csv |
| LitePlayer baseline machine-readable ledgers | perf/results/audit/liteplayer-baseline.json; liteplayer-baseline.csv; liteplayer-baseline.md |

All locations are relative to the repository root. No timing figures from
functional/offscreen tests are included as controlled baseline. No public
performance claims or product budgets are approved. Existing user changes
remain preserved; no commit or optimization was made.
