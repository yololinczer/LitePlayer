"""Phase 13.9 offline contracts, real Qt delivery and existing Fast Start path."""

# ruff: noqa: F811 -- pytest imports fixture functions by name.
from dataclasses import FrozenInstanceError, replace
import sqlite3
import threading
import time
from uuid import uuid4
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QObject, QThread
from PyQt6.QtTest import QSignalSpy
from PyQt6.sip import delete

import core.playback_orchestration as preparation
from core.canonical_store import CanonicalTrackStore
from core.canonical_tracks import CanonicalTrack, Provider, ProviderIdentity
from core.playback_orchestration import (
    CONTEXT_MAX_AGE,
    PreparationCode,
    PreparedPlayback,
    build_candidates,
    live_ytmusic_context,
    lookup_canonical,
    prepare_request,
    recover_identities,
    source_context,
    transport_query,
)
from core.playback_source_resolver import SourceAvailability
from core.provider_trust import SourceClass
from services.playback_orchestration import PlaybackOrchestrator
from services.streamer import Streamer
from test_playback_fast_start import fast_window, production_window  # noqa: F401
from test_playback_fast_start import payload, query, track
from test_release_scenarios import drain


def identity(provider=Provider.YTMUSIC, value="A"):
    return ProviderIdentity(provider, str(value))


def canonical(*identities):
    return CanonicalTrack(
        str(uuid4()), "Logical song", ("Artist",), "Album", 180000, provider_identities=identities
    )


def plan(track, contexts=()):
    return (
        prepare_request(None, query(), {}, lookup=lambda *_: track)
        if not contexts
        else prepare_request(
            None,
            query(contexts[0].identity.provider_id),
            {"source_context": contexts[0]},
            lookup=lambda *_: track,
        )
    )


@pytest.fixture
def controller(qapp, qtbot, tmp_path):
    owned = []

    def factory(preparer):
        streamer = Streamer()
        obj = PlaybackOrchestrator(streamer, tmp_path / "db.sqlite", preparer=preparer)
        owned.append((streamer, obj))
        return obj

    yield factory
    for streamer, obj in owned:
        streamer.shutdown(0)
        qtbot.waitUntil(streamer.is_idle, timeout=5000)
        drain()
        delete(streamer)
    drain()


@pytest.mark.parametrize("provider", list(Provider))
def test_context_is_small_immutable_structural_snapshot(provider):
    item = identity(provider)
    ctx = source_context(item, {})
    assert ctx.identity == item and ctx.availability == SourceAvailability.UNKNOWN
    with pytest.raises(FrozenInstanceError):
        ctx.availability = SourceAvailability.AVAILABLE
    assert not hasattr(ctx, "__dict__")
    assert set(ctx.__dataclass_fields__) == {"identity", "trust", "availability", "observed_at"}


@pytest.mark.parametrize(
    "raw, expected",
    [
        ({"resultType": "song", "videoType": "MUSIC_VIDEO_TYPE_ATV"}, SourceClass.OFFICIAL_CATALOG),
        ({"resultType": "video", "videoType": "MUSIC_VIDEO_TYPE_UGC"}, SourceClass.COMMUNITY),
        ({"resultType": "video", "videoType": "MUSIC_VIDEO_TYPE_OMV"}, SourceClass.OFFICIAL_ARTIST),
    ],
)
def test_raw_structural_fields_survive_display_conversion(raw, expected):
    from integrations.search_integration import SearchCategorizer, convert_to_spotify_format
    from core.cache import YTMusicTrack

    ctx = live_ytmusic_context(dict(raw, videoId="A", isAvailable=False, title="Official song"))
    assert ctx.trust.source_class == expected
    typed = YTMusicTrack("A", "Display title", ["Display artist"], "", "", "", source_context=ctx)
    categorizer = SearchCategorizer()
    rendered = convert_to_spotify_format(categorizer.categorize_ytmusic_results([typed]))
    assert rendered["Songs"][0]["source_context"] is ctx
    assert ctx.availability == SourceAvailability.UNAVAILABLE


