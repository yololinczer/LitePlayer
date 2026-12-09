"""REC-CONTRACTS-0 certification: wire, causal proof and versioned label oracle.

The builder below is test-only. Thresholds here do not freeze recommendation
weights and it is never imported by the application.
"""

import importlib.util
import itertools
import json
import random
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from uuid import UUID

import pytest

from core import recommendation_contracts as c

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-10-26T10:00:00Z"
LATER = "2026-10-26T10:01:00Z"
DEVICE = c.uuid7()
INSTANCE = c.uuid7()
LOGICAL = c.uuid7()
COMMAND = c.uuid7()


def envelope(**changes):
    args = {
        "event_id": c.uuid7(),
        "device_id": DEVICE,
        "event_schema_version": 1,
        "app_version": "1.0.0rc1",
        "time": c.EventTime(
            wall_time_utc=NOW, utc_offset_at_event=300, timestamp_semantics="event_time"
        ),
        "known_at_utc": NOW,
        "learning_scope": c.LearningScope.NORMAL,
    }
    return c.EventEnvelope(**(args | changes))


def command(**changes):
    args = {
        "envelope": envelope(),
        "command_id": COMMAND,
        "command_type": c.CommandType.NEXT,
        "origin": c.Origin.UI,
        "target_playback_instance_id": INSTANCE,
    }
    return c.UserCommand(**(args | changes))


def ended(**changes):
    args = {
        "envelope": envelope(),
        "playback_instance_id": INSTANCE,
        "end_reason": c.EndReason.USER_NEXT,
        "final_position_ms": 12000,
        "listened_ms": 12000,
        "presentation_basis": "presented",
        "measurement_epoch_id": "presentation-1",
        "caused_by_command_id": COMMAND,
    }
    return c.PlaybackEnded(**(args | changes))


def feature_context(**changes):
    args = {
        "as_of_utc": NOW,
        "identity_mode": c.IdentityMode.HISTORICAL,
        "feature_builder_version": "certification-v1",
        "resolver_version": "r1",
        "identity_mapping_version": "m1",
        "outcome_builder_version": "certification-v1",
        "policy_version": "p1",
        "knowledge_cutoff_utc": NOW,
        "knowledge_replica_id": DEVICE,
        "knowledge_revision": 3,
    }
    return c.FeatureContext(**(args | changes))


