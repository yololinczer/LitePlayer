# Attention facts v1

Raw `AttentionFacts` may report muted, volume bucket, output-device class, elapsed time since a direct user action, autoplay depth, repeat mode, shuffle enabled, shuffle pool size and shuffle cycle ID. Null means unavailable; it is not false or zero. Direct user interaction excludes background timers, queue engine effects and autoplay.

No raw `attentive` classification is permitted. Any attention state/weight is derived and versioned. A zero-volume track can advance the media counter while being unsuitable for positive taste evidence; presented duration and acoustic audibility are distinct. Missing attention is not proof of attention.

Autoplay depth 0 means directly user selected, 1 first automatic continuation, then increasing until a new direct selection. Recovery is not a new user action. Imported records lacking chain provenance remain null. Repeat mode and autoplay depth let future builders distinguish passive chains from manual replays; no decay constant is frozen.

`volume_definition_ref` binds volume bucket boundaries to an immutable producer definition. Null/unknown definitions preserve the raw value but cannot establish audibility or compare buckets; values are nonnegative integers and cannot be compared across unknown definitions. Capture changes through sparse progress/state checkpoints off the RT path. Do not interpret missing checkpoints as constant attention.

Shuffle facts record user-enabled shuffle, optional known pool size and cycle ID. They are potential randomized exposure evidence only if the actual selection support/process is known. User shuffle alone does not provide recommendation propensities or prove unbiased sampling.
