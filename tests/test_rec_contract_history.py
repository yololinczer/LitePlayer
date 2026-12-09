"""Executable history/privacy/replay contract examples, not runtime certification.

Assertions use fixed adversarial facts and explicit expected results. The adjacent
oracle is deliberately independent of application code and never records playback.
"""

import json
from copy import deepcopy
from dataclasses import FrozenInstanceError

import pytest
from rec_contract_reference import (
    Conflict,
    History,
    Identity,
    Observations,
    Privacy,
    interval,
    stable_id,
)
from rec_contract_reference import (
    derive_listens as reference_derive_listens,
)


def observation(source="native", event_id="play-1", **overrides):
    value = {
        "subject": "alice",
        "source": source,
        "source_account_id": "main-account",
        "source_event_id": event_id,
        "representation": "provider:track-1",
        "time": 100,
        "timestamp_semantics": "play_started_at",
        "duration": 180,
        "clock_confidence": "trusted",
        "fidelity": "native_liteplayer",
        "origin_namespace": "liteplayer:alice:device-1",
        "origin_trusted": True,
    }
    value.update(overrides)
    if event_id is None:
        value.pop("source_event_id")
    return value


def setup_history():
    identity = Identity()
    identity.publish({"rep:a": "recording:A", "rep:b": "recording:B"}, known_at=0, version="m1")
    return identity, History(identity)


def add(history, fid, *, kind="play", occurred_at=10, known_at=10, **kwargs):
    history.append(
        fid,
        subject="alice",
        representation="rep:a",
        kind=kind,
        occurred_at=occurred_at,
        known_at=known_at,
        **kwargs,
    )


def derive_listens(store, *, as_of, **kwargs):
    return reference_derive_listens(
        store,
        as_of=as_of,
        knowledge_revision=kwargs.pop("knowledge_revision", store.receipt_sequence),
        **kwargs,
    )


def features(
    history,
    as_of,
    *,
    entity="recording:A",
    mode="identity_as_known_at_T",
    revision=None,
    knowledge_cutoff=None,
):
    return history.features(
        entity,
        subject="alice",
        as_of=as_of,
        identity_mode=mode,
        knowledge_revision=history.receipt_sequence if revision is None else revision,
        knowledge_cutoff=knowledge_cutoff,
    )


def test_reimport_same_source_id_is_idempotent_even_new_batch_or_key_order():
    store = Observations()
    raw = observation()
    oid = store.import_record(raw, known_at=100, batch_id="batch-one")
    assert (
        store.import_record(dict(reversed(list(raw.items()))), known_at=999, batch_id="batch-two")
        == oid
    )
    assert len(store.rows) == 1
    assert store.rows[oid]["known_at"] == 100
    # Caller mutation must not rewrite the immutable fact.
    raw["time"] = 888
    assert store.rows[oid]["fact"]["time"] == 100


def test_source_id_collision_is_not_silently_rewritten_or_double_counted():
    store = Observations()
    oid = store.import_record(observation(), known_at=1)
    with pytest.raises(Conflict, match="collision"):
        store.import_record(observation(time=200), known_at=2)
    assert list(store.rows) == [oid]
    assert store.rows[oid]["fact"]["time"] == 100


def test_content_hash_fallback_and_source_namespace():
    store = Observations()
    one = store.import_record(observation(event_id=None), known_at=1)
    assert store.import_record(observation(event_id=None), known_at=5) == one
    two = store.import_record(observation(event_id=None, time=400), known_at=5)
    three = store.import_record(observation(source="lastfm", event_id=None), known_at=5)
    assert len({one, two, three}) == len(store.rows) == 3


def test_same_listen_three_sources_retains_three_facts_and_provenance():
    store = Observations()
    native = store.import_record(observation(origin_play_id="native-origin-42"), known_at=1)
    provider = store.import_record(
        observation(
            "spotify", "sp-1", origin_play_id="native-origin-42", fidelity="provider_export"
        ),
        known_at=2,
    )
    scrobble = store.import_record(
        observation(
            "lastfm",
            "lf-1",
            origin_play_id="native-origin-42",
            fidelity="lastfm_scrobble",
            time=280,
            timestamp_semantics="provider_reported_end",
        ),
        known_at=3,
    )
    listens = derive_listens(store, as_of=3)
    assert len(store.rows) == 3
    assert len(listens) == 1
    assert set(listens[0]["observation_ids"]) == {native, provider, scrobble}
    assert listens[0]["builder_version"] == "oracle-dedup-1"
    assert store.rows[scrobble]["fact"]["timestamp_semantics"] == "provider_reported_end"


def test_start_and_end_timestamp_semantics_can_correlate_without_rewriting_raw_time():
    store = Observations()
    store.import_record(observation(), known_at=1)
    end = observation("lastfm", "lf-1", time=280, timestamp_semantics="provider_reported_end")
    store.import_record(end, known_at=1)
    assert interval(end) == (100, 280)
    assert len(derive_listens(store, as_of=1)) == 1
    assert end["time"] == 280