def records():
    env = envelope()
    ctx = feature_context()
    shared = {"resolver_version": "r1", "identity_mapping_version": "m1"}
    return [
        env.time,
        env,
        c.IngestionReceipt(
            event_id=env.event_id, replica_id=DEVICE, known_at_utc=NOW, knowledge_revision=1
        ),
        c.AttentionFacts(muted=True, autoplay_depth=3),
        command(),
        c.PlaybackStarted(
            envelope=env,
            playback_instance_id=INSTANCE,
            representation_ref="anchor-1",
            trigger="user_selected",
            surface="recommendation_row",
            started_position_ms=0,
            logical_play_id=LOGICAL,
            attention=c.AttentionFacts(muted=False),
        ),
        c.PlaybackProgress(
            envelope=env,
            playback_instance_id=INSTANCE,
            measurement_epoch_id="e1",
            presented_media_ms_total=100,
            position_ms=120,
            presentation_basis="presented",
        ),
        c.PlaybackSeek(
            envelope=env,
            playback_instance_id=INSTANCE,
            from_position_ms=5000,
            to_position_ms=1000,
            direction="backward",
            caused_by_command_id=COMMAND,
        ),
        c.TechnicalPlaybackEvent(envelope=env, kind=c.TechnicalKind.SERVER_LOST),
        ended(),
        c.ProviderPayload(
            payload_id="payload-1",
            provider="example",
            provider_policy_version="p1",
            raw_provider_identity_json='{"id":"provider-item"}',
            raw_metadata_snapshot_json='{"title":"Original"}',
            partition_id="provider-example",
        ),
        c.Observation(
            envelope=env,
            observation_id="obs-1",
            source="lastfm_scrobble",
            idempotency_key="example:1",
            provenance_json='{"origin":"native:1"}',
            fidelity="provider_reported_end",
            observation_kind="detailed_listen",
        ),
        c.DerivedListen(
            listen_id="listen-1",
            builder_version="dedup-1",
            observation_ids=("obs-1",),
            canonical_start_utc=NOW,
            canonical_end_utc=LATER,
            confidence=0.8,
            learning_scope=c.LearningScope.NORMAL,
            identity_ref="entity-1",
            **shared,
            lineage_ref="lineage-1",
            built_at_utc=LATER,
        ),
        c.IdentityAssertion(
            envelope=env,
            assertion_id="assert-1",
            assertion_type="different_recording",
            left_anchor_ref="a",
            right_anchor_ref="b",
        ),
        c.IdentityAssignment(representation_ref="a", entity_id="new-a"),
        c.IdentityRedirect(source_entity_id="old", target_entity_id=None),
        c.IdentityRevision(
            envelope=env,
            revision_id="revision-1",
            operation="split",
            representation_refs=("a", "b"),
            source_entity_ids=("old",),
            target_entity_ids=("new-a", "new-b"),
            evidence_refs=("assert-1",),
            assignments=(
                c.IdentityAssignment(representation_ref="a", entity_id="new-a"),
                c.IdentityAssignment(representation_ref="b", entity_id=None),
            ),
            redirect_updates=(c.IdentityRedirect(source_entity_id="old", target_entity_id=None),),
            effective_at_utc=NOW,
            **shared,
        ),
        c.LibraryMutation(envelope=env, mutation_type="LIKE", target_ref="a"),
        c.PlaylistItem(item_occurrence_id="item-1", representation_ref="a"),
        c.PlaylistMutation(
            envelope=env,
            mutation_type="PLAYLIST_ITEM_ADDED",
            playlist_id="p",
            playlist_revision="rev-1",
            parent_revisions=(),
            item_occurrence_id="item-1",
            representation_ref="a",
        ),
        c.LearningExclusion(
            envelope=env, exclusion_id="exclude-1", from_utc=NOW, until_utc=LATER, event_ids=()
        ),
        c.ProviderPolicy(
            provider="example",
            provider_policy_version="p1",
            effective_at_utc=NOW,
            known_at_utc=NOW,
            **dict.fromkeys(
                (
                    "may_persist",
                    "may_use_for_personalization",
                    "may_use_for_training",
                    "may_use_cross_user",
                    "may_export",
                    "may_sync_cloud",
                ),
                "unknown",
            ),
        ),
        c.Lineage(
            artifact_id="artifact-1",
            artifact_kind="feature",
            input_refs=("obs-1",),
            partition_ids=("provider-example",),
            policy_versions=("p1",),
            feature_builder_version="f1",
            outcome_builder_version="o1",
            built_at_utc=NOW,
            input_manifest_ref="manifest-1",
            **shared,
        ),
        c.TrainingManifest(
            model_id="model-1",
            lineage_ref="lineage-1",
            training_data_partitions=("provider-example",),
            policy_versions=("p1",),
            feature_code_version="f1",
            outcome_builder_version="o1",
            training_timestamp_utc=NOW,
            input_manifest_ref="manifest-1",
            **shared,
        ),
        ctx,
        c.RecommendationRequest(
            envelope=env,
            request_id="request-1",
            surface="recommendation_row",
            objective_id="later",
            context_ref="context-1",
            model_version="model-1",
            policy_version="p1",
            feature_context=ctx,
        ),
        c.RecommendationSlate(
            envelope=env,
            slate_id="slate-1",
            request_id="request-1",
            candidate_refs=("a", "b"),
            eligible_refs=("a",),
            final_positions=("a",),
            selection_mode="deterministic",
            support_definition_ref="support-1",
        ),
        c.RecommendationImpression(
            envelope=env,
            impression_id="impression-1",
            slate_id="slate-1",
            request_id="request-1",
            candidate_ref="a",
            candidate_source="future",
            reason_code="future",
            position=0,
            scorer_version="s1",
            policy_version="p1",
            propensity=1.0,
            propensity_semantics="deterministic_support",
            exposure_state="generated",
            feature_context=ctx,
            support_definition_ref="support-1",
        ),
        c.Outcome(
            outcome_id="outcome-1",
            logical_play_id=LOGICAL,
            outcome_builder_version="certification-v1",
            label_class=c.LabelClass.EXCLUDED,
            confidence=1.0,
            supporting_event_ids=(env.event_id,),
            lineage_ref="lineage-1",
            built_at_utc=NOW,
            excluded_reason="SERVER_LOST",
        ),
    ]


@pytest.mark.parametrize("record", records(), ids=lambda record: type(record).__name__)
def test_all_wire_shapes_roundtrip_and_immutable(record):
    assert c.decode(c.encode(record)) == record
    with pytest.raises((FrozenInstanceError, AttributeError)):
        record.extensions_json = "{}"


