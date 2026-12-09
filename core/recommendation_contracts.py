"""REC-CONTRACTS-0 v1 wire records. No collection, playback hooks or ranking.

Frozen dataclasses + stdlib JSON, matching existing core contract conventions.
Unknown object fields round-trip; unknown versions/types/enums fail closed.
All records, including envelopes, are personal and deletable. Opaque IDs do not
make them anonymous. Provider-restricted metadata belongs in ProviderPayload.
"""

from __future__ import annotations

import json
import math
import secrets
import time
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from enum import Enum, StrEnum
from functools import cache
from types import UnionType
from typing import ClassVar, get_args, get_origin, get_type_hints
from uuid import UUID

CONTRACT_VERSION = 1
_hints = cache(get_type_hints)


def uuid7() -> str:
    """Coordination-free IDs; the embedded wall clock is NOT causal order."""
    milliseconds = time.time_ns() // 1_000_000
    value = (milliseconds << 80) | (7 << 76) | (secrets.randbits(12) << 64)
    value |= (2 << 62) | secrets.randbits(62)
    return str(UUID(int=value))


class CommandType(StrEnum):
    PLAY = "PLAY"
    PAUSE = "PAUSE"
    RESUME = "RESUME"
    NEXT = "NEXT"
    PREVIOUS = "PREVIOUS"
    STOP = "STOP"
    SEEK = "SEEK"
    QUEUE_ADD = "QUEUE_ADD"
    QUEUE_REMOVE = "QUEUE_REMOVE"
    QUEUE_MOVE = "QUEUE_MOVE"
    PLAY_NEXT = "PLAY_NEXT"
    CLEAR_QUEUE = "CLEAR_QUEUE"
    SHUFFLE_CHANGE = "SHUFFLE_CHANGE"
    REPEAT_CHANGE = "REPEAT_CHANGE"
    LIKE = "LIKE"
    UNLIKE = "UNLIKE"
    NOT_NOW = "NOT_NOW"
    LESS_LIKE_THIS = "LESS_LIKE_THIS"
    NEVER_RECOMMEND = "NEVER_RECOMMEND"
    PRIVATE_SESSION_CHANGE = "PRIVATE_SESSION_CHANGE"
    LEARNING_SCOPE_CHANGE = "LEARNING_SCOPE_CHANGE"


class Origin(StrEnum):
    UI = "ui"
    KEYBOARD = "keyboard"
    MEDIA_KEY = "media_key"
    REMOTE = "remote"
    EXTERNAL_REMOTE = "external_remote"
    SYSTEM = "system"
    AUTOPLAY = "autoplay"
    RECOMMENDATION_SURFACE = "recommendation_surface"
    QUEUE_ENGINE = "queue_engine"
    PROVIDER = "provider"
    UNKNOWN = "unknown"


class EndReason(StrEnum):
    NATURAL_END = "NATURAL_END"
    USER_NEXT = "USER_NEXT"
    USER_STOP = "USER_STOP"
    USER_REPLACED = "USER_REPLACED"
    AUTOPLAY_TRANSITION = "AUTOPLAY_TRANSITION"
    QUEUE_TRANSITION = "QUEUE_TRANSITION"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    SOURCE_ERROR = "SOURCE_ERROR"
    BACKEND_ERROR = "BACKEND_ERROR"
    OUTPUT_LOST = "OUTPUT_LOST"
    SERVER_LOST = "SERVER_LOST"
    APP_SHUTDOWN = "APP_SHUTDOWN"
    OS_SUSPEND = "OS_SUSPEND"
    SLEEP_TIMER = "SLEEP_TIMER"
    DRM_REGION_FAILURE = "DRM_REGION_FAILURE"
    RECOVERY_FAILED = "RECOVERY_FAILED"
    CANCELLED = "CANCELLED"
    UNATTRIBUTED = "UNATTRIBUTED"
    UNKNOWN = "UNKNOWN"


