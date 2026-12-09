# Observation and import contract v1

An Observation is one native or imported report, not necessarily one underlying listen. It contains the event envelope, globally unique observation ID, source, namespaced idempotency key, optional provider event/batch IDs, stable representation anchor, detachable payload ref, fidelity, provenance, observation kind and origin observation IDs. Native events are wrapped/referenced as observations without copying personal payload into an undeletable header.

Sources include native_liteplayer, provider_export, lastfm_scrobble, listenbrainz_scrobble, manual_import, aggregate_library and unknown. Provenance preserves source application, transport/import chain, origin observation IDs and provider semantics. Unknown confidence remains unknown. Do not infer provider authority from a title or source name.

ProviderPayload holds original provider identity and metadata JSON (provider item ID, title, artist, album, duration, ISRC, URL/ref where permitted), policy version and partition. Paths and fingerprints are also sensitive and independently removable. No dependency on continued provider availability is allowed for retained, permitted history. Policy-denied fields are never persisted simply to satisfy the snapshot ideal.

## Idempotency

Prefer `(source namespace/account partition, source_event_id)`. Without ID, use a versioned canonical content digest including source, original timestamp and semantics, stable provider identity and available distinguishing record data. Exclude import batch, download time and mutable enrichment from the digest. Store digest algorithm/canonicalization version. A changed record under one source ID conflicts; quarantine or append an explicit correction revision with provenance, never overwrite. Identical ID-less records without occurrence discriminator are intrinsically ambiguous: preserve multiplicity within a source export via stable occurrence evidence if available, otherwise report ambiguity. Do not assert that a content hash distinguishes two perfectly identical real plays.

Repeated imports never multiply observations. A native event exported to Last.fm then imported retains origin evidence, allowing observation linking without creating another listen. Uncertain origin is not proof of a loop and cannot suppress a true replay.

## Aggregates

`observation_kind=aggregate` stores play_count, last_played, rating and date_added with units, source snapshot time and scope in `aggregate_json`. It does not generate fabricated individual plays, exact playback durations or implicit likes. Imported current playlist is `playlist_snapshot`, not a collection of historical additions.