def test_every_schema_has_an_example_and_export_is_current():
    assert {type(record) for record in records()} == set(c.RECORD_TYPES)
    spec = importlib.util.spec_from_file_location(
        "rec_schema_export", ROOT / "scripts/export_rec_contract_schemas.py"
    )
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    saved = json.loads(
        (ROOT / "docs/recommendations/contracts/schemas/contracts-v1.json").read_text()
    )
    assert saved == exporter.schema()
    assert set(saved["$defs"]) == {item.__name__ for item in c.RECORD_TYPES}


def test_forward_unknown_fields_roundtrip_at_all_object_levels():
    wire = json.loads(c.encode(ended()))
    wire["data"]["future_personal"] = {"provider": "remove-me", "values": [1, None]}
    wire["data"]["envelope"]["future"] = {"personal": "also-remove"}
    assert json.loads(c.encode(c.decode(json.dumps(wire)))) == wire


@pytest.mark.parametrize("bad_version", [0, 2, True, "1", None])
def test_unknown_schema_versions_never_silently_upcast(bad_version):
    wire = json.loads(c.encode(command()))
    wire["schema_version"] = bad_version
    with pytest.raises(ValueError):
        c.decode(json.dumps(wire))


def test_unknown_record_enum_event_schema_and_nonfinite_json_fail_closed():
    wire = json.loads(c.encode(command()))
    for changed in [
        dict(wire, record_type="FutureCommand"),
        dict(wire, data=wire["data"] | {"command_type": "SKIP"}),
        dict(
            wire,
            data=wire["data"]
            | {"envelope": wire["data"]["envelope"] | {"event_schema_version": 9}},
        ),
    ]:
        with pytest.raises(ValueError):
            c.decode(json.dumps(changed))
    with pytest.raises(ValueError):
        c.decode('{"record_type":"AttentionFacts","schema_version":1,"data":{"clock":NaN}}')


def test_uuid7_generation_fits_version_and_variant_without_clock_order_assumption(monkeypatch):
    ids = {c.uuid7() for _ in range(10000)}
    assert len(ids) == 10000
    assert all(
        UUID(value).version == 7 and UUID(value).variant == "specified in RFC 4122" for value in ids
    )
    monkeypatch.setattr(c.time, "time_ns", lambda: 1000_000_000)
    a = c.uuid7()
    monkeypatch.setattr(c.time, "time_ns", lambda: 900_000_000)
    b = c.uuid7()
    assert a != b  # wall clock rollback is representable, no monotonic claim


@pytest.mark.parametrize(
    "kwargs",
    [
        {"wall_time_utc": "2026-10-26T10:00:00"},
        {"wall_time_utc": "2026-10-26T10:00:00+05:00"},
        {"monotonic_time_ns": 2},
        {"utc_offset_at_event": 1000},
        {"clock_confidence": 1.1},
        {"uncertainty_ms": -1},
    ],
)
def test_time_does_not_invent_timezone_epoch_or_confidence(kwargs):
    with pytest.raises((ValueError, TypeError)):
        replace(envelope().time, **kwargs)


def test_unknown_provider_time_and_drift_are_preserved():
    unknown = c.EventTime(
        wall_time_utc=None,
        utc_offset_at_event=None,
        timestamp_semantics="imported_unknown",
        provider_original_timestamp="unparsed provider text",
    )
    assert c.decode(c.encode(unknown)) == unknown
    drifted = replace(
        envelope().time,
        clock_confidence=0.1,
        uncertainty_ms=300000,
        provider_original_timestamp="original provider end",
    )
    assert c.decode(c.encode(drifted)) == drifted


@pytest.mark.parametrize(
    "kwargs",
    [
        {"listened_ms": -1},
        {"listened_ms": True},
        {"listened_ms": 12, "presentation_basis": "unknown"},
        {"caused_by_command_id": None},
    ],
)
def test_false_precision_or_causal_user_reason_without_reference_rejected(kwargs):
    with pytest.raises((ValueError, TypeError)):
        ended(**kwargs)


def test_seek_is_a_fact_and_cannot_count_position_jump_as_presented_time():
    seek = next(row for row in records() if isinstance(row, c.PlaybackSeek))
    assert seek.direction == "backward"
    with pytest.raises(ValueError):
        replace(seek, direction="forward")
    with pytest.raises(ValueError):
        command(command_type=c.CommandType.SEEK)
    progress = next(row for row in records() if isinstance(row, c.PlaybackProgress))
    assert replace(progress, position_ms=100000).presented_media_ms_total == 100