class TechnicalKind(StrEnum):
    BUFFERING_STARTED = "BUFFERING_STARTED"
    BUFFERING_ENDED = "BUFFERING_ENDED"
    STALL_DETECTED = "STALL_DETECTED"
    RECOVERY_STARTED = "RECOVERY_STARTED"
    RECOVERY_SUCCEEDED = "RECOVERY_SUCCEEDED"
    RECOVERY_FAILED = "RECOVERY_FAILED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    BACKEND_ERROR = "BACKEND_ERROR"
    SOURCE_ERROR = "SOURCE_ERROR"
    OUTPUT_LOST = "OUTPUT_LOST"
    SERVER_LOST = "SERVER_LOST"
    OS_SUSPEND = "OS_SUSPEND"
    OS_RESUME = "OS_RESUME"
    APP_SHUTDOWN = "APP_SHUTDOWN"
    APP_CRASH_RECOVERY = "APP_CRASH_RECOVERY"
    SLEEP_TIMER = "SLEEP_TIMER"
    DRM_REGION_FAILURE = "DRM_REGION_FAILURE"


class LearningScope(StrEnum):
    NORMAL = "NORMAL"
    PRIVATE = "PRIVATE"
    GUEST = "GUEST"
    DO_NOT_LEARN = "DO_NOT_LEARN"


class LabelClass(StrEnum):
    STRONG_POSITIVE = "STRONG_POSITIVE"
    WEAK_POSITIVE = "WEAK_POSITIVE"
    PASSIVE = "PASSIVE"
    WEAK_NEGATIVE = "WEAK_NEGATIVE"
    STRONG_NEGATIVE = "STRONG_NEGATIVE"
    EXCLUDED = "EXCLUDED"
    UNATTRIBUTED = "UNATTRIBUTED"
    CENSORED = "CENSORED"


class IdentityMode(StrEnum):
    HISTORICAL = "identity_as_known_at_T"
    LATEST = "latest_identity_applied_to_past"


@dataclass(frozen=True, slots=True, kw_only=True)
class Record:
    # JSON text makes extension storage immutable, including nested objects.
    extensions_json: str = "{}"
    wire_version: ClassVar[int] = CONTRACT_VERSION

    def __post_init__(self):
        for item in fields(self):
            _check(getattr(self, item.name), _hints(type(self))[item.name], item.name)
        _json_object(self.extensions_json)
        _invariants(self)


@dataclass(frozen=True, slots=True, kw_only=True)
class EventTime(Record):
    wall_time_utc: str | None
    utc_offset_at_event: int | None  # signed minutes, null if genuinely unknown
    timestamp_semantics: str
    monotonic_time_ns: int | None = None
    clock_epoch_id: str | None = None  # device + boot/process epoch scopes monotonic
    device_sequence: int | None = None
    clock_confidence: float | None = None
    uncertainty_ms: int | None = None
    provider_original_timestamp: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class EventEnvelope(Record):
    event_id: str
    device_id: str
    event_schema_version: int
    app_version: str
    time: EventTime
    known_at_utc: str  # durable local receipt; late import knowledge fence
    learning_scope: LearningScope
    provider_partition: str | None = None  # routing tag, never catalog metadata


@dataclass(frozen=True, slots=True, kw_only=True)
class IngestionReceipt(Record):
    event_id: str
    replica_id: str
    known_at_utc: str
    knowledge_revision: int  # durable increasing ingestion sequence on this replica


