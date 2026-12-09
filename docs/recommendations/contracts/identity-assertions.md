# Identity assertions v1

Assertions are immutable raw user facts with assertion/event IDs, time, stable left/right anchors, type and optional retracted assertion ID. Types: same_recording, different_recording, live_relation, remix_relation, preferred_version and retract. Relations and preferred-version are not equivalence. Scope is the user's local library/identity space; future shared learning cannot export them without a separate permission contract.

Attach to the lowest stable observed identity: provider representation pair, provider ID anchors, or local fingerprint/content anchor. Do not attach solely to temporary resolved Recording IDs. Provider IDs themselves reside in removable payload; an opaque local anchor is still personal and erasable.

An active different_recording vetoes automatic merge, including transitive merge paths. Active same_recording overrides lower-priority fuzzy/external evidence but cannot silently defeat an incompatible active user different_recording. Contradictory active user facts produce unresolved conflict until explicit retraction/correction. Retractions name the precise prior assertion; preserve both for historical replay until erasure.

Manual corrections survive metadata changes, file moves, provider disappearance and resolver upgrades as long as their stable anchor data remains permitted. If provider purge removes the only permitted anchor mapping, retain only what policy allows and mark resolution unavailable; do not invent a new anchor identity. User erasure deletes assertion facts and dependent resolver artifacts. Historical replay respects when the user made/retracted an assertion, latest mode applies current permitted assertions explicitly.