@pytest.mark.parametrize("source", ["https://www.youtube.com/watch?v=A", "https://youtu.be/A"])
def test_identity_recovery_preserves_ambiguous_provider_origin(source):
    assert recover_identities(source, {}) == (identity(Provider.YOUTUBE), identity())
    ctx = live_ytmusic_context({"videoId": "A", "resultType": "song"})
    assert recover_identities(source, {"source_context": ctx}) == (identity(),)
    stale = replace(ctx, identity=identity(value="B"))
    assert recover_identities(source, {"source_context": stale}) == (
        identity(Provider.YOUTUBE),
        identity(),
    )


@pytest.mark.parametrize(
    "source", ["Title Artist", "https://else.invalid/A", "https://open.spotify.com/track/A", ""]
)
def test_recovery_never_searches_or_invents_identity(source):
    assert recover_identities(source, {}) == ()


def test_local_identity_normalization_uses_existing_adapter(tmp_path):
    path = tmp_path / "song.wav"
    path.write_bytes(b"fixture")
    assert recover_identities(path.as_uri(), {}) == recover_identities(str(path), {})
    alias = tmp_path / "alias.wav"
    alias.symlink_to(path)
    assert recover_identities(str(alias), {}) == recover_identities(str(path), {})


def test_readonly_snapshot_no_store_constructor_or_database_writes(tmp_path):
    path = tmp_path / "canonical.sqlite"
    store = CanonicalTrackStore(path)
    song = store.create(canonical(identity()))
    before = path.read_bytes()
    with patch.object(
        CanonicalTrackStore, "__init__", side_effect=AssertionError("no initialization")
    ):
        assert lookup_canonical(path, (identity(),)) == song
        assert lookup_canonical(path, (identity(value="missing"),)) is None
    assert path.read_bytes() == before


def test_missing_database_does_not_create_or_initialize_tables(tmp_path):
    path = tmp_path / "not-created.sqlite"
    result = prepare_request(path, query("A"), {})
    assert result.code == PreparationCode.LOOKUP_FAILED and result.track is None
    assert not path.exists()
    sqlite3.connect(path).close()
    prepare_request(path, query("A"), {})
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []


def test_ambiguous_youtube_ytmusic_mapping_falls_back_without_guess(tmp_path):
    path = tmp_path / "db.sqlite"
    store = CanonicalTrackStore(path)
    a = store.create(canonical(identity()))
    store.create(canonical(identity(Provider.YOUTUBE)))
    assert lookup_canonical(path, recover_identities(query("A"), {})) is None
    ctx = live_ytmusic_context({"videoId": "A", "resultType": "song"})
    assert lookup_canonical(path, recover_identities(query("A"), {"source_context": ctx})) == a


@pytest.mark.parametrize("failure", [OSError, sqlite3.OperationalError, ValueError])
def test_optional_lookup_failure_is_legacy(failure):
    def broken(*_):
        raise failure("sensitive signed URL must not be published")

    result = prepare_request(None, query("A"), {}, lookup=broken)
    assert result.code == PreparationCode.LOOKUP_FAILED and result.track is None
    assert "sensitive" not in repr(result)


def test_build_failure_with_canonical_context_cannot_bypass_policy():
    song = canonical(identity())
    with patch.object(preparation, "build_candidates", side_effect=ValueError("bad candidate")):
        result = prepare_request(None, query("A"), {}, lookup=lambda *_: song)
    assert (
        result.track is song
        and result.selection is None
        and result.code == PreparationCode.BUILD_FAILED
    )


def test_expired_availability_becomes_unknown_without_changing_trust():
    item = identity()
    ctx = live_ytmusic_context({"videoId": "A", "resultType": "song", "isAvailable": False})
    stale = replace(ctx, observed_at=time.monotonic() - CONTEXT_MAX_AGE - 1)
    (candidate,) = build_candidates(canonical(item), (stale,))
    assert candidate.availability == SourceAvailability.UNKNOWN and candidate.trust is stale.trust