@dataclass(frozen=True, slots=True, kw_only=True)
class AttentionFacts(Record):
    muted: bool | None = None
    volume_bucket: int | None = None
    volume_definition_ref: str | None = None
    output_device_class: str | None = None
    time_since_last_direct_user_interaction_ms: int | None = None
    autoplay_depth: int | None = None
    repeat_mode: str | None = None
    shuffle_enabled: bool | None = None
    shuffle_pool_size: int | None = None
    shuffle_cycle_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class UserCommand(Record):
    envelope: EventEnvelope
    command_id: str
    command_type: CommandType
    origin: Origin
    target_ref: str | None = None
    target_playback_instance_id: str | None = None
    requested_position_ms: int | None = None
    queue_revision: str | None = None
    value_json: str = "{}"  # exact new mode/scope/order, NOT a taste label
    supersedes_command_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PlaybackStarted(Record):
    envelope: EventEnvelope
    playback_instance_id: str
    representation_ref: str  # local removable anchor, never provider URL/ID
    trigger: str
    started_position_ms: int
    queue_entry_id: str | None = None
    logical_play_id: str | None = None
    provider_payload_ref: str | None = None
    surface: str | None = None
    source_context_ref: str | None = None
    caused_by_command_id: str | None = None
    impression_id: str | None = None
    attention: AttentionFacts | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PlaybackProgress(Record):
    envelope: EventEnvelope
    playback_instance_id: str
    measurement_epoch_id: str
    presented_media_ms_total: int | None  # cumulative, seek-independent; null != zero
    position_ms: int
    presentation_basis: str  # presented / software_timeline / unknown
    attention: AttentionFacts | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PlaybackSeek(Record):
    envelope: EventEnvelope
    playback_instance_id: str
    from_position_ms: int
    to_position_ms: int
    direction: str
    caused_by_command_id: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class TechnicalPlaybackEvent(Record):
    envelope: EventEnvelope
    kind: TechnicalKind
    playback_instance_id: str | None = None
    error_ref: str | None = None
    caused_by_command_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PlaybackEnded(Record):
    envelope: EventEnvelope
    playback_instance_id: str
    end_reason: EndReason
    final_position_ms: int | None
    listened_ms: int | None
    presentation_basis: str
    measurement_epoch_id: str | None = None
    caused_by_command_id: str | None = None
    technical_error_ref: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderPayload(Record):
    payload_id: str
    provider: str
    provider_policy_version: str
    raw_provider_identity_json: str
    raw_metadata_snapshot_json: str
    partition_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Observation(Record):
    envelope: EventEnvelope
    observation_id: str
    source: str
    idempotency_key: str
    provenance_json: str
    fidelity: str
    observation_kind: str  # detailed_listen / aggregate / playlist_snapshot
    representation_ref: str | None = None
    provider_payload_ref: str | None = None
    source_event_id: str | None = None
    import_batch_id: str | None = None
    origin_observation_ids: tuple[str, ...] = ()
    aggregate_json: str = "{}"


@dataclass(frozen=True, slots=True, kw_only=True)
class DerivedListen(Record):
    listen_id: str
    builder_version: str
    observation_ids: tuple[str, ...]
    canonical_start_utc: str | None
    canonical_end_utc: str | None
    confidence: float
    learning_scope: LearningScope
    identity_ref: str | None
    resolver_version: str
    identity_mapping_version: str
    lineage_ref: str
    built_at_utc: str


@dataclass(frozen=True, slots=True, kw_only=True)
class IdentityAssertion(Record):
    envelope: EventEnvelope
    assertion_id: str
    assertion_type: str
    left_anchor_ref: str
    right_anchor_ref: str
    retracts_assertion_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class IdentityAssignment(Record):
    representation_ref: str
    entity_id: str | None  # null explicitly leaves this anchor unresolved


@dataclass(frozen=True, slots=True, kw_only=True)
class IdentityRedirect(Record):
    source_entity_id: str
    target_entity_id: str | None  # null explicitly clears a prior redirect


@dataclass(frozen=True, slots=True, kw_only=True)
class IdentityRevision(Record):
    envelope: EventEnvelope
    revision_id: str
    operation: str
    representation_refs: tuple[str, ...]
    source_entity_ids: tuple[str, ...]
    target_entity_ids: tuple[str, ...]
    assignments: tuple[IdentityAssignment, ...]
    redirect_updates: tuple[IdentityRedirect, ...]
    resolver_version: str
    identity_mapping_version: str
    evidence_refs: tuple[str, ...]
    effective_at_utc: str
    supersedes_revision_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LibraryMutation(Record):
    envelope: EventEnvelope
    mutation_type: str
    target_ref: str
    caused_by_command_id: str | None = None
    mutation_time_unknown: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class PlaylistItem(Record):
    item_occurrence_id: str
    representation_ref: str