def test_private_scope_muted_and_autoplay_are_observed_facts_not_labels():
    start = next(row for row in records() if isinstance(row, c.PlaybackStarted))
    start = replace(
        start,
        envelope=envelope(learning_scope=c.LearningScope.GUEST),
        attention=c.AttentionFacts(muted=True, autoplay_depth=100),
    )
    wire = json.loads(c.encode(start))["data"]
    assert "attention_state" not in wire and "disliked" not in wire
    assert wire["attention"]["muted"] is True


def test_causal_proof_requires_effect_target_type_user_origin_and_execution_device():
    cmd, end = command(), ended()
    assert c.verified_user_next(cmd, end)
    assert not c.verified_user_next(None, end)
    for altered in [
        replace(cmd, command_id=c.uuid7()),
        replace(cmd, command_type=c.CommandType.STOP),
        replace(cmd, target_playback_instance_id=c.uuid7()),
        replace(cmd, origin=c.Origin.SYSTEM),
        replace(cmd, envelope=envelope(device_id=c.uuid7())),
    ]:
        assert not c.verified_user_next(altered, end)
    assert not c.verified_user_next(cmd, replace(end, technical_error_ref="network-lost"))
    assert not c.verified_user_next(cmd, replace(end, end_reason=c.EndReason.SOURCE_ERROR))


TECHNICAL_ENDS = {
    c.EndReason.SOURCE_UNAVAILABLE,
    c.EndReason.SOURCE_ERROR,
    c.EndReason.BACKEND_ERROR,
    c.EndReason.OUTPUT_LOST,
    c.EndReason.SERVER_LOST,
    c.EndReason.APP_SHUTDOWN,
    c.EndReason.OS_SUSPEND,
    c.EndReason.SLEEP_TIMER,
    c.EndReason.DRM_REGION_FAILURE,
    c.EndReason.RECOVERY_FAILED,
}


def certification_outcome(
    cmd,
    end,
    *,
    trigger="unknown",
    duration_ms=None,
    contaminated=False,
    attention="unknown",
    fatigue=False,
    scope=None,
    burst=False,
    technical_events=(),
    checkpoints=(),
    gap=False,
):
    """certification-v1: an oracle for frozen invariants, no shipped weights."""
    scopes = [
        record.envelope.learning_scope
        for record in (cmd, end, *technical_events, *checkpoints)
        if record is not None
    ]
    if scope is not None:
        scopes.append(scope)
    if any(value is not c.LearningScope.NORMAL for value in scopes) or burst or contaminated:
        return c.LabelClass.EXCLUDED
    if end is None:
        return c.LabelClass.CENSORED
    if gap:
        return c.LabelClass.EXCLUDED
    if any(
        event.playback_instance_id in (None, end.playback_instance_id)
        and event.kind
        not in (
            c.TechnicalKind.BUFFERING_STARTED,
            c.TechnicalKind.BUFFERING_ENDED,
            c.TechnicalKind.RECOVERY_SUCCEEDED,
        )
        for event in technical_events
    ):
        return c.LabelClass.EXCLUDED
    totals, epochs = {}, set()
    for point in checkpoints:
        if point.playback_instance_id != end.playback_instance_id:
            continue
        epoch, total = point.measurement_epoch_id, point.presented_media_ms_total
        if total is None or total < totals.get(epoch, 0):
            return c.LabelClass.EXCLUDED
        totals[epoch] = total
        epochs.add(epoch)
    if len(epochs) > 1 or (
        totals
        and (
            end.measurement_epoch_id not in totals
            or (end.listened_ms is not None and end.listened_ms < totals[end.measurement_epoch_id])
        )
    ):
        return c.LabelClass.EXCLUDED
    if end.end_reason in TECHNICAL_ENDS or end.technical_error_ref:
        return c.LabelClass.EXCLUDED
    if c.verified_user_next(cmd, end):
        return c.LabelClass.PASSIVE if fatigue else c.LabelClass.WEAK_NEGATIVE
    if end.end_reason not in (
        c.EndReason.NATURAL_END,
        c.EndReason.AUTOPLAY_TRANSITION,
        c.EndReason.QUEUE_TRANSITION,
    ):
        return c.LabelClass.UNATTRIBUTED
    fraction = (
        end.listened_ms / duration_ms
        if duration_ms is not None
        and duration_ms > 0
        and end.listened_ms is not None
        and end.presentation_basis == "presented"
        else None
    )
    if (
        trigger == "user_selected"
        and fraction is not None
        and fraction >= 0.8
        and attention == "audible"
        and not fatigue
    ):
        return c.LabelClass.WEAK_POSITIVE
    return c.LabelClass.PASSIVE