@pytest.mark.parametrize(
    "change",
    [
        {"time": 101},  # overlap alone does not establish one occurrence
        {"timestamp_semantics": "imported_unknown"},
        {"clock_confidence": "uncertain"},
        {"duration": None},
        {"representation": "provider:different-live-recording"},
    ],
)
def test_uncertainty_is_not_collapsed_into_duplicate_listen(change):
    store = Observations()
    store.import_record(observation(), known_at=1)
    store.import_record(observation("lastfm", "lf-1", **change), known_at=1)
    assert len(derive_listens(store, as_of=1)) == 2


def test_true_replay_five_minutes_apart_is_two_listens():
    store = Observations()
    store.import_record(observation(origin_play_id="occurrence-1"), known_at=1)
    store.import_record(
        observation(event_id="play-2", time=400, origin_play_id="occurrence-2"), known_at=1
    )
    assert len(derive_listens(store, as_of=1)) == 2


def test_repeated_clock_or_intermediate_scrobble_cannot_bridge_true_replays():
    store = Observations()
    store.import_record(observation(origin_play_id="occurrence-1"), known_at=1)
    store.import_record(observation(event_id="play-2", origin_play_id="occurrence-2"), known_at=1)
    store.import_record(observation("lastfm", "bridge"), known_at=1)
    listens = derive_listens(store, as_of=1)
    assert len(listens) == 2
    assert sorted(len(item["observation_ids"]) for item in listens) == [1, 2]


def test_aggregate_observation_never_manufactures_individual_listens():
    store = Observations()
    store.import_record(observation(kind="aggregate", play_count=500), known_at=1)
    assert len(store.rows) == 1
    assert derive_listens(store, as_of=1) == ()


def test_late_import_not_available_in_past_dedup():
    store = Observations()
    store.import_record(observation(), known_at=200)
    assert derive_listens(store, as_of=199) == ()
    assert len(derive_listens(store, as_of=200)) == 1


def test_merge_redirect_split_rebuilds_without_editing_old_revisions():
    identity, history = setup_history()
    add(history, "a")
    history.append(
        "b", subject="alice", representation="rep:b", kind="play", occurred_at=10, known_at=10
    )
    before = deepcopy(identity.revisions)
    identity.publish(
        {"rep:a": "recording:A", "rep:b": "recording:A"},
        known_at=20,
        version="m2",
        redirects={"recording:B": "recording:A"},
    )
    assert dict(identity.revisions[-1].redirects) == {"recording:B": "recording:A"}
    assert features(history, 15)["plays"] == 1
    assert features(history, 25)["plays"] == 2
    identity.publish({"rep:a": "recording:A", "rep:b": "recording:B"}, known_at=30, version="m3")
    assert features(history, 35)["plays"] == 1
    assert features(history, 25)["plays"] == 2
    assert identity.revisions[:1] == before
    assert history.facts["b"]["representation"] == "rep:b"
    with pytest.raises(FrozenInstanceError):
        identity.revisions[0].mapping_version = "rewritten"


def test_historical_and_explicit_latest_identity_use_same_feature_path():
    identity, history = setup_history()
    add(history, "old")
    identity.publish({"rep:a": "recording:B", "rep:b": "recording:B"}, known_at=50, version="m2")
    assert features(history, 20)["plays"] == 1
    latest = features(history, 20, entity="recording:B", mode="latest_identity_applied_to_past")
    assert latest["plays"] == 1
    assert latest["identity_mapping_version"] == "m2"
    assert features(history, 20, entity="recording:B")["plays"] == 0
    with pytest.raises(ValueError, match="explicit identity"):
        features(history, 20, mode="automatic")


def test_stable_representation_assertion_survives_resolver_changes():
    identity, _history = setup_history()
    identity.assert_different("alice", "rep:a", "rep:b", known_at=15)
    identity.publish({"rep:a": "new:A", "rep:b": "new:B"}, known_at=20, version="m2")
    with pytest.raises(Conflict, match="user different_recording"):
        identity.publish({"rep:a": "new:C", "rep:b": "new:C"}, known_at=30, version="m3")
    assert len(identity.revisions) == 2
    assert identity.assertions[0].left == "rep:a"


def test_identity_redirect_cycles_and_mapping_version_reuse_rejected():
    identity, _history = setup_history()
    with pytest.raises(Conflict, match="cycle"):
        identity.publish({}, known_at=20, version="bad", redirects={"A": "B", "B": "A"})
    with pytest.raises(Conflict, match="immutable"):
        identity.publish({}, known_at=20, version="m1")