@pytest.mark.parametrize("missing", [False, True])
def test_local_fresh_probe_and_default_preference(tmp_path, missing):
    path = tmp_path / "local.wav"
    if not missing:
        path.write_bytes(b"fixture")
    local = identity(Provider.LOCAL, path)
    remote = identity()
    song = canonical(local, remote)
    result = plan(song)
    assert result.selection.selected.identity == (remote if missing else local)
    assert result.track is song


def test_failed_local_probe_is_isolated_and_remote_remains_selectable():
    local = identity(Provider.LOCAL, "/not/accessed.wav")
    remote = identity()

    def fail(*_):
        raise PermissionError("denied")

    result = prepare_request(
        None, query("A"), {}, lookup=lambda *_: canonical(local, remote), local_probe=fail
    )
    assert result.selection.selected.identity == remote


@pytest.mark.parametrize(
    "kind, available", [("MUSIC_VIDEO_TYPE_UGC", True), ("MUSIC_VIDEO_TYPE_ATV", False)]
)
def test_policy_blocked_or_unavailable_canonical_source_is_not_legacy(
    controller, qtbot, kind, available
):
    ctx = live_ytmusic_context(
        {
            "videoId": "A",
            "resultType": "video" if "UGC" in kind else "song",
            "videoType": kind,
            "isAvailable": available,
        }
    )
    prepared = plan(canonical(identity()), (ctx,))
    obj = controller(lambda *_: prepared)
    calls = QSignalSpy(obj.transport_requested)
    errors = QSignalSpy(obj.failed)
    obj.request(1, query("A"), {"source_context": ctx})
    qtbot.waitUntil(lambda: len(errors) == 1)
    assert len(calls) == 0 and obj.is_canonical(1)
    obj.terminal_failure(1, "")
    drain()
    assert len(errors) == 1


def test_spotify_unknown_capability_never_attempted(controller, qtbot):
    song = canonical(identity(Provider.SPOTIFY), identity())
    obj = controller(lambda *_: plan(song))
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    assert obj.current_identity == identity()
    assert calls[0][1] == query("A")


def test_success_exactly_one_lazy_resolution(controller, qtbot):
    song = canonical(identity(value="A"), identity(value="B"))
    obj = controller(lambda *_: plan(song))
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    obj.accepted(1, 10)
    obj.progress(10, 1)
    assert not obj.terminal_failure(1, query("A"), 10)
    drain()
    assert len(calls) == 1 and len(obj.attempted) == 1


def test_terminal_failover_two_calls_same_logical_track(controller, qtbot):
    song = canonical(identity(value="A"), identity(value="B"))
    obj = controller(lambda *_: plan(song))
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    assert obj.terminal_failure(1, query("A"))
    assert len(calls) == 1  # Not reentrant within old backend error handler.
    qtbot.waitUntil(lambda: len(calls) == 2)
    obj.accepted(1, 20)
    obj.progress(20, 1)
    assert obj.current_identity == identity(value="B") and obj.plan.track is song
    assert obj.failed_identities == {identity(value="A")}
    assert not obj.terminal_failure(1, query("B"), 20)


def test_all_fail_once_and_no_identity_loop(controller, qtbot):
    song = canonical(*(identity(value=str(n)) for n in range(4)))
    obj = controller(lambda *_: plan(song))
    calls = QSignalSpy(obj.transport_requested)
    errors = QSignalSpy(obj.failed)
    obj.request(1, query("0"))
    for n in range(4):
        qtbot.waitUntil(lambda: len(calls) == n + 1)
        current = obj.current_query
        assert obj.terminal_failure(1, current)
        assert obj.terminal_failure(1, current)
    qtbot.waitUntil(lambda: len(errors) == 1)
    obj.terminal_failure(1, current)
    drain()
    assert len(calls) == 4 and len(obj.attempted) == 4 and len(errors) == 1