# Exhaustive truth table covers all seven required dimensions. Expected rows
# use explicit evidence predicates; raw end reason alone never makes a negative.
TRUTH_ROWS = list(
    itertools.product(
        ("user_selected", "autoplay", "restore"),
        ("matched", "missing", "wrong_target", "system"),
        ("NATURAL_END", "USER_NEXT", "SOURCE_ERROR", "UNATTRIBUTED", "missing"),
        (0.05, 0.95),
        (False, True),
        ("audible", "muted", "unknown"),
        (False, True),
    )
)


@pytest.mark.parametrize("trigger,proof,reason,fraction,technical,attention,fatigue", TRUTH_ROWS)
def test_versioned_outcome_truth_table(
    trigger, proof, reason, fraction, technical, attention, fatigue
):
    cmd = {
        "matched": command(),
        "missing": None,
        "wrong_target": command(target_playback_instance_id="other"),
        "system": command(origin=c.Origin.SYSTEM),
    }[proof]
    end = (
        None
        if reason == "missing"
        else ended(end_reason=c.EndReason(reason), listened_ms=int(fraction * 100000))
    )
    if technical or reason == "SOURCE_ERROR":
        expected = c.LabelClass.EXCLUDED
    elif reason == "missing":
        expected = c.LabelClass.CENSORED
    elif reason == "USER_NEXT" and proof == "matched":
        expected = c.LabelClass.PASSIVE if fatigue else c.LabelClass.WEAK_NEGATIVE
    elif reason in ("USER_NEXT", "UNATTRIBUTED"):
        expected = c.LabelClass.UNATTRIBUTED
    elif trigger == "user_selected" and fraction == 0.95 and attention == "audible" and not fatigue:
        expected = c.LabelClass.WEAK_POSITIVE
    else:
        expected = c.LabelClass.PASSIVE
    assert (
        certification_outcome(
            cmd,
            end,
            trigger=trigger,
            duration_ms=100000,
            contaminated=technical,
            attention=attention,
            fatigue=fatigue,
        )
        is expected
    )


def test_1000_generated_command_effect_sequences_never_blame_technical_failure():
    rng = random.Random(74031)
    for index in range(1000):
        cmd = command(command_id=c.uuid7(), target_playback_instance_id=INSTANCE)
        # Unexecuted, delayed, superseded, wrong-instance and multiple effects
        # all coexist with technical ends. Command existence is never its effect.
        pending = [replace(cmd, command_id=c.uuid7()) for _ in range(rng.randrange(4))]
        for failure in rng.sample(list(TECHNICAL_ENDS), k=rng.randrange(1, 4)):
            effect = ended(
                end_reason=failure,
                caused_by_command_id=rng.choice([None, cmd.command_id]),
                technical_error_ref=f"failure-{index}",
            )
            assert not c.verified_user_next(cmd, effect)
            assert certification_outcome(cmd, effect) is c.LabelClass.EXCLUDED
        successful = ended(caused_by_command_id=cmd.command_id)
        tech = c.TechnicalPlaybackEvent(
            envelope=envelope(),
            kind=rng.choice(
                (
                    c.TechnicalKind.STALL_DETECTED,
                    c.TechnicalKind.SERVER_LOST,
                    c.TechnicalKind.RECOVERY_FAILED,
                    c.TechnicalKind.OUTPUT_LOST,
                )
            ),
            playback_instance_id=INSTANCE if index % 2 else None,
        )
        assert (
            certification_outcome(cmd, successful, technical_events=(tech,))
            is c.LabelClass.EXCLUDED
        )
        superseding = command(command_id=c.uuid7(), supersedes_command_id=cmd.command_id)
        assert not c.verified_user_next(superseding, successful)
        assert not c.verified_user_next(cmd, replace(successful, playback_instance_id=c.uuid7()))
        assert c.verified_user_next(cmd, successful)
        assert all(not c.verified_user_next(unexecuted, successful) for unexecuted in pending)
        assert certification_outcome(cmd, None) is c.LabelClass.CENSORED