def test_user_different_assertion_cannot_be_bypassed_by_redirect_indirection():
    identity, _history = setup_history()
    identity.assert_different("alice", "rep:a", "rep:b", known_at=15)
    with pytest.raises(Conflict, match="user different_recording"):
        identity.publish(
            {"rep:a": "recording:A", "rep:b": "recording:B"},
            known_at=20,
            version="m2",
            redirects={"recording:B": "recording:A"},
        )


def test_redirect_resolution_applies_in_selected_revision_only():
    identity, _history = setup_history()
    identity.publish(
        {"rep:a": "recording:A", "rep:b": "recording:B"},
        known_at=20,
        version="m2",
        redirects={"recording:B": "recording:A"},
    )
    assert (
        identity.resolve(
            "rep:b",
            as_of=10,
            mode="identity_as_known_at_T",
            knowledge_revision=identity.receipt_sequence,
        )
        == "recording:B"
    )
    assert (
        identity.resolve(
            "rep:b",
            as_of=20,
            mode="identity_as_known_at_T",
            knowledge_revision=identity.receipt_sequence,
        )
        == "recording:A"
    )


def test_provider_disappearance_metadata_mutation_and_local_file_move_keep_anchor():
    identity = Identity()
    fingerprint = "sha256:content-identity"
    identity.publish(
        {fingerprint: "recording:A", "provider:item": "recording:A"}, known_at=0, version="m1"
    )
    mutable_locations = {fingerprint: "/old/file.flac"}
    mutable_locations[fingerprint] = "/new/renamed.flac"
    mutable_catalog = {"provider:item": {"title": "Old title", "available": True}}
    mutable_catalog["provider:item"] = {"title": "Corrected title", "available": False}
    assert (
        identity.resolve(
            fingerprint,
            as_of=100,
            mode="identity_as_known_at_T",
            knowledge_revision=identity.receipt_sequence,
        )
        == "recording:A"
    )
    assert (
        identity.resolve(
            "provider:item",
            as_of=100,
            mode="identity_as_known_at_T",
            knowledge_revision=identity.receipt_sequence,
        )
        == "recording:A"
    )
    assert stable_id("recording", "A") == stable_id("recording", "A")
    assert stable_id("recording", "A") != stable_id("recording", "B")


@pytest.mark.parametrize(
    "kind, kwargs, expected",
    [
        ("play", {}, (1, False, ())),
        ("like", {}, (0, True, ())),
        ("playlist_add", {"playlist": "curated"}, (0, False, ("curated",))),
    ],
)
def test_all_feature_families_enforce_both_occurred_and_known_time(kind, kwargs, expected):
    _identity, history = setup_history()
    add(history, "old-late-import", kind=kind, occurred_at=5, known_at=50, **kwargs)
    add(history, "future-event", kind=kind, occurred_at=60, known_at=10, **kwargs)
    before = features(history, 20)
    assert (before["plays"], before["liked"], before["playlists"]) == (0, False, ())
    visible = features(history, 50)
    assert (visible["plays"], visible["liked"], visible["playlists"]) == expected
    assert visible["supporting_fact_ids"] == ("old-late-import",)


def test_playlist_replay_like_removal_and_unknown_import_time():
    _identity, history = setup_history()
    add(history, "like", kind="like", occurred_at=10, known_at=10)
    add(history, "unlike", kind="unlike", occurred_at=30, known_at=40)
    add(history, "add-2027", kind="playlist_add", occurred_at=70, known_at=70, playlist="p")
    add(
        history,
        "unknown-import",
        kind="playlist_add",
        occurred_at=None,
        known_at=10,
        playlist="snapshot",
    )
    assert features(history, 20)["liked"] is True
    assert features(history, 35)["liked"] is True  # removal not known yet
    assert features(history, 40)["liked"] is False
    assert features(history, 60)["playlists"] == ()
    assert features(history, 70)["playlists"] == ("p",)
    add(history, "remove", kind="playlist_remove", occurred_at=80, known_at=80, playlist="p")
    assert features(history, 80)["playlists"] == ()


def test_receipt_high_water_mark_excludes_late_merge_despite_backdated_wall_clock():
    _identity, history = setup_history()
    add(history, "original", occurred_at=5, known_at=5)
    recorded_knowledge_revision = history.receipt_sequence
    add(history, "backdated-merge", occurred_at=6, known_at=6)
    assert features(history, 20)["plays"] == 2
    replay = features(history, 20, revision=recorded_knowledge_revision)
    assert replay["plays"] == 1
    assert replay["supporting_fact_ids"] == ("original",)
    # Present-day identity reinterpretation does not grant future fact knowledge.
    latest = features(
        history, 20, revision=recorded_knowledge_revision, mode="latest_identity_applied_to_past"
    )
    assert latest["plays"] == 1