@pytest.mark.parametrize("action", ["cancel", "new_request", "shutdown"])
def test_queued_failover_invalidated_by_user_action(controller, qtbot, action):
    prepared = plan(canonical(identity(), identity(value="B")))
    obj = controller(lambda *_: prepared)
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    obj.terminal_failure(1, query("A"))
    if action == "cancel":
        obj.cancel()
    elif action == "shutdown":
        obj.shutdown()
    else:
        obj.request(2, query("New"))
    qtbot.waitUntil(obj.is_idle)
    drain()
    assert all(call[0] == 2 or call[1] != query("B") for call in calls)


def test_old_engine_generation_cannot_fail_current_source(controller, qtbot):
    obj = controller(lambda *_: plan(canonical(identity(), identity(value="B"))))
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    obj.accepted(1, 20)
    assert not obj.terminal_failure(1, query("A"), 19)
    assert not obj.terminal_failure(0, query("A"), 20)
    assert not obj.terminal_failure(1, query("old"), 20)
    assert not obj.failed_identities


def test_same_identity_fresh_retry_preserves_snapshot_and_attempt_set(controller, qtbot):
    prepared = plan(canonical(identity(), identity(value="B")))
    obj = controller(lambda *_: prepared)
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    assert obj.request(2, query("A"), force=True, retry=True)
    assert len(calls) == 2 and calls[-1][3] and obj.attempted == {identity()}
    assert obj.plan is prepared
    obj.accepted(2, 2)
    obj.progress(2, 10)
    drain()
    assert len(calls) == 2 and not obj.failed_identities


def test_two_bounded_context_workers_latest_pending_and_gui_delivery(controller, qtbot):
    gates = {1: threading.Event(), 2: threading.Event()}
    started = []
    worker_threads = []

    def prepare(_, source, __):
        n = int(source.split("v=")[-1])
        started.append(n)
        worker_threads.append(QThread.currentThread())
        if n in gates:
            gates[n].wait(3)
        return PreparedPlayback(None, None, PreparationCode.NO_CONTEXT)

    obj = controller(prepare)
    calls = []
    gui = QThread.currentThread()
    obj.transport_requested.connect(lambda *args: calls.append((args, QThread.currentThread())))
    try:
        obj.request(1, query("1"))
        qtbot.waitUntil(lambda: started == [1])
        obj.request(2, query("2"))
        qtbot.waitUntil(lambda: len(started) == 2)
        for n in range(3, 103):
            obj.request(n, query(str(n)))
        assert len(started) == 2 and len(obj._active) == 2 and obj._pending[0] == 102
        gates[1].set()
        qtbot.waitUntil(lambda: len(calls) == 1)
        assert calls[0][0][0] == 102 and calls[0][1] == gui
        assert started == [1, 2, 102] and all(thread != gui for thread in worker_threads)
        gates[2].set()
        qtbot.waitUntil(obj.is_idle)
        drain()
        assert len(calls) == 1
    finally:
        for gate in gates.values():
            gate.set()


def test_context_does_not_wait_behind_streamer_search_pool(controller, qtbot):
    obj = controller(lambda *_: PreparedPlayback(None, None, PreparationCode.NO_CONTEXT))
    assert obj.pool is not obj.parent()._pool and obj.pool.maxThreadCount() == 2
    with patch.object(
        obj.parent()._pool, "start", side_effect=AssertionError("search pool unavailable")
    ):
        calls = QSignalSpy(obj.transport_requested)
        obj.request(1, query("A"))
        qtbot.waitUntil(lambda: len(calls) == 1)