@pytest.mark.parametrize("reason", TECHNICAL_ENDS)
def test_every_technical_end_is_excluded_even_with_matching_next(reason):
    assert certification_outcome(command(), ended(end_reason=reason)) is c.LabelClass.EXCLUDED


def test_scope_burst_and_missing_end_cannot_become_taste_negatives():
    for scope in (c.LearningScope.PRIVATE, c.LearningScope.GUEST, c.LearningScope.DO_NOT_LEARN):
        assert certification_outcome(command(), ended(), scope=scope) is c.LabelClass.EXCLUDED
    assert certification_outcome(command(), ended(), burst=True) is c.LabelClass.EXCLUDED
    assert certification_outcome(command(), None) is c.LabelClass.CENSORED


def test_unknown_policy_and_invalid_impression_propensity_fail_closed_shape():
    policy = next(row for row in records() if isinstance(row, c.ProviderPolicy))
    assert policy.may_use_for_training == "unknown"
    with pytest.raises(ValueError):
        replace(policy, may_use_for_training="yes")
    impression = next(row for row in records() if isinstance(row, c.RecommendationImpression))
    assert impression.exposure_state == "generated"
    for propensity in (0.0, -0.1, 1.1, float("nan")):
        with pytest.raises((ValueError, TypeError)):
            replace(impression, propensity=propensity)
    with pytest.raises(ValueError):
        replace(impression, propensity=0.5)
    slate = next(row for row in records() if isinstance(row, c.RecommendationSlate))
    with pytest.raises(ValueError):
        replace(slate, final_positions=("b",))
    with pytest.raises(ValueError):
        replace(slate, selection_mode="randomized")


def test_feature_context_does_not_revive_past_policies_or_future_knowledge():
    with pytest.raises(ValueError):
        feature_context(knowledge_cutoff_utc=LATER)
    with pytest.raises(ValueError):
        feature_context(policy_mode="historical_permissions")


def test_review_regression_negative_counter_unknown_measurement_and_scope():
    point = next(row for row in records() if isinstance(row, c.PlaybackProgress))
    with pytest.raises(ValueError):
        replace(point, presented_media_ms_total=-1)
    wire = json.loads(c.encode(point))
    wire["data"]["presented_media_ms_total"] = -1
    with pytest.raises(ValueError):
        c.decode(json.dumps(wire))
    private_end = ended(envelope=envelope(learning_scope=c.LearningScope.PRIVATE))
    assert certification_outcome(command(), private_end) is c.LabelClass.EXCLUDED
    for basis, listened in [("unknown", None), ("software_timeline", 90000)]:
        unknown = ended(
            end_reason=c.EndReason.NATURAL_END, listened_ms=listened, presentation_basis=basis
        )
        assert (
            certification_outcome(
                None, unknown, trigger="user_selected", duration_ms=100000, attention="audible"
            )
            is c.LabelClass.PASSIVE
        )
    assert (
        certification_outcome(None, ended(end_reason=c.EndReason.NATURAL_END))
        is c.LabelClass.PASSIVE
    )


def test_review_measurement_histories_never_become_negative_or_false_completion():
    point = c.PlaybackProgress(
        envelope=envelope(),
        playback_instance_id=INSTANCE,
        measurement_epoch_id="presentation-1",
        presented_media_ms_total=100,
        position_ms=100,
        presentation_basis="presented",
    )
    end = ended()
    # Repeated overlapping checkpoints are cumulative, not independent listens.
    assert (
        certification_outcome(command(), end, checkpoints=(point, point))
        is c.LabelClass.WEAK_NEGATIVE
    )
    for history in (
        (point, replace(point, presented_media_ms_total=99)),
        (point, replace(point, measurement_epoch_id="reset-epoch")),
        (point, replace(point, presented_media_ms_total=None, presentation_basis="unknown")),
        (replace(point, presented_media_ms_total=15000),),
    ):
        assert certification_outcome(command(), end, checkpoints=history) is c.LabelClass.EXCLUDED
    assert certification_outcome(command(), end, gap=True) is c.LabelClass.EXCLUDED
    assert certification_outcome(command(), None, gap=True) is c.LabelClass.CENSORED
    private_point = replace(point, envelope=envelope(learning_scope=c.LearningScope.GUEST))
    assert (
        certification_outcome(command(), end, checkpoints=(private_point,)) is c.LabelClass.EXCLUDED
    )
    unrelated = c.TechnicalPlaybackEvent(
        envelope=envelope(),
        kind=c.TechnicalKind.SOURCE_ERROR,
        playback_instance_id="other-instance",
    )
    assert (
        certification_outcome(command(), end, technical_events=(unrelated,))
        is c.LabelClass.WEAK_NEGATIVE
    )