def test_concurrent_opposed_mutations_preserve_uncertainty_instead_of_id_order():
    _identity, history = setup_history()
    add(history, "device-A", kind="like", parent_revisions=())
    add(history, "device-B", kind="unlike", parent_revisions=())
    result = features(history, 20)
    assert result["liked"] is False
    assert result["uncertain_mutations"] == 1


@pytest.mark.parametrize("scope", ["PRIVATE", "GUEST", "DO_NOT_LEARN"])
def test_learning_scope_excluded_even_in_historical_replay(scope):
    _identity, history = setup_history()
    add(history, "private", scope=scope)
    assert features(history, 20)["plays"] == 0
    assert "private" in history.facts


def test_retrospective_exclusion_and_current_permissions_override_historical_features():
    _identity, history = setup_history()
    add(history, "inside", occurred_at=10, known_at=10)
    add(history, "end-boundary", occurred_at=20, known_at=20)
    add(history, "provider", occurred_at=20, known_at=20, provider="spotify")
    assert features(history, 30)["plays"] == 3
    history.exclude_range("alice", 10, 20)
    assert features(history, 30)["plays"] == 2
    history.current_denied_providers.add("spotify")
    assert features(history, 30)["plays"] == 1
    assert len(history.facts) == 3  # preference exclusion is not erasure


def setup_privacy():
    _identity, history = setup_history()
    store = Observations()
    oid = store.import_record(
        observation("spotify", "sp"),
        known_at=10,
        payload={"restricted_title": "Secret provider title"},
    )
    add(history, "personal-fact", provider="spotify")
    privacy = Privacy(store, history)
    privacy.derive(
        "feature",
        parents={oid, "personal-fact"},
        provider_policies={"spotify": "p1"},
        value={"track": "private-track", "time": 10, "duration": 180},
    )
    privacy.derive("aggregate", parents={"feature"}, provider_policies={}, value={"count": 1})
    privacy.derive(
        "model", parents={"aggregate"}, provider_policies={}, kind="model", value="weights"
    )
    privacy.derive("unrelated", parents=set(), provider_policies={"native": "p1"}, value=42)
    return store, history, privacy, oid


def test_restricted_payload_independently_purgeable_and_transitive_lineage_discoverable():
    store, history, privacy, oid = setup_privacy()
    envelope_before = deepcopy(store.rows[oid])
    assert "Secret provider title" not in json.dumps(envelope_before)
    assert privacy.affected(provider="spotify") == {"feature", "aggregate", "model"}
    affected = privacy.purge_provider(
        "spotify", envelope_may_persist=True, persistence_basis="reviewed-user-event-ownership"
    )
    assert affected == {"feature", "aggregate", "model"}
    assert store.payloads == {}
    assert store.rows[oid] == envelope_before  # only when persistence is explicitly allowed
    assert privacy.artifacts["feature"]["status"] == "invalid"
    assert privacy.artifacts["aggregate"]["value"] is None
    assert privacy.artifacts["model"]["status"] == "quarantined"
    assert privacy.artifacts["unrelated"]["value"] == 42
    assert features(history, 20)["plays"] == 0


def test_provider_purge_can_require_envelope_removal_too():
    store, history, privacy, _oid = setup_privacy()
    privacy.purge_provider("spotify", envelope_may_persist=False)
    assert store.rows == store.keys == store.payloads == {}
    assert history.facts == {}


def test_user_erasure_actually_removes_personal_raw_derived_and_lineage():
    store, history, privacy, oid = setup_privacy()
    history.identity.assert_different("alice", "rep:a", "rep:b", known_at=15)
    history.exclude_range("alice", 1, 2)
    affected = privacy.erase_subject("alice")
    assert affected == {"feature", "aggregate", "model"}
    assert store.rows == store.keys == store.payloads == {}
    assert history.facts == {}
    assert history.exclusions == history.identity.assertions == []
    assert set(privacy.artifacts) == {"model", "unrelated"}
    quarantined = privacy.artifacts["model"]
    assert quarantined == {
        "kind": "model",
        "status": "quarantined",
        "parents": set(),
        "provider_policies": {},
        "value": None,
    }
    remaining = repr((store.__dict__, history.__dict__, privacy.artifacts))
    for personal in ("alice", "personal-fact", oid, "private-track", "Secret provider title"):
        assert personal not in remaining
    assert features(history, 100)["plays"] == 0


def test_user_erasure_preserves_other_users_and_training_manifest_versions_before_quarantine():
    store, _history, privacy, _oid = setup_privacy()
    other = store.import_record(observation("native", "bob-event", subject="bob"), known_at=10)
    manifest = privacy.artifacts["model"]
    assert manifest["training_timestamp"] == 100
    assert manifest["versions"] == {
        "feature": "oracle-features-1",
        "resolver": "oracle-resolver-1",
        "outcome": "oracle-outcome-1",
    }
    privacy.erase_subject("alice")
    assert set(store.rows) == {other}
    assert store.rows[other]["fact"]["subject"] == "bob"
    assert privacy.artifacts["model"]["status"] == "quarantined"


