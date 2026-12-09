# Gap analysis — pending equivalent measurement

PERF0.5 is not reached. There is no complete controlled LitePlayer baseline or
fair competitor baseline. Numeric deltas, best/median competitor, severity and
subsystem attribution would be invented. No P0–P3 performance gap is assigned.

| Metric | LitePlayer | Best competitor | Median competitor | Absolute delta | Relative delta | Severity | Subsystem | Confidence |
|---|---|---|---|---|---|---|---|---|
| TTI | pending | pending | pending | — | — | INFO | unknown | unavailable |
| 50k stable PSS | pending | pending | pending | — | — | INFO | unknown | unavailable |
| 50k search p95 | pending | pending | pending | — | — | INFO | unknown | unavailable |
| Hidden playback CPU/IO | pending | pending | pending | — | — | INFO | unknown | unavailable |
| 50k scan | pending | pending | pending | — | — | INFO | unknown | unavailable |
| Queue p95 by operation | pending | pending | pending | — | — | INFO | unknown | unavailable |

Measurement blockers (not product performance gaps):

1. Preflight machine CPU busy 19.2674% over 5 seconds; frozen ISOLATED limit <5%.
   See environment.json and the retained INVALID preflight JSON. Changing the
   label to REALISTIC_WORKLOAD would be unfair: existing desktop load is not the
   versioned deterministic load generator.
2. Valid missing-title FLAC fails the production metadata reader: actual
   120-file functional scan has 3 metadata errors, expected 0. See
   perf/results/audit/library-reader-reproduction.json. Do not treat this as
   a timing result or alter the corpus to conceal unavailable rows.
3. No installed/configured candidate competitors or Gate A/readiness adapters.
4. Instrumentation A/B, native artifact/source provenance and complete scenario
   coverage are unverified. Offscreen functional tests do not close these gaps.

Static audit leads (timers, eager backfill, Python materialization, SQL instr)
are recorded in perf0-repository-audit.md. They are not measured bottlenecks,
ranked TOP 10 or an authorization for PERF1.