def test_unknown_volume_definition_is_not_audibility_evidence():
    facts = c.AttentionFacts(volume_bucket=3, volume_definition_ref=None, muted=None)
    assert c.decode(c.encode(facts)) == facts
    # Unknown bucket is retained but cannot turn the conservative attention
    # default into an audible label. A future builder must resolve this ref.
    end = ended(end_reason=c.EndReason.NATURAL_END, listened_ms=95000)
    assert (
        certification_outcome(None, end, trigger="user_selected", duration_ms=100000)
        is c.LabelClass.PASSIVE
    )
    assert replace(facts, volume_definition_ref="volume-buckets-app1-v1").volume_definition_ref


def test_duplicate_json_keys_cannot_change_the_interpreted_fact():
    wire = c.encode(command())
    wire = wire.replace('"command_type": "NEXT"', '"command_type":"STOP","command_type":"NEXT"')
    with pytest.raises(ValueError, match="Duplicate"):
        c.decode(wire)
    with pytest.raises(ValueError, match="Duplicate"):
        c.AttentionFacts(extensions_json='{"provider":"a","provider":"b"}')


def test_split_wire_preserves_explicit_assignment_and_redirect_clear():
    revision = next(row for row in records() if isinstance(row, c.IdentityRevision))
    restored = c.decode(c.encode(revision))
    assert {item.representation_ref: item.entity_id for item in restored.assignments} == {
        "a": "new-a",
        "b": None,
    }
    assert restored.redirect_updates[0].target_entity_id is None
    with pytest.raises(ValueError):
        replace(revision, assignments=())
    with pytest.raises(ValueError):
        replace(revision, assignments=(revision.assignments[0], revision.assignments[0]))
    with pytest.raises(ValueError):
        replace(
            revision,
            assignments=(
                c.IdentityAssignment(representation_ref="a", entity_id="undeclared"),
                revision.assignments[1],
            ),
        )


def test_assertion_retractions_require_exact_reference():
    assertion = next(row for row in records() if isinstance(row, c.IdentityAssertion))
    with pytest.raises(ValueError):
        replace(assertion, assertion_type="retract")
    with pytest.raises(ValueError):
        replace(assertion, retracts_assertion_id="unrelated")
    assert (
        c.decode(
            c.encode(
                replace(
                    assertion,
                    assertion_type="retract",
                    retracts_assertion_id=assertion.assertion_id,
                )
            )
        ).retracts_assertion_id
        == assertion.assertion_id
    )


def test_playlist_resolution_wire_has_all_parents_and_ordered_occurrences():
    mutation = next(row for row in records() if isinstance(row, c.PlaylistMutation))
    with pytest.raises(ValueError):
        replace(mutation, representation_ref=None)
    items = (
        c.PlaylistItem(item_occurrence_id="first", representation_ref="same-track"),
        c.PlaylistItem(item_occurrence_id="second", representation_ref="same-track"),
    )
    resolution = replace(
        mutation,
        mutation_type="PLAYLIST_RESOLVED",
        parent_revisions=("left", "right"),
        resolved_items=items,
    )
    assert c.decode(c.encode(resolution)).resolved_items == items
    with pytest.raises(ValueError):
        replace(resolution, parent_revisions=("left",))
    with pytest.raises(ValueError):
        replace(resolution, resolved_items=(items[0], items[0]))


def test_impression_cross_record_attribution_and_exposure_are_immutable():
    rows = records()
    impression = next(row for row in rows if isinstance(row, c.RecommendationImpression))
    request = next(row for row in rows if isinstance(row, c.RecommendationRequest))
    slate = next(row for row in rows if isinstance(row, c.RecommendationSlate))
    assert c.validate_impression_attribution(impression, request, slate)
    assert not c.validate_impression_attribution(impression, None, slate)
    assert not c.validate_impression_attribution(impression, request, None)
    for changes in [
        {"candidate_ref": "b"},
        {"position": 1},
        {"request_id": "other"},
        {"slate_id": "other"},
        {"support_definition_ref": "other"},
        {"feature_context": replace(impression.feature_context, resolver_version="future")},
        {"propensity": 0.5, "propensity_semantics": "final_item_position_probability"},
    ]:
        with pytest.raises(ValueError):
            c.validate_impression_attribution(replace(impression, **changes), request, slate)
    visible = replace(impression, exposure_state="visible", envelope=envelope())
    assert c.validate_impression_attribution(visible, request, slate, previous=impression)
    with pytest.raises(ValueError):
        c.validate_impression_attribution(
            replace(visible, score=1.0), request, slate, previous=impression
        )
    randomized = replace(
        slate,
        selection_mode="randomized",
        sampling_policy_ref="sampling-v1",
        constraint_snapshot_ref="constraints-v1",
    )
    with pytest.raises(ValueError):
        c.validate_impression_attribution(impression, request, randomized)
    sampled = replace(
        impression, propensity=0.5, propensity_semantics="final_item_position_probability"
    )
    assert c.validate_impression_attribution(sampled, request, randomized)