def test_historical_identity_revision_obeys_saved_receipt_high_water_mark():
    identity, history = setup_history()
    add(history, "original", occurred_at=5, known_at=5)
    saved_revision = history.receipt_sequence
    identity.publish({"rep:a": "recording:B"}, known_at=6, version="late-backdated")
    replay = features(history, 20, revision=saved_revision)
    assert replay["plays"] == 1
    assert replay["identity_mapping_version"] == "m1"
    assert (
        features(
            history,
            20,
            entity="recording:B",
            revision=saved_revision,
            mode="latest_identity_applied_to_past",
        )["plays"]
        == 1
    )


def test_feature_receipt_high_water_mark_cannot_be_omitted_or_none():
    _identity, history = setup_history()
    with pytest.raises(TypeError):
        history.features(
            "recording:A", subject="alice", as_of=20, identity_mode="identity_as_known_at_T"
        )
    with pytest.raises(ValueError, match="high-water"):
        history.features(
            "recording:A",
            subject="alice",
            as_of=20,
            identity_mode="identity_as_known_at_T",
            knowledge_revision=None,
        )


def test_user_erasure_removes_private_identity_history_and_leaves_explicit_catalog():
    identity, history = setup_history()
    identity.publish(
        {"private-fingerprint": "private-entity"},
        known_at=2,
        version="private-mapping",
        subject="alice",
    )
    identity.publish(
        {"catalog:public": "public-recording"},
        known_at=3,
        version="catalog-mapping",
        scope="catalog",
    )
    privacy = Privacy(Observations(), history)
    privacy.erase_subject("alice")
    remaining = repr(identity.revisions)
    assert "private-fingerprint" not in remaining
    assert "private-entity" not in remaining
    assert "private-mapping" not in remaining
    assert "public-recording" in remaining


def test_provider_raw_id_lineage_seeds_purge_without_redundant_policy_tags():
    store, _history, privacy, oid = setup_privacy()
    privacy.derive("untagged", parents={oid}, provider_policies={}, value={"secret": 1})
    privacy.derive("descendant", parents={"untagged"}, provider_policies={}, value="secret")
    privacy.purge_provider("spotify")
    assert privacy.artifacts["untagged"]["status"] == "invalid"
    assert privacy.artifacts["descendant"]["value"] is None
    assert store.rows == store.keys == store.payloads == {}


def test_provider_retention_requires_explicit_reviewed_persistence_basis():
    store, _history, privacy, oid = setup_privacy()
    with pytest.raises(ValueError, match="persistence basis"):
        privacy.purge_provider("spotify", envelope_may_persist=True)
    assert oid in store.rows


def test_identical_idless_rows_preserve_occurrence_ambiguity():
    store = Observations()
    raw = observation(event_id=None)
    oid = store.import_record(raw, known_at=1)
    store.import_record(raw, known_at=2)
    assert store.rows[oid]["occurrence_ambiguity"] is True
    listen = derive_listens(store, as_of=2)[0]
    assert listen["occurrence_count"] is None
    assert listen["confidence"] == "ambiguous_occurrence_count"


def test_provider_source_ids_are_partitioned_by_account_and_account_is_required():
    store = Observations()
    one = store.import_record(observation(source_account_id="account-one"), known_at=1)
    two = store.import_record(observation(source_account_id="account-two"), known_at=1)
    assert one != two
    with pytest.raises(ValueError, match="account namespace"):
        store.import_record(observation(source_account_id=None), known_at=1)


def test_offline_playlist_branches_with_different_clocks_need_causal_resolution():
    _identity, history = setup_history()
    add(
        history,
        "offline-add",
        kind="playlist_add",
        occurred_at=10,
        known_at=20,
        playlist="p",
        parent_revisions=(),
    )
    add(
        history,
        "offline-remove",
        kind="playlist_remove",
        occurred_at=17,
        known_at=20,
        playlist="p",
        parent_revisions=(),
    )
    result = features(history, 30)
    assert result["playlists"] == ()
    assert result["uncertain_mutations"] == 1
    add(
        history,
        "resolve-branches",
        kind="playlist_resolve",
        occurred_at=21,
        known_at=21,
        playlist="p",
        parent_revisions=("offline-add", "offline-remove"),
        resolved_entries=(("rep:a", "rep:a", 0),),
    )
    assert features(history, 30)["playlists"] == ("p",)
    assert features(history, 30)["uncertain_mutations"] == 0