@dataclass(frozen=True, slots=True, kw_only=True)
class PlaylistMutation(Record):
    envelope: EventEnvelope
    mutation_type: str
    playlist_id: str
    playlist_revision: str
    parent_revisions: tuple[str, ...]
    item_occurrence_id: str | None = None
    representation_ref: str | None = None
    before_occurrence_id: str | None = None
    after_occurrence_id: str | None = None
    mutation_time_unknown: bool = False
    snapshot_payload_ref: str | None = None
    caused_by_command_id: str | None = None
    resolved_items: tuple[PlaylistItem, ...] = ()  # ordered committed resolution


@dataclass(frozen=True, slots=True, kw_only=True)
class LearningExclusion(Record):
    envelope: EventEnvelope
    exclusion_id: str
    from_utc: str | None
    until_utc: str | None
    event_ids: tuple[str, ...]
    device_ids: tuple[str, ...] = ()  # empty means all devices
    reason: str = "user_requested"


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderPolicy(Record):
    provider: str
    provider_policy_version: str
    effective_at_utc: str
    known_at_utc: str
    may_persist: str
    may_use_for_personalization: str
    may_use_for_training: str
    may_use_cross_user: str
    may_export: str
    may_sync_cloud: str
    conditions_json: str = "{}"
    authority_ref: str = "unverified"


@dataclass(frozen=True, slots=True, kw_only=True)
class Lineage(Record):
    artifact_id: str
    artifact_kind: str
    input_refs: tuple[str, ...]
    partition_ids: tuple[str, ...]
    policy_versions: tuple[str, ...]
    feature_builder_version: str
    resolver_version: str
    identity_mapping_version: str
    outcome_builder_version: str
    built_at_utc: str
    input_manifest_ref: str  # exact immutable, deletable membership manifest


@dataclass(frozen=True, slots=True, kw_only=True)
class TrainingManifest(Record):
    model_id: str
    lineage_ref: str
    training_data_partitions: tuple[str, ...]
    policy_versions: tuple[str, ...]
    feature_code_version: str
    resolver_version: str
    identity_mapping_version: str
    outcome_builder_version: str
    training_timestamp_utc: str
    input_manifest_ref: str


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureContext(Record):
    as_of_utc: str
    identity_mode: IdentityMode
    feature_builder_version: str
    resolver_version: str
    identity_mapping_version: str
    outcome_builder_version: str
    policy_version: str
    knowledge_cutoff_utc: str  # defaults forbidden; caller declares availability
    knowledge_replica_id: str
    knowledge_revision: int  # recorded high-water mark, not a foreign wall clock
    policy_mode: str = "current_permissions"


@dataclass(frozen=True, slots=True, kw_only=True)
class RecommendationRequest(Record):
    envelope: EventEnvelope
    request_id: str
    surface: str
    objective_id: str
    context_ref: str
    model_version: str
    policy_version: str
    feature_context: FeatureContext


@dataclass(frozen=True, slots=True, kw_only=True)
class RecommendationSlate(Record):
    envelope: EventEnvelope
    slate_id: str
    request_id: str
    candidate_refs: tuple[str, ...]
    eligible_refs: tuple[str, ...]
    final_positions: tuple[str, ...]
    selection_mode: str
    support_definition_ref: str
    sampling_policy_ref: str | None = None
    constraint_snapshot_ref: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RecommendationImpression(Record):
    envelope: EventEnvelope
    impression_id: str
    slate_id: str
    request_id: str
    candidate_ref: str
    candidate_source: str
    reason_code: str
    position: int
    scorer_version: str
    policy_version: str
    propensity: float
    propensity_semantics: str
    exposure_state: str
    feature_context: FeatureContext
    support_definition_ref: str
    score: float | None = None
    feature_snapshot_ref: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Outcome(Record):
    outcome_id: str
    logical_play_id: str | None
    outcome_builder_version: str
    label_class: LabelClass
    confidence: float
    supporting_event_ids: tuple[str, ...]
    lineage_ref: str
    built_at_utc: str
    target_ref: str | None = None  # explicit preferences need not occur during playback
    excluded_reason: str | None = None
    suspect_burst: bool = False
    fatigue: str = "unknown"
    cooldown: str = "unknown"
    taste_negative: bool | None = None


