# Performance budget v1 — NOT FROZEN

PERF0.6 is not reached. No numeric product budget is adopted. This file records
the pending decision; it is not a performance budget approval.

Required inputs: controlled LitePlayer medians/p95/sample counts, comparable
lightweight competitor results, machine fingerprint, cache state and raw valid
evidence; expected perceived threshold, architecture limits and uncertainty.
Reference values from the task remain hypotheses only. Nothing is adjusted to
fit measured LitePlayer outcomes (none are available).

| Axis | Budget | Input missing |
|---|---|---|
| Cold / warm TTI | pending | valid cache-specific startup + competitor readiness |
| 50k memory | pending | zero-library and stable indexed tree PSS + competitors |
| Search p95 | pending | backend and end-to-end separately; expected results |
| Visible / hidden idle | pending | 10 windows, threads/IO/timers and child accounting |
| Playback overhead | pending | confirmed native progress, stable PSS, CPU/IO |
| Navigation / queue | pending | verified paths and per-operation distributions |

After measurement, propose and freeze PASS/PARTIAL/FAIL thresholds before PERF1.
No language/toolkit rewrite or audio-engine redesign is authorized.