def test_new_user_different_assertion_blocks_already_merged_identity_until_split():
    identity = Identity()
    identity.publish({"rep:a": "A", "rep:b": "A"}, known_at=0, version="bad-merge")
    saved = identity.receipt_sequence
    assertion_id = identity.assert_different("alice", "rep:a", "rep:b", known_at=10)
    assert (
        identity.resolve(
            "rep:a",
            as_of=20,
            mode="identity_as_known_at_T",
            knowledge_revision=identity.receipt_sequence,
        )
        is None
    )
    assert (
        identity.resolve("rep:a", as_of=20, mode="identity_as_known_at_T", knowledge_revision=saved)
        == "A"
    )
    with pytest.raises(Conflict, match="owned"):
        identity.retract_assertion(assertion_id, subject="bob", known_at=30)
    identity.retract_assertion(assertion_id, subject="alice", known_at=30)
    assert (
        identity.resolve(
            "rep:a",
            as_of=40,
            mode="identity_as_known_at_T",
            knowledge_revision=identity.receipt_sequence,
        )
        == "A"
    )


def test_same_different_assertion_transitivity_and_precise_retraction():
    identity = Identity()
    one = identity.assert_relation("alice", "a", "b", "same_recording", known_at=1)
    identity.assert_relation("alice", "b", "c", "same_recording", known_at=2)
    with pytest.raises(Conflict, match="transitively"):
        identity.assert_different("alice", "a", "c", known_at=3)
    identity.retract_assertion(one, subject="alice", known_at=4)
    identity.assert_different("alice", "a", "c", known_at=5)
    assert len(identity.active_assertions()) == 2
    with pytest.raises(Conflict, match="transitively"):
        identity.assert_relation("alice", "a", "b", "same_recording", known_at=6)


def test_identity_effective_time_and_receipt_time_are_both_required():
    identity, history = setup_history()
    add(history, "old", occurred_at=5, known_at=5)
    identity.publish(
        {"rep:a": "recording:B"}, known_at=10, effective_at=50, version="future-effective"
    )
    assert features(history, 20)["plays"] == 1
    assert features(history, 50, entity="recording:B")["plays"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"origin_trusted": False},
        {"origin_namespace": "another-device-account"},
    ],
)
def test_untrusted_or_foreign_origin_tags_cannot_force_dedup(change):
    store = Observations()
    store.import_record(observation(origin_play_id="reused-token"), known_at=1)
    store.import_record(
        observation("lastfm", "lf", origin_play_id="reused-token", **change), known_at=1
    )
    assert len(derive_listens(store, as_of=1)) == 2


def test_provider_enrichment_is_outside_content_idempotency_facts():
    store = Observations()
    raw = observation(event_id=None)
    first = store.import_record(raw, known_at=1, payload={"enrichment": "old title"})
    assert store.import_record(raw, known_at=2, payload={"enrichment": "new title"}) == first
    assert len(store.rows) == 1
    assert "enrichment" not in store.rows[first]["canonical"]


def test_playlist_duplicate_occurrences_move_remove_delete_and_recreate():
    _identity, history = setup_history()
    add(history, "add-one", kind="playlist_add", playlist="p", occurrence_id="entry-1", position=0)
    add(
        history,
        "add-two",
        kind="playlist_add",
        occurred_at=11,
        known_at=11,
        playlist="p",
        occurrence_id="entry-2",
        position=1,
    )
    assert features(history, 12)["playlist_occurrences"] == (
        ("p", "entry-1", 0),
        ("p", "entry-2", 1),
    )
    add(
        history,
        "move",
        kind="playlist_move",
        occurred_at=13,
        known_at=13,
        playlist="p",
        occurrence_id="entry-2",
        position=0,
    )
    add(
        history,
        "remove-one",
        kind="playlist_remove",
        occurred_at=14,
        known_at=14,
        playlist="p",
        occurrence_id="entry-1",
    )
    assert features(history, 15)["playlist_occurrences"] == (("p", "entry-2", 0),)
    add(history, "delete", kind="playlist_delete", occurred_at=16, known_at=16, playlist="p")
    assert features(history, 17)["playlists"] == ()
    add(
        history,
        "recreate",
        kind="playlist_create",
        occurred_at=18,
        known_at=18,
        playlist="p",
        parent_revisions=("delete",),
    )
    assert features(history, 19)["playlists"] == ()


def test_observation_to_feature_path_counts_one_underlying_listen_then_true_replay():
    identity = Identity()
    identity.publish({"provider:track-1": "recording:A"}, known_at=0, version="m1")
    store = Observations(knowledge_clock=identity)
    history = History(identity, observations=store)
    for source in ("native", "spotify", "lastfm"):
        store.import_record(observation(source, source + "-1", origin_play_id="one"), known_at=10)
    saved = history.receipt_sequence
    assert features(history, 300)["plays"] == 1
    store.import_record(
        observation(event_id="native-2", time=400, origin_play_id="two"), known_at=500
    )
    assert features(history, 600)["plays"] == 2
    assert features(history, 600, revision=saved)["plays"] == 1
    history.current_denied_providers.update({"native", "spotify", "lastfm"})
    assert features(history, 600)["plays"] == 0