RECORD_TYPES = (
    EventTime,
    EventEnvelope,
    IngestionReceipt,
    AttentionFacts,
    UserCommand,
    PlaybackStarted,
    PlaybackProgress,
    PlaybackSeek,
    TechnicalPlaybackEvent,
    PlaybackEnded,
    ProviderPayload,
    Observation,
    DerivedListen,
    IdentityAssertion,
    IdentityAssignment,
    IdentityRedirect,
    IdentityRevision,
    LibraryMutation,
    PlaylistItem,
    PlaylistMutation,
    LearningExclusion,
    ProviderPolicy,
    Lineage,
    TrainingManifest,
    FeatureContext,
    RecommendationRequest,
    RecommendationSlate,
    RecommendationImpression,
    Outcome,
)
_REGISTRY = {item.__name__: item for item in RECORD_TYPES}


def _json_object(value):
    parsed = json.loads(
        value, parse_constant=lambda _: _reject("non-finite JSON"), object_pairs_hook=_unique_object
    )
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate JSON object key")
        result[name] = value
    return result


def _reject(message):
    raise ValueError(message)


def _utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        raise ValueError("Expected explicit UTC timestamp")
    return parsed


def _check(value, annotation, name):
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is UnionType:
        for member in args:
            try:
                _check(value, member, name)
                return
            except (TypeError, ValueError):
                pass
        raise TypeError(f"{name}: unexpected value/type")
    if origin is tuple:
        if type(value) is not tuple:
            raise TypeError(f"{name}: expected immutable tuple")
        for member in value:
            _check(member, args[0], name)
        return
    if annotation is float:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise TypeError(f"{name}: expected finite number")
    elif annotation in (str, int, bool, type(None)):
        if type(value) is not annotation:
            raise TypeError(f"{name}: unexpected scalar type")
    elif not isinstance(value, annotation):
        raise TypeError(f"{name}: expected {annotation.__name__}")


