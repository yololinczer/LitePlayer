# Event contract v1

## Envelope and payload

Every raw event has an `EventEnvelope`: globally mergeable UUIDv7 `event_id`, persistent random UUIDv7 `device_id` (rotate on reinstall/cloning), `event_schema_version=1`, `app_version`, `EventTime`, origin `known_at_utc`, `learning_scope`, optional provider routing partition. IDs are opaque, never an autoincrement or a hash of the track. UUIDv7's timestamp is not ordering evidence. Multiple offline devices need no coordinated allocator.

The envelope is minimal, but still personal. It has no title, provider item ID, path, URL or error text. Track references and command details are in deletable event bodies; provider metadata is in separately deletable `ProviderPayload` records. No part is exempt from user erasure, including extension fields and ingestion receipts. Cross-provider facts use lineage membership, not a single misleading provider tag.

## Playback identities

`PlaybackStarted` retains distinct playback instance (one execution), logical play (versioned grouping across recoveries), queue entry (one occurrence), representation (stable observed object), provider payload reference, trigger, surface, source context, start position, command and impression links. A resolved recording is a derived mapping, not a replacement for the original representation anchor. Recovery may create a new instance of one logical play; a real replay creates a new logical play. Unknown grouping remains null.

Triggers: `user_selected`, `search`, `play_next`, `queue`, `album`, `playlist`, `recommendation`, `radio`, `autoplay`, `restore`, `external_remote`, `unknown`. Surface is independently `search_results`, `album_view`, `artist_view`, `queue`, `recommendation_row`, `session_radio`, `rediscover`, `external_remote` or `unknown`. A click in a recommendation row has trigger `user_selected`. New open-string vocabulary is preserved but unrecognized values confer no positive/negative semantics.

## Progress, seeks and endings

`PlaybackProgress` is a sparse checkpoint with cumulative, seek-independent `presented_media_ms_total`, measurement epoch, source position and presentation basis. Consumers difference counters only within an epoch, reject regression and avoid double counting overlapping checkpoints. Pause, buffering, stalls, unavailable output and quiescence contribute zero where observable. The counter is media duration actually presented, not unique source-position coverage; replayed segments can increase it beyond track duration. Speed changes distinguish presented media duration from wall duration. A software timeline is explicitly lower fidelity and cannot be promoted to measured presentation.

`PlaybackSeek` records from/to/direction and optional causally verified command. System seeks may have null command; a user seek requires a matching command effect. Seek jumps never contribute listened duration. An end carries nullable final position/listened time, presentation basis and measurement epoch. Missing measurement is null, never zero, and is not wall-time subtraction. Measurements without an epoch cannot be differenced with earlier checkpoints.

Technical events cover buffering, stall, recovery start/success/failure, source unavailable/error, backend error, output lost, server lost, suspend/resume, shutdown, crash recovery, sleep timer and DRM/region failure. Error references point to removable diagnostics; never copy arbitrary error strings/URLs into the envelope. Server loss and device loss remain separate facts.

## Correlation and ordering

Exact command/effect links outrank timestamps. Duplicate event ID with identical bytes is an idempotent no-op; different bytes under one ID is a conflict to quarantine, never last-write-wins. Delayed and out-of-order references remain pending. A missing command cannot prove a user cause. Same-device sequence/clock epoch can establish local order; no cross-device total order is inferred. Concurrent noncommutative edits expose a conflict or explicit resolution event.

## Future passive store interface

A later SQLite store must append transactionally, import idempotently, query by occurrence and receipt time, playback instance, device and provider membership, expose version/upcast quarantine and implement payload purge + user erase hooks. Persist fact + receipt + idempotency key atomically. A bounded off-RT handoff must surface overflow as a gap/censored range rather than silently create completions. No store is enabled here.