def test_late_idless_ambiguity_does_not_rewrite_saved_knowledge_snapshot():
    identity = Identity()
    identity.publish({"provider:track-1": "recording:A"}, known_at=0, version="m1")
    store = Observations(knowledge_clock=identity)
    history = History(identity, observations=store)
    store.import_record(observation(event_id=None), known_at=10)
    saved = history.receipt_sequence
    store.import_record(observation(event_id=None), known_at=20)
    assert features(history, 300, revision=saved)["plays"] == 1
    assert features(history, 300)["plays"] == 0
    assert features(history, 300)["uncertain_listens"] == 1


def test_private_identity_and_assertion_lineage_erased_transitively():
    identity = Identity()
    identity.publish(
        {"private-fingerprint": "private-entity"},
        known_at=1,
        version="private-mapping",
        subject="alice",
    )
    assertion_id = identity.assert_different("alice", "private-fingerprint", "other", known_at=2)
    history = History(identity)
    privacy = Privacy(Observations(), history)
    privacy.derive(
        "identity-feature",
        parents={"private-mapping", assertion_id},
        provider_policies={},
        value={"fingerprint": "private-fingerprint"},
    )
    privacy.derive(
        "identity-aggregate", parents={"identity-feature"}, provider_policies={}, value=1
    )
    privacy.derive(
        "identity-model",
        parents={"identity-aggregate"},
        provider_policies={},
        kind="model",
        value="weights",
    )
    assert privacy.erase_subject("alice") == {
        "identity-feature",
        "identity-aggregate",
        "identity-model",
    }
    assert set(privacy.artifacts) == {"identity-model"}
    assert privacy.artifacts["identity-model"]["status"] == "quarantined"
    assert "private-fingerprint" not in repr((privacy.artifacts, identity.__dict__))
    assert assertion_id not in repr((privacy.artifacts, identity.__dict__))


def test_knowledge_cutoff_independent_of_as_of_and_receipt_high_water_mark():
    identity, history = setup_history()
    add(history, "old-but-late", occurred_at=5, known_at=15)
    identity.publish({"rep:a": "recording:B"}, known_at=12, effective_at=6, version="later-mapping")
    result = features(history, 20, knowledge_cutoff=10)
    assert result["plays"] == 0
    assert result["identity_mapping_version"] == "m1"
    assert features(history, 20, entity="recording:B")["plays"] == 1
    assert (
        features(
            history,
            20,
            entity="recording:B",
            knowledge_cutoff=10,
            mode="latest_identity_applied_to_past",
        )["plays"]
        == 0
    )
    with pytest.raises(ValueError, match="must not exceed"):
        features(history, 20, knowledge_cutoff=21)


def test_dedup_requires_explicit_receipt_high_water_mark():
    with pytest.raises(TypeError):
        reference_derive_listens(Observations(), as_of=20)


def test_provider_echo_cannot_reintroduce_private_underlying_listen():
    identity = Identity()
    identity.publish({"provider:track-1": "recording:A"}, known_at=0, version="m1")
    store = Observations(knowledge_clock=identity)
    history = History(identity, observations=store)
    store.import_record(observation(origin_play_id="private-play", scope="PRIVATE"), known_at=10)
    store.import_record(observation("lastfm", "echo", origin_play_id="private-play"), known_at=10)
    assert len(derive_listens(store, as_of=300)) == 1
    assert features(history, 300)["plays"] == 0


def test_future_intermediate_playlist_revision_cannot_order_past_branches():
    _identity, history = setup_history()
    add(
        history,
        "A",
        kind="playlist_add",
        occurred_at=10,
        known_at=10,
        playlist="p",
        parent_revisions=(),
    )
    add(
        history,
        "B",
        kind="playlist_remove",
        occurred_at=11,
        known_at=11,
        playlist="p",
        parent_revisions=("C",),
    )
    saved = history.receipt_sequence
    add(
        history,
        "C",
        kind="playlist_move",
        occurred_at=12,
        known_at=30,
        playlist="p",
        parent_revisions=("A",),
    )
    before = features(history, 20)
    assert before["uncertain_mutations"] == 1
    assert before["playlists"] == ()
    assert features(history, 40, revision=saved)["uncertain_mutations"] == 1
    after = features(history, 40)
    assert after["uncertain_mutations"] == 0
    assert after["playlists"] == ()


def test_same_components_cannot_bypass_different_assertion_through_existing_mapping():
    identity = Identity()
    identity.publish({"a": "A", "b": "B", "c": "A"}, known_at=0, version="m1")
    identity.assert_relation("alice", "a", "b", "same_recording", known_at=1)
    identity.assert_different("alice", "b", "c", known_at=2)
    for anchor in ("a", "b", "c"):
        assert (
            identity.resolve(
                anchor,
                subject="alice",
                as_of=3,
                mode="identity_as_known_at_T",
                knowledge_revision=identity.receipt_sequence,
            )
            is None
        )