def _invariants(record):
    for item in fields(record):
        name, value = item.name, getattr(record, item.name)
        if value is None:
            continue
        if name.endswith("_json"):
            _json_object(value)
        if name.endswith("_utc"):
            _utc(value)
        if (
            name.endswith(("_ms", "_ms_total"))
            or name
            in (
                "monotonic_time_ns",
                "device_sequence",
                "autoplay_depth",
                "shuffle_pool_size",
                "position",
                "volume_bucket",
                "knowledge_revision",
            )
        ) and value < 0:
            raise ValueError(f"{name}: must be nonnegative")
        if name in ("confidence", "clock_confidence", "propensity") and not 0 <= value <= 1:
            raise ValueError(f"{name}: expected probability in [0, 1]")
        if isinstance(value, str) and name != "extensions_json" and not value:
            raise ValueError(f"{name}: empty value")
    if isinstance(record, EventEnvelope):
        if record.event_schema_version != CONTRACT_VERSION:
            raise ValueError("Unsupported event schema version")
        for value in (record.event_id, record.device_id):
            if UUID(value).version != 7:
                raise ValueError("Raw event/device IDs must be UUIDv7")
    if isinstance(record, EventTime):
        if record.utc_offset_at_event is not None and not -840 <= record.utc_offset_at_event <= 840:
            raise ValueError("Invalid UTC offset minutes")
        if record.monotonic_time_ns is not None and record.clock_epoch_id is None:
            raise ValueError("Monotonic time requires clock epoch")
        if record.wall_time_utc is None and record.timestamp_semantics != "imported_unknown":
            raise ValueError("Missing event time must be explicitly unknown")
        if record.timestamp_semantics not in (
            "event_time",
            "play_started_at",
            "play_ended_at",
            "provider_reported_start",
            "provider_reported_end",
            "imported_unknown",
        ) and (
            not record.timestamp_semantics.startswith("provider:")
            or record.provider_original_timestamp is None
        ):
            raise ValueError(
                "Unknown provider time semantics need namespace + original value; ineligible for exact replay"
            )
    if (
        isinstance(record, UserCommand)
        and record.command_type is CommandType.SEEK
        and record.requested_position_ms is None
    ):
        raise ValueError("SEEK requires requested position")
    if isinstance(record, PlaybackSeek):
        expected = (
            "forward"
            if record.to_position_ms > record.from_position_ms
            else "backward"
            if record.to_position_ms < record.from_position_ms
            else "unchanged"
        )
        if record.direction != expected:
            raise ValueError("Seek direction conflicts with positions")
    if isinstance(record, (PlaybackProgress, PlaybackEnded)):
        if record.presentation_basis not in ("presented", "software_timeline", "unknown"):
            raise ValueError("Unknown presentation basis")
        measured = (
            record.listened_ms
            if isinstance(record, PlaybackEnded)
            else record.presented_media_ms_total
        )
        if record.presentation_basis == "unknown" and measured is not None:
            raise ValueError("Unknown presentation cannot claim measured listened time")
    if (
        isinstance(record, PlaybackEnded)
        and record.end_reason in (EndReason.USER_NEXT, EndReason.USER_STOP, EndReason.USER_REPLACED)
        and record.caused_by_command_id is None
    ):
        raise ValueError(
            "User end reason requires effect correlation; reference validation also required"
        )
    if isinstance(record, DerivedListen) and not record.observation_ids:
        raise ValueError("Listen requires observations")
    if isinstance(record, Observation) and record.observation_kind not in (
        "detailed_listen",
        "aggregate",
        "playlist_snapshot",
    ):
        raise ValueError("Unknown observation kind")
    if isinstance(record, IdentityAssertion) and record.assertion_type not in (
        "same_recording",
        "different_recording",
        "live_relation",
        "remix_relation",
        "preferred_version",
        "retract",
    ):
        raise ValueError("Unknown assertion")
    if isinstance(record, IdentityAssertion) and (
        (record.assertion_type == "retract") != (record.retracts_assertion_id is not None)
    ):
        raise ValueError("Retraction requires a precise target; ordinary assertions cannot retract")
    if isinstance(record, IdentityRevision) and record.operation not in (
        "assign",
        "merge",
        "split",
        "redirect",
        "retire",
    ):
        raise ValueError("Unknown identity operation")
    if isinstance(record, IdentityRevision):
        anchors = tuple(item.representation_ref for item in record.assignments)
        if len(set(anchors)) != len(anchors) or set(anchors) != set(record.representation_refs):
            raise ValueError("Revision needs exactly one explicit assignment per affected anchor")
        if any(
            item.entity_id is not None and item.entity_id not in record.target_entity_ids
            for item in record.assignments
        ):
            raise ValueError("Anchor assignment target must be declared by revision")
        sources = tuple(item.source_entity_id for item in record.redirect_updates)
        if len(set(sources)) != len(sources):
            raise ValueError("At most one redirect update per source in atomic revision")
        if any(
            item.source_entity_id not in record.source_entity_ids
            or (
                item.target_entity_id is not None
                and item.target_entity_id not in record.target_entity_ids
            )
            for item in record.redirect_updates
        ):
            raise ValueError("Redirect endpoints must be declared by revision")
        redirects = {
            item.source_entity_id: item.target_entity_id for item in record.redirect_updates
        }
        for source in redirects:
            seen, target = set(), source
            while target in redirects and redirects[target] is not None:
                if target in seen:
                    raise ValueError("Identity redirect cycle")
                seen.add(target)
                target = redirects[target]
    if isinstance(record, LibraryMutation) and record.mutation_type not in (
        "LIBRARY_ITEM_ADDED",
        "LIBRARY_ITEM_REMOVED",
        "LIKE",
        "UNLIKE",
        "ARTIST_FOLLOWED",
        "ARTIST_UNFOLLOWED",
    ):
        raise ValueError("Unknown library mutation")
    if isinstance(record, PlaylistMutation):
        if record.mutation_type not in (
            "PLAYLIST_CREATED",
            "PLAYLIST_DELETED",
            "PLAYLIST_ITEM_ADDED",
            "PLAYLIST_ITEM_REMOVED",
            "PLAYLIST_ITEM_MOVED",
            "PLAYLIST_RENAMED",
            "PLAYLIST_SNAPSHOT",
            "PLAYLIST_RESOLVED",
        ):
            raise ValueError("Unknown playlist mutation")
        if record.mutation_type.startswith("PLAYLIST_ITEM_") and record.item_occurrence_id is None:
            raise ValueError("Playlist item mutation needs stable occurrence ID")
        if record.mutation_type == "PLAYLIST_SNAPSHOT" and not record.mutation_time_unknown:
            raise ValueError("Current snapshot cannot claim historical mutations")
        if record.mutation_type == "PLAYLIST_ITEM_ADDED" and record.representation_ref is None:
            raise ValueError("Added occurrence needs its representation")
        if record.mutation_type == "PLAYLIST_RESOLVED":
            if len(set(record.parent_revisions)) < 2 or record.mutation_time_unknown:
                raise ValueError(
                    "Committed resolution requires distinct branch parents and known commit time"
                )
        elif record.resolved_items or len(record.parent_revisions) > 1:
            raise ValueError("Only a resolution may declare multi-parent state")
        occurrences = tuple(item.item_occurrence_id for item in record.resolved_items)
        if len(set(occurrences)) != len(occurrences):
            raise ValueError("Resolved playlist occurrence IDs must be unique")
    if isinstance(record, ProviderPolicy):
        for item in fields(record):
            if item.name.startswith("may_") and getattr(record, item.name) not in (
                "allow",
                "deny",
                "conditional",
                "unknown",
            ):
                raise ValueError("Policy uses explicit permission states")
    if isinstance(record, LearningExclusion):
        if not record.event_ids and (record.from_utc is None or record.until_utc is None):
            raise ValueError("Exclusion requires event IDs or bounded time range")
        if (
            record.from_utc is not None
            and record.until_utc is not None
            and _utc(record.from_utc) >= _utc(record.until_utc)
        ):
            raise ValueError("Exclusion range must be nonempty, half-open")
    if isinstance(record, FeatureContext):
        if record.policy_mode != "current_permissions":
            raise ValueError("Historical replay cannot revive disallowed data")
        if _utc(record.knowledge_cutoff_utc) > _utc(record.as_of_utc):
            raise ValueError("Historical knowledge cutoff cannot exceed as_of")
    if isinstance(record, RecommendationSlate):
        candidates, eligible, final = map(
            set, (record.candidate_refs, record.eligible_refs, record.final_positions)
        )
        if not final <= eligible <= candidates or len(final) != len(record.final_positions):
            raise ValueError("Invalid slate support/positions")
        if len(candidates) != len(record.candidate_refs) or len(eligible) != len(
            record.eligible_refs
        ):
            raise ValueError("Support sets cannot contain duplicates")
        if record.selection_mode not in ("deterministic", "randomized"):
            raise ValueError("Unknown selection mode")
        if record.selection_mode == "randomized" and (
            record.sampling_policy_ref is None or record.constraint_snapshot_ref is None
        ):
            raise ValueError("Randomized slate needs reconstructible constrained selection")
    if isinstance(record, RecommendationImpression):
        if not 0 < record.propensity <= 1:
            raise ValueError("Selected candidate must have nonzero propensity")
        if record.exposure_state not in ("generated", "rendered", "visible", "interacted"):
            raise ValueError("Unknown exposure state")
        if record.propensity_semantics not in (
            "deterministic_support",
            "final_item_position_probability",
            "joint_slate_probability",
        ):
            raise ValueError("Probability unit must be explicit")
        if record.propensity_semantics == "deterministic_support" and record.propensity != 1:
            raise ValueError("Deterministic conditional support probability must be one")
    if isinstance(record, Outcome):
        if record.logical_play_id is None and record.target_ref is None:
            raise ValueError("Outcome requires a logical play or explicit preference target")
        if not record.supporting_event_ids:
            raise ValueError("Outcome requires supporting events")
        if record.label_class is LabelClass.EXCLUDED and record.excluded_reason is None:
            raise ValueError("Excluded outcome requires reason")


