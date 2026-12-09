# Adversarial review 1 — events and labels

Date: 2026-10-26. Reviewer: independent read-only agent `/root/review_privacy` (also conducted round 3; did not author the event module or its certification builder). Packet: event, command, outcome, time and attention contracts, relevant dataclasses/codec, event tests. Objective: manufacture false user causes or taste labels.

## Findings and fixes

| Finding | Counterexample | Resolution / regression |
|---|---|---|
| Negative counter accepted | `presented_media_ms_total=-1` missed a suffix check | Counter validates on construction and decode; `test_review_regression_negative_counter_unknown_measurement_and_scope` |
| Scope default overrode actual event | PRIVATE USER_NEXT became WEAK_NEGATIVE | Builder intersects all supporting scopes; overrides only restrict; same direct regression plus scope-transition history |
| Default fraction/audibility invented a positive | Unknown/null or software-timeline measurement completed | Conservative defaults; fraction requires measured presentation and explicit duration, selection and attention; same direct regression |
| Generated histories were too shallow | Matching USER_NEXT contaminated by separate failure was untested | 1,000 seeded sequences now include separate global/instance technical facts, delayed/unexecuted/superseding requests, wrong-instance callbacks; `test_1000_generated_command_effect_sequences_never_blame_technical_failure` |
| Counter/gap histories missing | Regression, epoch reset or stream gap could be ignored | `test_review_measurement_histories_never_become_negative_or_false_completion` checks duplicate cumulative points, regression, reset, missing measurement, gaps and private transition |
| Volume buckets lacked a binding | Bucket 3 from an unknown producer assumed audible | `volume_definition_ref`, unknown-definition conservative test and attention contract |

A final explicit-preference check added nullable logical-play plus target-based outcomes outside playback, confirmed LIKE vs unexecuted request, UNLIKE/NOT_NOW distinctions and independent technical outcomes. Review found that foreign-device LIKE effects could correlate by ID alone; the certification helper now additionally requires the execution device and tests that mismatch. Unknown targets stay unattributed.

The parent also hardened duplicate JSON-key handling, including unknown extension JSON. Necessary local `verified_user_next` evidence remains separate from the full-stream builder; that separation is intentional and reviewed.

## Retest disposition

Independent reviewer reran both affected suites and repeated the original counterexamples: negative counters reject, actual private scope excludes, unknown/software measurement remains PASSIVE. Reviewer found no remaining freeze blocker in this scope. The exhaustive 1,440-row truth table spans trigger, proof, reason, measured fraction, technical contamination, attention and fatigue; all outputs are deterministic for the **test-only** `certification-v1` builder.

This certifies event semantics and a conservative oracle, not a production OutcomeBuilder, Native measurement integration or RT publication. Production must provide actual presentation provenance and complete causal/gap evidence before collection/learning can claim compliance. Label thresholds and taste weights remain unfrozen.