def test_streamer_shutdown_retains_active_context_suppresses_callback(controller, qtbot):
    gate = threading.Event()
    started = threading.Event()

    def prepare(*_):
        started.set()
        gate.wait(3)
        return plan(canonical(identity()))

    obj = controller(prepare)
    calls = QSignalSpy(obj.transport_requested)
    try:
        obj.request(1, query("A"))
        qtbot.waitUntil(started.is_set)
        assert not obj.parent().shutdown(0) and obj.parent().parent() is None
        gate.set()
        qtbot.waitUntil(obj.parent().is_idle)
        drain()
        assert len(calls) == 0 and obj.closed
    finally:
        gate.set()


# Actual MainWindow -> controller -> existing Fast Start -> silent engine.
@pytest.mark.parametrize("case", ["local", "missing_local", "remote"])
def test_production_canonical_handoff_lazy_and_queue_identity(fast_window, qtbot, tmp_path, case):
    window, engine, service, calls, _ = fast_window
    local = tmp_path / "song.wav"
    if case == "local":
        local.write_bytes(b"fixture")
    identities = (
        (identity(), identity(value="B"))
        if case == "remote"
        else (identity(Provider.LOCAL, local), identity())
    )
    CanonicalTrackStore(window._db.db_path).create(canonical(*identities))
    logical = track("A")
    window._playlist.set_tracks([logical])
    window._playlist.play_at_index(0)
    window._play_queue_item(logical)
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    assert engine.info.url == str(local) if case == "local" else engine.info.query == query("A")
    assert calls == ([] if case == "local" else [query("A")])
    assert len(window._playlist.items) == 1 and window._playlist.current_index == 0
    assert window._playlist._track_key(window._playlist.get_current()) == "youtube:A"
    assert window._playlist.get_current().stream_url == query("A")
    accepted = window._playlist.get_current()
    assert accepted.queue_entry_id == logical.queue_entry_id
    assert accepted.canonical_id == window._orchestration.plan.track.canonical_id
    assert accepted.original_source_identity == logical.original_source_identity
    assert accepted.selected_source_identity == window._orchestration.current_identity
    window._save_queue_state()


def test_production_local_disappears_startup_fails_same_queue_item(fast_window, qtbot, tmp_path):
    window, engine, service, calls, _ = fast_window
    local = tmp_path / "song.wav"
    local.write_bytes(b"fixture")
    CanonicalTrackStore(window._db.db_path).create(
        canonical(identity(Provider.LOCAL, local), identity())
    )
    logical = track("A")
    window._playlist.set_tracks([logical, track("next")])
    window._playlist.play_at_index(0)
    window._play_queue_item(logical)
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    local.unlink()
    engine.reject("file disappeared")
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    assert calls == [query("A")] and engine.info.query == query("A")
    assert window._playlist.current_index == 0 and len(window._playlist.items) == 2
    assert (
        window._playing_queue_key == "youtube:A"
        and window._playlist.get_current().stream_url == query("A")
    )


def test_production_extraction_failure_then_second_source(fast_window, qtbot):
    window, engine, service, calls, _ = fast_window
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(), identity(value="B")))

    def resolve(source):
        calls.append(source)
        if source == query("A"):
            raise RuntimeError("terminal extraction failure")
        return payload(source)

    service.resolver = resolve
    logical = track("A")
    window._playlist.set_tracks([logical])
    window._playlist.play_at_index(0)
    window._play_queue_item(logical)
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    assert calls == [query("A"), query("B")] and engine.info.query == query("B")
    assert window._playing_queue_key == "youtube:A" and len(window._playlist.items) == 1


@pytest.mark.parametrize("fresh_fails", [False, True])
def test_production_cache_retry_before_source_failover(fast_window, qtbot, fresh_fails):
    window, engine, service, calls, _ = fast_window
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(), identity(value="B")))
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    assert engine.info.resolution_cache_hit and calls == [query("A")]
    engine.reject()
    qtbot.waitUntil(lambda: len(engine.calls) == 3)
    assert calls == [query("A"), query("A")] and len(window._orchestration.attempted) == 1
    if fresh_fails:
        engine.reject()
        qtbot.waitUntil(lambda: len(engine.calls) == 4)
        assert calls == [query("A"), query("A"), query("B")]
        assert len(window._playlist.items) == 1 and window._playlist.current_index == 0
    else:
        window._on_position(1)
        drain()
        assert len(calls) == 2


