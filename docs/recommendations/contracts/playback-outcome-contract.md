# Playback outcomes and label contract v1

Raw end reasons are defined in `EndReason`; generic SKIP is forbidden. USER_NEXT, USER_STOP and USER_REPLACED require explicit command links and later referential validation. NATURAL_END, AUTOPLAY_TRANSITION, QUEUE_TRANSITION, source/backend/output/server errors, shutdown, suspend, cancellation, unattributed and unknown are distinct. Sleep timer, DRM/region failure and recovery failure are explicit exclusions. An early end alone is never user feedback.

All taste-relevant labels come from `OutcomeBuilder(version)`, not from raw event names. `Outcome` records builder version, nullable logical play and/or explicit target anchor, label class, confidence, supporting event IDs, lineage, build time, exclusion reason, burst flag and separate fatigue/cooldown/taste-negative fields. A missing end yields CENSORED; an early unexplained known end yields UNATTRIBUTED. Derived outcomes can be replaced without editing facts. Incomplete historical plays may remain permanently unknown.

## Builder precedence, frozen invariants

1. Apply current privacy/provider permissions and learning exclusions before feature use. PRIVATE/GUEST/DO_NOT_LEARN never enter normal taste learning.
2. Suspect burst, logging gaps, conflicting causes, invalid counter or technical contamination cannot produce taste negatives. Burst detection thresholds are builder-version configuration, including retroactive invalidation of an entire discovered window.
3. Source/backend/output/server/DRM/region/system failure, sleep timer, failed recovery, suspend and crash are EXCLUDED or CENSORED according to observation completeness. Unrelated explicit preferences may be represented by their own independent outcomes; they do not turn a failed playback into a dislike.
4. Missing outcome → CENSORED; ambiguous end → UNATTRIBUTED. Unknown command origin, missing command/target, mismatched instance/device or system NEXT is never verified user skip.
5. Explicit controls can support strong positive/negative outcomes. Verified skip can support only a versioned negative strength after considering repetition, fatigue, familiarity, trigger and listen fraction.
6. Manual selection + sufficient presented fraction + uncontaminated evidence may support WEAK_POSITIVE. Autoplay/repeat without direct interaction is PASSIVE, even on completion. Muted/unknown attention is retained and may downweight/exclude by version. Neither completion nor an ignored impression is a strong positive/negative by itself.

Label classes: STRONG_POSITIVE, WEAK_POSITIVE, PASSIVE, WEAK_NEGATIVE, STRONG_NEGATIVE, EXCLUDED, UNATTRIBUTED, CENSORED. LIKE, deliberate playlist add, PLAY_NEXT, explicit save and manual replay can support positive evidence; NEVER_RECOMMEND and LESS_LIKE_THIS can support negatives. NOT_NOW and repetition are contextual cooldown/fatigue evidence, not automatic permanent taste negatives. Queue removal needs attribution to the candidate and committed result. Thresholds and weights remain unfrozen.

## Certification builder

The test-only builder `certification-v1` is deliberately conservative and deterministic. Its explicit truth table spans trigger, command, reason, fraction, technical contamination, attention and fatigue, with at least 1,000 independently generated causal sequences. It is an executable counterexample oracle, not a production builder and not a frozen scoring formula. Future implementations may change all thresholds but must retain these precedence/safety invariants and version all labels.

Preferences may occur without playback. Outcome requires logical_play_id or target_ref, so a confirmed library LIKE can have a versioned outcome without inventing a play. The explicit-preference certification cases exercise strong positive/negative controls, unexecuted LIKE, UNLIKE and NOT_NOW separately from playback outcomes. A preference does not turn an independent technical failure into a taste negative. Unknown target remains unattributed.