def test_personal_mapping_revision_selection_is_scoped_per_subject():
    identity = Identity()
    identity.publish({"a": "ALICE"}, subject="alice", known_at=0, version="alice-m1")
    identity.publish({"a": "BOB"}, subject="bob", known_at=1, version="bob-m1")
    for mode in ("identity_as_known_at_T", "latest_identity_applied_to_past"):
        assert (
            identity.resolve(
                "a",
                subject="alice",
                as_of=3,
                mode=mode,
                knowledge_revision=identity.receipt_sequence,
            )
            == "ALICE"
        )
        assert (
            identity.resolve(
                "a", subject="bob", as_of=3, mode=mode, knowledge_revision=identity.receipt_sequence
            )
            == "BOB"
        )


def test_sibling_playlist_additions_do_not_manufacture_cross_entity_coexistence():
    _identity, history = setup_history()
    add(
        history,
        "a-root",
        kind="playlist_add",
        playlist="p",
        occurrence_id="entry-a",
        parent_revisions=(),
    )
    history.append(
        "b-root",
        subject="alice",
        representation="rep:b",
        kind="playlist_add",
        occurred_at=11,
        known_at=11,
        playlist="p",
        occurrence_id="entry-b",
        parent_revisions=(),
    )
    for entity in ("recording:A", "recording:B"):
        result = features(history, 20, entity=entity)
        assert result["playlists"] == ()
        assert result["uncertain_mutations"] == 1
    add(
        history,
        "resolved",
        kind="playlist_resolve",
        playlist="p",
        occurred_at=12,
        known_at=12,
        parent_revisions=("a-root", "b-root"),
        resolved_entries=(("entry-a", "rep:a", 0), ("entry-b", "rep:b", 1)),
    )
    assert features(history, 20)["playlist_occurrences"] == (("p", "entry-a", 0),)
    assert features(history, 20, entity="recording:B")["playlist_occurrences"] == (
        ("p", "entry-b", 1),
    )


def test_playlist_move_cannot_resurrect_removed_occurrence():
    _identity, history = setup_history()
    add(history, "add", kind="playlist_add", playlist="p", occurrence_id="entry")
    add(history, "remove", kind="playlist_remove", playlist="p", occurrence_id="entry")
    add(history, "move", kind="playlist_move", playlist="p", occurrence_id="entry", position=0)
    result = features(history, 20)
    assert result["playlists"] == result["playlist_occurrences"] == ()
    assert result["uncertain_mutations"] == 1


def test_playlist_causal_order_wins_over_reversed_wall_clocks_and_local_parents_cover_whole_playlist():
    _identity, history = setup_history()
    add(
        history,
        "a",
        kind="playlist_add",
        playlist="p",
        occurrence_id="entry-a",
        occurred_at=10,
        known_at=10,
    )
    history.append(
        "b",
        subject="alice",
        representation="rep:b",
        kind="playlist_add",
        playlist="p",
        occurrence_id="entry-b",
        occurred_at=9,
        known_at=11,
    )
    assert history.facts["b"]["parent_revisions"] == ("a",)
    add(
        history,
        "remove-a",
        kind="playlist_remove",
        playlist="p",
        occurrence_id="entry-a",
        occurred_at=8,
        known_at=12,
    )
    assert features(history, 20)["playlists"] == ()
    assert features(history, 20, entity="recording:B")["playlists"] == ("p",)


def test_backdated_assertion_and_retraction_arrivals_preserve_saved_receipt_snapshot():
    identity = Identity()
    identity.publish({"a": "A", "b": "A"}, known_at=0, version="m1")
    before_assertion = identity.receipt_sequence
    assertion = identity.assert_different("alice", "a", "b", known_at=1)
    before_retraction = identity.receipt_sequence
    identity.retract_assertion(assertion, subject="alice", known_at=2)

    def resolved(revision):
        return identity.resolve(
            "a",
            subject="alice",
            as_of=20,
            mode="identity_as_known_at_T",
            knowledge_revision=revision,
        )

    assert resolved(before_assertion) == "A"
    assert resolved(before_retraction) is None
    assert resolved(identity.receipt_sequence) == "A"


def test_idless_stable_source_occurrence_discriminator_preserves_identical_true_replays():
    store = Observations()
    first = observation(event_id=None, source_row_key="export:stable-file:row-1")
    second = observation(event_id=None, source_row_key="export:stable-file:row-2")
    one = store.import_record(first, known_at=1)
    two = store.import_record(second, known_at=1)
    assert one != two
    assert store.import_record(first, known_at=2, batch_id="reimport") == one
    listens = derive_listens(store, as_of=3)
    assert len(listens) == 2
    assert all(listen["occurrence_count"] == 1 for listen in listens)