@pytest.mark.parametrize(
    "event", ["fallback", "progress", "pause", "toggle_pause", "stop", "remove"]
)
def test_production_non_failover_events(fast_window, qtbot, event):
    window, engine, service, calls, _ = fast_window
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(), identity(value="B")))
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    if event == "fallback":
        engine.reject("Источник передан Qt")
    elif event == "progress":
        window._on_position(200)
        engine.reject()
    elif event == "toggle_pause":
        window._on_play_clicked()
        engine.reject()
    elif event == "pause":
        window._on_pause_clicked()
        engine.reject()
    elif event == "stop":
        engine._transport_stopped = True
        window._on_state(0)
        engine.reject()
    else:
        window._remove_queue_item(0)
        engine.reject()
    drain()
    assert calls == [query("A")] and len(engine.calls) == 1


def test_production_live_context_not_persisted_in_queue(fast_window, qtbot):
    window, engine, service, calls, settings = fast_window
    ctx = live_ytmusic_context(
        {"videoId": "A", "resultType": "song", "videoType": "MUSIC_VIDEO_TYPE_ATV"}
    )
    item = replace(track("A"), source_context=ctx)
    CanonicalTrackStore(window._db.db_path).create(canonical(identity()))
    window._playlist.set_tracks([item])
    window._playlist.play_at_index(0)
    window._play_queue_item(item)
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    window._save_queue_state()
    raw = settings.value("queue_state")
    assert "source_context" not in raw and "observed_at" not in raw and "signature=" not in raw
    assert window._playlist.get_current().source_context is ctx


def test_current_request_freezes_mapping_snapshot_next_request_observes_change(
    controller, qtbot, tmp_path
):
    path = tmp_path / "db.sqlite"
    store = CanonicalTrackStore(path)
    song = store.create(canonical(identity()))
    obj = controller(lambda _, q, p: prepare_request(path, q, p))
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    store.attach_provider_identity(song.canonical_id, identity(value="B"))
    assert len(obj.plan.track.provider_identities) == 1
    obj.request(2, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 2)
    assert len(obj.plan.track.provider_identities) == 2


def test_user_rejected_mapping_cannot_enter_candidate_snapshot(tmp_path):
    from core.mapping_service import CanonicalMappingService

    path = tmp_path / "mapping.sqlite"
    store = CanonicalTrackStore(path)
    song = store.create(canonical(identity(), identity(value="B")))
    service = CanonicalMappingService(store)
    service.reject_mapping(identity(), song.canonical_id)
    assert lookup_canonical(path, (identity(),)) is None
    result = lookup_canonical(path, (identity(value="B"),))
    assert result.provider_identities == (identity(value="B"),)


def test_user_confirmed_unavailable_does_not_force_selection(tmp_path):
    from core.mapping_service import CanonicalMappingService

    path = tmp_path / "mapping.sqlite"
    store = CanonicalTrackStore(path)
    song = store.create(canonical(identity(), identity(value="B")))
    CanonicalMappingService(store).confirm_mapping(identity(), song.canonical_id)
    ctx = live_ytmusic_context({"videoId": "A", "resultType": "song", "isAvailable": False})
    result = prepare_request(path, query("A"), {"source_context": ctx})
    assert result.selection.selected.identity == identity(value="B")