def certification_explicit_preference(cmd, mutation=None):
    """Independent explicit preference evidence, not a playback reclassification."""
    if cmd.envelope.learning_scope is not c.LearningScope.NORMAL:
        return c.LabelClass.EXCLUDED
    if cmd.origin not in (
        c.Origin.UI,
        c.Origin.KEYBOARD,
        c.Origin.MEDIA_KEY,
        c.Origin.REMOTE,
        c.Origin.EXTERNAL_REMOTE,
    ):
        return c.LabelClass.UNATTRIBUTED
    if cmd.target_ref is None:
        return c.LabelClass.UNATTRIBUTED
    if cmd.command_type in (c.CommandType.NEVER_RECOMMEND, c.CommandType.LESS_LIKE_THIS):
        return c.LabelClass.STRONG_NEGATIVE
    if cmd.command_type is c.CommandType.NOT_NOW:
        return c.LabelClass.PASSIVE
    if (
        cmd.command_type is c.CommandType.LIKE
        and mutation is not None
        and mutation.envelope.learning_scope is c.LearningScope.NORMAL
        and mutation.mutation_type == "LIKE"
        and mutation.envelope.device_id == cmd.envelope.device_id
        and mutation.caused_by_command_id == cmd.command_id
        and mutation.target_ref == cmd.target_ref
    ):
        return c.LabelClass.STRONG_POSITIVE
    return c.LabelClass.UNATTRIBUTED


def test_explicit_preferences_outside_playback_have_target_and_versioned_outcomes():
    like = command(
        command_type=c.CommandType.LIKE, target_ref="anchor-1", target_playback_instance_id=None
    )
    mutation = c.LibraryMutation(
        envelope=envelope(),
        mutation_type="LIKE",
        target_ref="anchor-1",
        caused_by_command_id=like.command_id,
    )
    assert certification_explicit_preference(like, mutation) is c.LabelClass.STRONG_POSITIVE
    assert certification_explicit_preference(like) is c.LabelClass.UNATTRIBUTED
    foreign = replace(mutation, envelope=envelope(device_id=c.uuid7()))
    assert certification_explicit_preference(like, foreign) is c.LabelClass.UNATTRIBUTED
    assert (
        certification_explicit_preference(like, replace(mutation, target_ref="other"))
        is c.LabelClass.UNATTRIBUTED
    )
    assert (
        certification_explicit_preference(
            replace(like, command_type=c.CommandType.UNLIKE), mutation
        )
        is c.LabelClass.UNATTRIBUTED
    )
    assert (
        certification_explicit_preference(replace(like, command_type=c.CommandType.NOT_NOW))
        is c.LabelClass.PASSIVE
    )
    for kind in (c.CommandType.NEVER_RECOMMEND, c.CommandType.LESS_LIKE_THIS):
        assert (
            certification_explicit_preference(replace(like, command_type=kind))
            is c.LabelClass.STRONG_NEGATIVE
        )
    outcome = c.Outcome(
        outcome_id=c.uuid7(),
        logical_play_id=None,
        target_ref="anchor-1",
        outcome_builder_version="certification-v1",
        label_class=c.LabelClass.STRONG_POSITIVE,
        confidence=1.0,
        supporting_event_ids=(mutation.envelope.event_id,),
        lineage_ref="lineage-preference",
        built_at_utc=NOW,
    )
    assert c.decode(c.encode(outcome)) == outcome
    with pytest.raises(ValueError):
        replace(outcome, target_ref=None)
    # A source error stays excluded even if a separate explicit preference exists.
    assert (
        certification_outcome(like, ended(end_reason=c.EndReason.SOURCE_ERROR))
        is c.LabelClass.EXCLUDED
    )