def _encode(record):
    result = _json_object(record.extensions_json)
    for item in fields(record):
        if item.name == "extensions_json":
            continue
        value = getattr(record, item.name)
        if isinstance(value, Record):
            value = _encode(value)
        elif isinstance(value, Enum):
            value = value.value
        elif isinstance(value, tuple):
            value = [_encode(member) if isinstance(member, Record) else member for member in value]
        result[item.name] = value
    return result


def encode(record: Record) -> str:
    if type(record) not in RECORD_TYPES:
        raise TypeError("Unknown record type")
    return json.dumps(
        {
            "record_type": type(record).__name__,
            "schema_version": CONTRACT_VERSION,
            "data": _encode(record),
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
    )


def _convert(value, annotation):
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is UnionType:
        if value is None and type(None) in args:
            return None
        return _convert(value, next(member for member in args if member is not type(None)))
    if origin is tuple:
        if not isinstance(value, list):
            raise TypeError("Expected JSON array")
        return tuple(_convert(member, args[0]) for member in value)
    if isinstance(annotation, type) and issubclass(annotation, Record):
        return _decode_data(annotation, value)
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return annotation(value)
    _check(value, annotation, "wire field")
    return value


def _decode_data(cls, data):
    if not isinstance(data, dict):
        raise TypeError("Expected record object")
    hints = _hints(cls)
    names = {item.name for item in fields(cls)} - {"extensions_json"}
    kwargs = {name: _convert(value, hints[name]) for name, value in data.items() if name in names}
    kwargs["extensions_json"] = json.dumps(
        {name: value for name, value in data.items() if name not in names}, allow_nan=False
    )
    return cls(**kwargs)


def decode(wire: str) -> Record:
    document = json.loads(
        wire, parse_constant=lambda _: _reject("non-finite JSON"), object_pairs_hook=_unique_object
    )
    if not isinstance(document, dict) or set(document) != {"record_type", "schema_version", "data"}:
        raise ValueError("Expected versioned wire envelope; envelope changes require new version")
    if (
        type(document["schema_version"]) is not int
        or document["schema_version"] != CONTRACT_VERSION
    ):
        raise ValueError(
            "Unsupported schema version: quarantine original bytes; no speculative upcast"
        )
    cls = _REGISTRY.get(document["record_type"])
    if cls is None:
        raise ValueError("Unknown record type: quarantine original bytes")
    return _decode_data(cls, document["data"])


def verified_user_next(command: UserCommand | None, end: PlaybackEnded) -> bool:
    """Necessary causal proof, never a taste label. No wall-time proximity inference."""
    return bool(
        command is not None
        and command.command_type is CommandType.NEXT
        and command.origin
        in (Origin.UI, Origin.KEYBOARD, Origin.MEDIA_KEY, Origin.REMOTE, Origin.EXTERNAL_REMOTE)
        and command.command_id == end.caused_by_command_id
        and command.target_playback_instance_id == end.playback_instance_id
        and command.envelope.device_id == end.envelope.device_id
        and end.end_reason is EndReason.USER_NEXT
        and end.technical_error_ref is None
    )


def validate_impression_attribution(
    impression: RecommendationImpression,
    request: RecommendationRequest | None,
    slate: RecommendationSlate | None,
    previous: RecommendationImpression | None = None,
) -> bool:
    """Check available joins; dangling attribution is false, contradictions fail.

    This does not claim visibility, validate sampling mathematics or label taste.
    Every changed slate revision requires a distinct immutable slate ID.
    """
    if previous is not None:
        before, after = _encode(previous), _encode(impression)
        for item in ("envelope", "exposure_state"):
            before.pop(item)
            after.pop(item)
        if before != after:
            raise ValueError("Exposure updates cannot change immutable impression selection")
    if request is None or slate is None:
        return False
    if not (
        impression.request_id == request.request_id == slate.request_id
        and impression.slate_id == slate.slate_id
        and impression.support_definition_ref == slate.support_definition_ref
        and impression.policy_version == request.policy_version
        and impression.feature_context == request.feature_context
    ):
        raise ValueError("Impression attribution/context mismatch")
    if (
        impression.position >= len(slate.final_positions)
        or slate.final_positions[impression.position] != impression.candidate_ref
    ):
        raise ValueError("Impression candidate/position is outside final slate")
    deterministic = slate.selection_mode == "deterministic"
    if deterministic != (impression.propensity_semantics == "deterministic_support"):
        raise ValueError("Probability semantics disagree with slate selection mode")
    return True