def test_canonical_preparation_database_and_local_probes_only_in_worker(
    controller, qtbot, tmp_path
):
    path = tmp_path / "db.sqlite"
    local = tmp_path / "local.wav"
    local.write_bytes(b"fixture")
    CanonicalTrackStore(path).create(canonical(identity(), identity(Provider.LOCAL, local)))
    gui = QThread.currentThread()
    calls = []
    actual = sqlite3.connect

    def connect(*args, **kwargs):
        assert QThread.currentThread() != gui
        calls.append("db")
        return actual(*args, **kwargs)

    def probe(item, payload):
        assert QThread.currentThread() != gui
        calls.append("probe")
        return source_context(item, payload)

    obj = controller(lambda _, q, p: prepare_request(path, q, p, local_probe=probe))
    handoffs = QSignalSpy(obj.transport_requested)
    with patch.object(sqlite3, "connect", side_effect=connect):
        obj.request(1, query("A"))
        qtbot.waitUntil(lambda: len(handoffs) == 1)
    assert calls == ["db", "probe"] and handoffs[0][2].url == str(local)


def test_shutdown_owner_deleted_while_context_finishes_safely(controller, qtbot):
    gate = threading.Event()
    started = threading.Event()
    owner = QObject()

    def prepare(*_):
        started.set()
        gate.wait(3)
        return plan(canonical(identity()))

    obj = controller(prepare)
    streamer = obj.parent()
    streamer.setParent(owner)
    handoffs = QSignalSpy(obj.transport_requested)
    try:
        obj.request(1, query("A"))
        qtbot.waitUntil(started.is_set)
        streamer.shutdown(0)
        delete(owner)
        gate.set()
        qtbot.waitUntil(streamer.is_idle)
        drain()
        assert len(handoffs) == 0 and not obj._active and not obj._retired
    finally:
        gate.set()


def test_engine_synchronous_startup_failure_keeps_logical_queue(fast_window, qtbot, tmp_path):
    window, engine, service, calls, _ = fast_window
    path = tmp_path / "local.wav"
    path.write_bytes(b"fixture")
    CanonicalTrackStore(window._db.db_path).create(
        canonical(identity(Provider.LOCAL, path), identity())
    )
    play = engine.play_stream

    def start(info, **kwargs):
        if info.url == str(path):
            path.unlink()
        play(info, **kwargs)
        if info.url == str(path):
            engine.reject("startup failure during play_stream")

    with patch.object(engine, "play_stream", side_effect=start):
        window._request_playback(query("A"))
        qtbot.waitUntil(lambda: len(engine.calls) == 2)
    assert len(window._playlist.items) == 1 and window._playing_queue_key == "youtube:A"
    assert calls == [query("A")]


@pytest.mark.parametrize("provider", [Provider.LOCAL, Provider.YTMUSIC, Provider.YOUTUBE])
def test_selected_identity_translates_to_existing_transport_only(provider):
    item = identity(provider, "/fixture.wav" if provider == Provider.LOCAL else "A")
    assert transport_query(item) == ("/fixture.wav" if provider == Provider.LOCAL else query("A"))


def test_canonical_direct_request_preserves_resolved_cover_duration(fast_window, qtbot):
    window, engine, service, calls, _ = fast_window
    CanonicalTrackStore(window._db.db_path).create(canonical(identity()))
    service.resolver = lambda source: replace(
        payload(source), thumbnail="https://fixture.invalid/cover.png"
    )
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    metadata = window._playlist.get_current()
    assert metadata.cover_url == "https://fixture.invalid/cover.png" and metadata.duration_s == 180
    assert (
        metadata.title == "Logical song"
        and metadata.album == "Album"
        and metadata.stream_url == query("A")
    )


def test_progress_during_synchronous_handoff_already_prevents_failover(controller, qtbot):
    obj = controller(lambda *_: plan(canonical(identity(), identity(value="B"))))
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    obj.progress(20, 100)
    obj.accepted(1, 20)
    assert not obj.terminal_failure(1, query("A"), 20)
    drain()
    assert len(calls) == 1


def test_second_source_retains_own_cached_url_fresh_retry(fast_window, qtbot):
    from services.playback_preparation import source_key

    window, engine, service, calls, _ = fast_window
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(), identity(value="B")))
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    assert engine.info.resolution_cache_hit
    service.cache.put(source_key(query("B"), service.profile), payload(query("B"), "cached-B"))

    def resolve(source):
        calls.append(source)
        if source == query("A"):
            raise RuntimeError("fresh A resolution terminal failure")
        return payload(source, "fresh-B")

    service.resolver = resolve
    engine.reject()
    qtbot.waitUntil(lambda: len(engine.calls) == 3)
    assert engine.info.query == query("B") and engine.info.resolution_cache_hit
    assert not window._prepared_retry_used
    engine.reject()
    qtbot.waitUntil(lambda: len(engine.calls) == 4)
    assert calls == [query("A"), query("A"), query("B")]
    assert not engine.info.resolution_cache_hit and engine.info.url.endswith("fresh-B")
    assert len(window._orchestration.attempted) == 2 and len(window._playlist.items) == 1


def test_production_all_terminal_resolution_failures_publish_one_error(fast_window, qtbot):
    window, engine, service, calls, _ = fast_window
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(), identity(value="B")))

    def resolve(source):
        calls.append(source)
        raise RuntimeError("injected terminal failure")

    service.resolver = resolve
    errors = QSignalSpy(window._orchestration.failed)
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(errors) == 1)
    assert calls == [query("A"), query("B")] and not window._pending_playback and not engine.calls
    drain()
    assert len(errors) == 1


def test_confirmed_progress_closes_logical_failover_window_through_fresh_retry(controller, qtbot):
    obj = controller(lambda *_: plan(canonical(identity(), identity(value="B"))))
    calls = QSignalSpy(obj.transport_requested)
    obj.request(1, query("A"))
    qtbot.waitUntil(lambda: len(calls) == 1)
    obj.accepted(1, 10)
    obj.progress(10, 500)
    obj.request(2, query("A"), force=True, retry=True)
    obj.accepted(2, 20)
    assert not obj.terminal_failure(2, query("A"), 20)
    drain()
    assert len(calls) == 2 and obj.attempted == {identity()}


@pytest.mark.parametrize("pause", [False, True])
def test_production_midtrack_cached_retry_cannot_start_source_failover(fast_window, qtbot, pause):
    window, engine, service, calls, _ = fast_window
    CanonicalTrackStore(window._db.db_path).create(canonical(identity(), identity(value="B")))
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    window._request_playback(query("A"))
    qtbot.waitUntil(lambda: len(engine.calls) == 2)
    window._on_position(500)
    if pause:
        window._on_pause_clicked()
        window._on_play_clicked()
    engine.reject()
    qtbot.waitUntil(lambda: len(engine.calls) == 3)
    assert not engine.info.resolution_cache_hit
    engine.reject()
    drain()
    assert calls == [query("A"), query("A")] and len(engine.calls) == 3
    assert len(window._playlist.items) == 1 and window._playlist.get_current().stream_url == query(
        "A"
    )


def test_legacy_direct_typed_result_keeps_live_context_for_next_mapped_request(fast_window, qtbot):
    from core.cache import YTMusicTrack

    window, engine, service, calls, _ = fast_window
    ctx = live_ytmusic_context(
        {
            "videoId": "A",
            "resultType": "video",
            "videoType": "MUSIC_VIDEO_TYPE_UGC",
            "isAvailable": True,
        }
    )
    item = YTMusicTrack("A", "Community song", ["Artist"], source_context=ctx)
    window._on_track_selected(item)
    qtbot.waitUntil(lambda: len(engine.calls) == 1)
    assert window._playlist.get_current().source_context is ctx
    CanonicalTrackStore(window._db.db_path).create(canonical(identity()))
    errors = QSignalSpy(window._orchestration.failed)
    window._play_queue_item(window._playlist.get_current())
    qtbot.waitUntil(lambda: len(errors) == 1)
    assert calls == [query("A")] and len(engine.calls) == 1
    assert window._orchestration.is_canonical() and not window._orchestration.attempted
